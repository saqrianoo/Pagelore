import os
import shutil
import subprocess
import tempfile

from ..LoaderEnums import LoaderEnums
from ..LoaderInterface import LoaderError, LoaderInterface
from .DocxLoader import DocxLoader
from .PptxLoader import PptxLoader

# legacy extension -> (format LibreOffice converts it to, loader of that format)
_CONVERSIONS = {
    "doc": ("docx", DocxLoader), "dot": ("docx", DocxLoader), "docm": ("docx", DocxLoader),
    "dotx": ("docx", DocxLoader), "dotm": ("docx", DocxLoader), "wpd": ("docx", DocxLoader),
    "wps": ("docx", DocxLoader), "pages": ("docx", DocxLoader), "abw": ("docx", DocxLoader),
    "ppt": ("pptx", PptxLoader), "pps": ("pptx", PptxLoader), "pot": ("pptx", PptxLoader),
    "key": ("pptx", PptxLoader),
}


class LegacyOfficeLoader(LoaderInterface):
    """Old binary Word / PowerPoint files (and WordPerfect, Works, Pages,
    Keynote, macro-enabled templates): converted with LibreOffice, then read
    like .docx / .pptx. Needs ``soffice`` (apt install libreoffice-core /
    brew install --cask libreoffice)."""

    LOADER = LoaderEnums.LEGACY_OFFICE
    EXTENSIONS = tuple(_CONVERSIONS)
    SYSTEM_TOOLS = ("soffice",)
    DESCRIPTION = "Word 97-2003, PowerPoint 97-2003 and other legacy formats (needs LibreOffice)"

    TIMEOUT = 300

    def load(self, file_path: str, file_name: str):
        extension = file_name.lower().rsplit(".", 1)[-1]
        target, loader_class = _CONVERSIONS[extension]

        with tempfile.TemporaryDirectory(prefix="pagelore-soffice-") as out_dir:
            # Its own profile, so conversions never collide with a running LibreOffice.
            profile = f"-env:UserInstallation=file://{os.path.join(out_dir, 'profile')}"
            source = os.path.join(out_dir, f"source.{extension}")
            shutil.copyfile(file_path, source)
            try:
                subprocess.run(
                    [shutil.which("soffice"), profile, "--headless", "--norestore",
                     "--convert-to", target, "--outdir", out_dir, source],
                    check=True, capture_output=True, timeout=self.TIMEOUT,
                )
            except subprocess.TimeoutExpired:
                raise LoaderError("LibreOffice took too long to convert the file.")
            except subprocess.CalledProcessError as error:
                raise LoaderError(f"LibreOffice could not convert the file: "
                                  f"{error.stderr.decode(errors='replace')[:300]}")
            converted = os.path.join(out_dir, f"source.{target}")
            if not os.path.exists(converted):
                raise LoaderError("LibreOffice could not convert the file.")

            document = loader_class(self.settings).load(converted, f"{file_name}.{target}")
        document.loader = self.LOADER.value
        document.metadata["converted_from"] = extension
        return document
