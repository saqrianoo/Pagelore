import hashlib
import json
import logging
import os
import posixpath
import re
import shutil
import tarfile
import zipfile
from dataclasses import dataclass, field, replace
from typing import BinaryIO, Iterable, Iterator, List, Optional, Set, Tuple

from .BaseController import BaseController
from models import DocumentModel
from models.DocumentModel import CreateOutcome, DocumentSource
from models.db_schemes import Document
from stores.loaders.exports import ExportedDocument, SlackExport, open_export
from stores.loaders.LoaderFactory import (LoaderFactory, file_extension, guess_mime_type,
                                          is_archive)
from stores.loaders.LoaderInterface import UnsupportedFileTypeError

COPY_BUFFER_SIZE = 1024 * 1024
MAX_FILE_NAME_LENGTH = 512
MAX_EXTERNAL_ID_LENGTH = 2048
_SAFE_EXTENSION = re.compile(r"^[a-z0-9][a-z0-9.]{0,15}$")


def disk_suffix(file_name: str) -> str:
    """The extension a file is written to disk with: some parsers (openpyxl,
    pandas) pick the format from it."""
    extension = file_extension(file_name)
    return f".{extension}" if _SAFE_EXTENSION.match(extension) else ""


class FileTooLargeError(ValueError):
    pass


class UploadStatus:
    CREATED = "created"            # new document
    DUPLICATE = "duplicate"        # the project already has this exact file
    SKIPPED = "skipped"            # on_conflict=skip: the external_id exists
    UNCHANGED = "unchanged"        # the URL / S3 object did not change (not downloaded)
    MISSING = "missing"            # sync: the URL / S3 object is gone
    DELETED = "deleted"            # sync: gone, and its document was deleted
    UNSUPPORTED = "unsupported"    # no loader for the file type
    REJECTED = "rejected"          # too large, unsafe archive member, over a limit
    FAILED = "failed"              # processing failed (see the document's error)
    INDEXED = "indexed"            # created and processed


@dataclass
class ReceivedFile:
    """One uploaded file (or file inside an uploaded archive)."""

    file_name: str
    status: str
    path: Optional[str] = None
    file_size: Optional[int] = None
    document: Optional[Document] = None
    message: Optional[str] = None
    # The archive it came from.
    archive: Optional[str] = None
    # The URL or s3:// URI it was read from.
    source_uri: Optional[str] = None
    # Older versions this document replaces once it is indexed.
    replaces: List[int] = field(default_factory=list)
    # Chunking options to process it with (sync: the replaced version's);
    # None: the request's.
    chunking: Optional[dict] = None

    def to_dict(self) -> dict:
        return {
            "file_name": self.file_name,
            "status": self.status,
            "file_size": self.file_size,
            "archive": self.archive,
            "source_uri": self.source_uri,
            "replaces": self.replaces,
            "message": self.message,
            "document": self.document.to_dict() if self.document is not None else None,
        }


@dataclass
class _Limits:
    max_file_size: int
    archive_max_files: int
    archive_max_total_size: int
    export_max_documents: int
    seen_files: int = 0
    seen_bytes: int = 0
    seen_exported: int = 0
    notes: List[str] = field(default_factory=list)


def safe_file_name(name: Optional[str]) -> str:
    """A display name from a client-supplied file name: forward slashes, no
    drive / absolute / parent parts, at most 512 characters (keeping the
    extension). Never used as a path: files are stored by hash."""
    name = (name or "").replace("\\", "/").replace("\x00", "")
    parts = [p for p in name.split("/") if p not in ("", ".", "..")]
    if parts and parts[0].endswith(":"):  # C:
        parts = parts[1:]
    name = "/".join(parts) or "unnamed"
    if len(name) > MAX_FILE_NAME_LENGTH:
        root, ext = posixpath.splitext(name)
        ext = ext if len(ext) <= 32 else ""
        name = root[:MAX_FILE_NAME_LENGTH - len(ext)] + ext
    return name


def _skip_member(name: str) -> Optional[str]:
    """Why an archive member is skipped silently (macOS / VCS junk), or None."""
    parts = name.replace("\\", "/").split("/")
    if "__MACOSX" in parts or any(p.startswith(".") and p not in (".", "..") for p in parts):
        return "hidden"
    if parts[-1] in ("Thumbs.db", "desktop.ini"):
        return "hidden"
    return None


def _unsafe_member(name: str) -> bool:
    """Absolute paths and ``..`` parts (path traversal)."""
    name = name.replace("\\", "/")
    return name.startswith("/") or ".." in name.split("/") or (len(name) > 1 and name[1] == ":")


class DataController(BaseController):
    """Receives uploads: streams each file to disk with its sha256, expands
    ZIP / TAR archives (one document per file inside, within limits),
    creates the document rows (a file is stored once per project) and keeps
    the originals under ``assets/files/<project_id>/<sha256>.<extension>``.

    Synchronous: routes call it from the threadpool.
    """

    def __init__(self, document_model: DocumentModel):
        super().__init__()
        self.document_model = document_model
        self.loader_factory = LoaderFactory(self.app_settings)
        self.logger = logging.getLogger("pagelore.data")

    @property
    def app_settings(self):
        return self.document_model.app_settings

    # ------------------------- paths -------------------------

    def get_project_files_dir(self, project_id: int) -> str:
        return os.path.join(self.files_dir, str(project_id))

    def get_document_file_path(self, document: Document) -> Optional[str]:
        """The kept original of a document, if there is one."""
        path = os.path.join(self.get_project_files_dir(document.project_id),
                            document.file_hash + disk_suffix(document.file_name))
        return path if os.path.isfile(path) else None

    def delete_document_file(self, document: Document) -> None:
        path = self.get_document_file_path(document)
        if path is not None:
            os.remove(path)

    # ------------------------- receiving -------------------------

    def upload_limits(self) -> _Limits:
        settings = self.app_settings
        return _Limits(
            max_file_size=settings.FILE_MAX_SIZE_MB * 1024 * 1024,
            archive_max_files=settings.ARCHIVE_MAX_FILES,
            archive_max_total_size=settings.ARCHIVE_MAX_TOTAL_SIZE_MB * 1024 * 1024,
            export_max_documents=settings.EXPORT_MAX_DOCUMENTS,
        )

    def receive_files(self, project_id: int, uploads: List[Tuple[str, BinaryIO]],
                            work_dir: str,
                            source: Optional[DocumentSource] = None) -> List[ReceivedFile]:
        """Store ``(file_name, file object)`` uploads and create their
        documents (with ``source``'s metadata, external_id and on_conflict).
        Temporary files go to ``work_dir`` (the caller deletes it after
        processing)."""
        limits = self.upload_limits()
        results: List[ReceivedFile] = []
        for index, (raw_name, stream) in enumerate(uploads):
            file_name = safe_file_name(raw_name)
            path = os.path.join(work_dir, f"upload-{index}{disk_suffix(file_name)}")
            try:
                size, file_hash = self._copy(stream, path, limits.max_file_size)
            except FileTooLargeError as error:
                results.append(ReceivedFile(file_name, UploadStatus.REJECTED, message=str(error)))
                continue

            if is_archive(file_name):
                results.extend(self._receive_archive(project_id, file_name, path, work_dir,
                                                     limits, source))
            else:
                results.extend(self._receive_file(project_id, file_name, path, size, file_hash,
                                                  work_dir, limits, source))
        return results

    def _receive_file(self, project_id: int, file_name: str, path: str, size: int,
                      file_hash: str, work_dir: str, limits: _Limits,
                      source: Optional[DocumentSource],
                      archive: Optional[str] = None) -> List[ReceivedFile]:
        """The document of an uploaded file, or those of an export."""
        documents = open_export(path, file_name) if self.app_settings.SPLIT_EXPORTS else None
        if documents is None:
            return [self.register(project_id, file_name, path, size, file_hash,
                                  archive=archive, source=source)]
        results = self._receive_export(project_id, file_name, documents, work_dir, limits,
                                       source, archive)
        if not results:  # no messages: let the loader say so
            return [self.register(project_id, file_name, path, size, file_hash,
                                  archive=archive, source=source)]
        os.remove(path)
        return results

    def _receive_export(self, project_id: int, export_name: str,
                        documents: Iterable[ExportedDocument], work_dir: str, limits: _Limits,
                        source: Optional[DocumentSource],
                        archive: Optional[str]) -> List[ReceivedFile]:
        """Store each conversation or ticket of an export as a JSON record
        and create its document. Its external_id is the export's own id for
        it, below the request's external_id if there is one. An access list
        from the export wins over the request's, and is also set on a
        conversation that has not changed: people join and leave."""
        source = source or DocumentSource()
        results: List[ReceivedFile] = []
        left_out = 0
        for exported in documents:
            display = safe_file_name(f"{export_name}/{exported.file_name}")
            if exported.error is not None:
                results.append(ReceivedFile(display, UploadStatus.REJECTED, archive=archive,
                                            message=exported.error))
                continue
            if limits.seen_exported >= limits.export_max_documents:
                left_out += 1
                continue
            limits.seen_exported += 1
            data = json.dumps(exported.record, ensure_ascii=False, indent=1).encode(
                "utf-8", errors="replace")
            path = os.path.join(work_dir, f"export-{limits.seen_exported}.json")
            with open(path, "wb") as out:
                out.write(data)
            external_id = exported.external_id
            if source.external_id:
                external_id = f"{source.external_id}/{external_id}"
            external_id = external_id[:MAX_EXTERNAL_ID_LENGTH]
            received = self.register(
                project_id, display, path, len(data), hashlib.sha256(data).hexdigest(),
                archive=archive, source=replace(source, external_id=external_id,
                                                source_uri=exported.source_uri,
                                                access=exported.access or source.access))
            document = received.document
            if (exported.access is not None and received.status == UploadStatus.DUPLICATE
                    and document.external_id == external_id
                    and document.acl != exported.access.to_acl()):
                self.document_model.set_access(project_id, exported.access,
                                               external_ids=[external_id])
                document.acl = exported.access.to_acl()
            results.append(received)
        if left_out:
            results.append(ReceivedFile(
                export_name, UploadStatus.REJECTED, archive=archive,
                message=f"{left_out} more conversations or tickets were left out: over the "
                        f"limit of {limits.export_max_documents} (EXPORT_MAX_DOCUMENTS)."))
        return results

    def register(self, project_id: int, file_name: str, path: str, size: int,
                       file_hash: str, archive: Optional[str] = None,
                       source: Optional[DocumentSource] = None) -> ReceivedFile:
        """Create the document of a received file (unless unsupported, a
        duplicate, or skipped by ``on_conflict``)."""
        source_uri = source.source_uri if source is not None else None
        if size == 0:
            return ReceivedFile(file_name, UploadStatus.REJECTED, file_size=0, archive=archive,
                                source_uri=source_uri, message="The file is empty.")
        try:
            self.loader_factory.loader_class(file_name, path)
        except UnsupportedFileTypeError as error:
            return ReceivedFile(file_name, UploadStatus.UNSUPPORTED, file_size=size,
                                archive=archive, source_uri=source_uri, message=str(error))

        extension = file_extension(file_name)
        result = self.document_model.create_document(
            project_id=project_id, file_name=file_name, file_size=size, file_hash=file_hash,
            file_extension=extension[:32] or None, mime_type=guess_mime_type(file_name),
            source=source,
        )
        document = result.document
        if result.outcome == CreateOutcome.SKIPPED:
            return ReceivedFile(file_name, UploadStatus.SKIPPED, file_size=size,
                                document=document, archive=archive, source_uri=source_uri,
                                message=f"Document {document.document_id} has external_id "
                                        f"'{document.external_id}' (on_conflict=skip).")
        if self.app_settings.FILE_KEEP_ORIGINALS:
            path = self._keep(document, path)

        if result.outcome == CreateOutcome.DUPLICATE:
            return ReceivedFile(file_name, UploadStatus.DUPLICATE, path=path, file_size=size,
                                document=document, archive=archive, source_uri=source_uri,
                                message=f"Already stored as document {document.document_id} "
                                        f"('{document.file_name}').")
        return ReceivedFile(file_name, UploadStatus.CREATED, path=path, file_size=size,
                            document=document, archive=archive, source_uri=source_uri,
                            replaces=result.replaces)

    def _keep(self, document: Document, path: str) -> str:
        """Move a received file to the project's folder (named by its hash)."""
        target_dir = self.get_project_files_dir(document.project_id)
        os.makedirs(target_dir, exist_ok=True)
        # Named after the document's (first) file name, which may differ from
        # this copy's for a duplicate.
        target = os.path.join(target_dir, document.file_hash + disk_suffix(document.file_name))
        if not os.path.exists(target):
            shutil.move(path, target)
        return target

    @staticmethod
    def _copy(stream: BinaryIO, path: str, max_size: int) -> Tuple[int, str]:
        """Copy a stream to ``path``; returns (size, sha256). Stops past ``max_size``."""
        digest = hashlib.sha256()
        size = 0
        with open(path, "wb") as out:
            while True:
                block = stream.read(COPY_BUFFER_SIZE)
                if not block:
                    break
                size += len(block)
                if size > max_size:
                    out.close()
                    os.remove(path)
                    raise FileTooLargeError(
                        f"The file is larger than {max_size // (1024 * 1024)} MB "
                        "(FILE_MAX_SIZE_MB).")
                digest.update(block)
                out.write(block)
        return size, digest.hexdigest()

    # ------------------------- archives -------------------------

    def _receive_archive(self, project_id: int, archive_name: str, path: str,
                               work_dir: str, limits: _Limits,
                               source: Optional[DocumentSource] = None) -> List[ReceivedFile]:
        results: List[ReceivedFile] = []
        try:
            exported = self._receive_slack_export(project_id, archive_name, path, work_dir,
                                                  limits, source, results)
            members = self._archive_members(archive_name, path)
            for index, (member_name, open_member, declared_size) in enumerate(members):
                display = safe_file_name(f"{archive_name}/{member_name}")
                if _skip_member(member_name) or member_name in exported:
                    continue
                if _unsafe_member(member_name):
                    results.append(ReceivedFile(display, UploadStatus.REJECTED,
                                                archive=archive_name,
                                                message="Unsafe path inside the archive."))
                    continue
                if is_archive(member_name):
                    results.append(ReceivedFile(display, UploadStatus.UNSUPPORTED,
                                                archive=archive_name,
                                                message="Archives inside archives are not expanded."))
                    continue
                if limits.seen_files >= limits.archive_max_files:
                    results.append(ReceivedFile(display, UploadStatus.REJECTED,
                                                archive=archive_name,
                                                message=f"Over the limit of "
                                                        f"{limits.archive_max_files} files per "
                                                        "archive (ARCHIVE_MAX_FILES)."))
                    continue
                remaining = limits.archive_max_total_size - limits.seen_bytes
                if declared_size is not None and declared_size > min(limits.max_file_size,
                                                                     remaining):
                    results.append(ReceivedFile(display, UploadStatus.REJECTED,
                                                file_size=declared_size, archive=archive_name,
                                                message=self._too_large_message(limits, remaining)))
                    continue

                member_path = os.path.join(
                    work_dir, f"{os.path.basename(path)}-{index}{disk_suffix(member_name)}")
                try:
                    with open_member() as stream:
                        # The declared size can lie (zip bombs): count real bytes.
                        size, file_hash = self._copy(stream, member_path,
                                                     min(limits.max_file_size, remaining))
                except FileTooLargeError:
                    results.append(ReceivedFile(display, UploadStatus.REJECTED,
                                                archive=archive_name,
                                                message=self._too_large_message(limits, remaining)))
                    continue
                except (RuntimeError, OSError, zipfile.BadZipFile, tarfile.TarError) as error:
                    # Encrypted or corrupt member.
                    results.append(ReceivedFile(display, UploadStatus.REJECTED,
                                                archive=archive_name,
                                                message=f"Can not extract the file: {error}"))
                    continue
                limits.seen_files += 1
                limits.seen_bytes += size
                results.extend(self._receive_file(project_id, display, member_path, size,
                                                  file_hash, work_dir, limits, source,
                                                  archive=archive_name))
        except (zipfile.BadZipFile, tarfile.TarError, EOFError, OSError) as error:
            results.append(ReceivedFile(archive_name, UploadStatus.REJECTED,
                                        message=f"The archive can not be read: {error}"))
        finally:
            if os.path.exists(path):
                os.remove(path)
        if not results:
            results.append(ReceivedFile(archive_name, UploadStatus.REJECTED,
                                        message="The archive has no files."))
        return results

    def _receive_slack_export(self, project_id: int, archive_name: str, path: str,
                              work_dir: str, limits: _Limits,
                              source: Optional[DocumentSource],
                              results: List[ReceivedFile]) -> Set[str]:
        """Create the documents of a Slack export (added to ``results``);
        returns the archive's files that are part of it."""
        if not self.app_settings.SPLIT_EXPORTS or file_extension(archive_name) != "zip":
            return set()
        with zipfile.ZipFile(path) as archive:
            export = SlackExport.find(archive, limits.max_file_size)
            if export is None:
                return set()
            if export.size > limits.archive_max_total_size - limits.seen_bytes:
                results.append(ReceivedFile(
                    archive_name, UploadStatus.REJECTED, file_size=export.size,
                    message=self._too_large_message(limits, 0)))
                return export.members
            limits.seen_bytes += export.size
            results.extend(self._receive_export(project_id, archive_name, export.documents(),
                                                work_dir, limits, source, archive_name))
            return export.members

    @staticmethod
    def _too_large_message(limits: _Limits, remaining: int) -> str:
        if remaining < limits.max_file_size:
            return (f"The archive's files exceed {limits.archive_max_total_size // (1024 * 1024)} "
                    "MB in total (ARCHIVE_MAX_TOTAL_SIZE_MB).")
        return (f"The file is larger than {limits.max_file_size // (1024 * 1024)} MB "
                "(FILE_MAX_SIZE_MB).")

    @staticmethod
    def _archive_members(archive_name: str, path: str) -> Iterator[tuple]:
        """``(name, open(), declared size)`` of each regular file in a ZIP or TAR."""
        if file_extension(archive_name) == "zip":
            with zipfile.ZipFile(path) as archive:
                for info in archive.infolist():
                    if info.is_dir():
                        continue
                    yield info.filename, (lambda info=info: archive.open(info)), info.file_size
            return
        with tarfile.open(path, mode="r:*") as archive:
            for member in archive:
                # Regular files only: no links, devices or FIFOs.
                if not member.isfile():
                    continue
                yield member.name, (lambda member=member: archive.extractfile(member)), member.size
