import json
import posixpath
import re
import zipfile
from collections import Counter
from typing import Any, Dict, Iterator, List, Optional, Set

from models.access import MAX_ACL_ENTRIES, Access, check_user_id
from utils.record_fields import RECORD_TYPE

from ..records import shorten, utc_date
from .ExportReader import MAX_NAME_LENGTH, ExportedDocument, name_part

_DAY_FILE = re.compile(r"^(\d{4}-\d\d-\d\d)\.json$")
_CHANNEL_LISTS = ("channels.json", "groups.json", "dms.json", "mpims.json")
# Joins, renames, pins...: not something a person said.
_NOTICES = ("channel_", "group_", "bot_add", "bot_remove", "bot_enable", "bot_disable",
            "pinned_item", "unpinned_item", "reminder_add", "tombstone")
# Some tools list every conversation in channels.json, with one of these set.
_PRIVATE = ("is_private", "is_group", "is_im", "is_mpim")
_TOKEN = re.compile(r"<([^<>\n]+)>")
_USER_ID = re.compile(r"\b[UW][A-Z0-9]{8,}\b")
_ENTITIES = (("&lt;", "<"), ("&gt;", ">"), ("&amp;", "&"))


class SlackExport:
    """A Slack workspace export (a ZIP with ``users.json``, ``channels.json``
    and a folder per channel with a JSON file per day).

    Each thread is a document, and so are the other messages of a channel's
    day. A thread is read from all its days.

    What is not in a public channel gets an access list: the email addresses
    of the people Slack shows it to."""

    def __init__(self, archive: zipfile.ZipFile, root: str, max_file_size: int):
        self.archive = archive
        self.root = root
        self.max_file_size = max_file_size
        # Channel folder -> its day files, in order.
        self.days: Dict[str, List[zipfile.ZipInfo]] = {}
        self.members: Set[str] = set()
        for info in archive.infolist():
            folder, name = posixpath.split(info.filename)
            if info.is_dir() or not name.endswith(".json"):
                continue
            if folder == root:
                self.members.add(info.filename)
            elif posixpath.dirname(folder) == root and _DAY_FILE.match(name):
                self.members.add(info.filename)
                self.days.setdefault(posixpath.basename(folder), []).append(info)
        for files in self.days.values():
            files.sort(key=lambda info: info.filename)
        self.size = sum(archive.getinfo(name).file_size for name in self.members)

    @classmethod
    def find(cls, archive: zipfile.ZipFile, max_file_size: int) -> Optional["SlackExport"]:
        """The export in a ZIP, None when there is none. Nothing is unpacked."""
        names = set(archive.namelist())
        for name in sorted(names, key=len):
            root, base = posixpath.split(name)
            if base == "users.json" and any(posixpath.join(root, other) in names
                                            for other in _CHANNEL_LISTS):
                export = cls(archive, root, max_file_size)
                return export if export.days else None
        return None

    # ------------------------- documents -------------------------

    def documents(self) -> Iterator[ExportedDocument]:
        self._read_names()
        prefix = "/".join(part for part in ("slack", self.team) if part)
        for folder in sorted(self.days):
            yield from self._channel(folder, prefix)

    def _channel(self, folder: str, prefix: str) -> Iterator[ExportedDocument]:
        channel = self.channels.get(folder, folder)
        access = self._access(folder)
        threads: Dict[str, Dict[str, dict]] = {}
        days: Dict[str, Dict[str, dict]] = {}
        for info in self.days[folder]:
            day = _DAY_FILE.match(posixpath.basename(info.filename)).group(1)
            try:
                messages = self._json(info.filename)
            except (ValueError, RuntimeError, OSError, zipfile.BadZipFile) as error:
                yield ExportedDocument(f"{folder}/{day}.json", f"{prefix}/{folder}/{day}",
                                       error=f"The day can not be read: {error}")
                continue
            for message in messages if isinstance(messages, list) else ():
                read = self._message(message)
                if read is None:
                    continue
                ts, thread = str(message["ts"]), message.get("thread_ts")
                if thread:
                    threads.setdefault(str(thread), {})[ts] = {**read, "day": day}
                else:
                    days.setdefault(day, {})[ts] = read

        for thread, messages in sorted(threads.items(), key=lambda item: _seconds(item[0])):
            if list(messages) == [thread]:  # its replies were deleted
                message = messages[thread]
                days.setdefault(message.pop("day"), {})[thread] = message
                continue
            ordered = _in_order(messages)
            first = min(messages, key=_seconds)
            record = {RECORD_TYPE: "chat", "record_id": f"{folder}/{first}",
                      "thread": f"{folder}/{thread}"}
            if first != thread:
                # An export of later days has only the replies: a document of
                # its own, or it would replace the one with the whole thread.
                record["parent"] = record["thread"]
            yield self._document(folder, channel, f"{prefix}/{folder}/{first}",
                                 record, ordered, messages[first]["day"], access)
        for day, messages in sorted(days.items()):
            record = {RECORD_TYPE: "chat", "record_id": f"{folder}/{day}",
                      "thread": f"{folder}/{day}"}
            yield self._document(folder, channel, f"{prefix}/{folder}/{day}",
                                 record, _in_order(messages), day, access)

    @staticmethod
    def _document(folder: str, channel: str, external_id: str, record: dict,
                  messages: List[dict], day: str,
                  access: Optional[Access]) -> ExportedDocument:
        title = shorten(next((m["text"] for m in messages if m["text"]), ""),
                        MAX_NAME_LENGTH) or channel
        messages = [{k: v for k, v in m.items() if k != "day" and v} for m in messages]
        return ExportedDocument(
            f"{folder}/{day} {name_part(title)}.json", external_id,
            {**record, "title": title, "channel": channel, "messages": messages},
            access=access)

    # ------------------------- access -------------------------

    def _access(self, folder: str) -> Optional[Access]:
        """None for a public channel; else its members. Nobody when they, or
        the channel, are not in the export: a private conversation is never
        shown by mistake."""
        if folder in self.public:
            return None
        users = {self.emails[m] for m in self.channel_members.get(folder, ())
                 if m in self.emails}
        if len(users) > MAX_ACL_ENTRIES:
            users = set()
        return Access(public=False, users=tuple(sorted(users)))

    # ------------------------- names -------------------------

    def _json(self, name: str) -> Any:
        # (zipfile never unpacks more than the size a ZIP declares.)
        if self.archive.getinfo(name).file_size > self.max_file_size:
            raise ValueError("it is larger than FILE_MAX_SIZE_MB")
        return json.loads(self.archive.read(name))

    def _list(self, name: str) -> List[dict]:
        path = posixpath.join(self.root, name)
        try:
            items = self._json(path) if path in self.members else []
        except (ValueError, RuntimeError, OSError, zipfile.BadZipFile):
            return []  # ids are shown instead of names
        return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []

    def _read_names(self) -> None:
        users = self._list("users.json")
        self.users = {str(u.get("id")): _user_name(u) for u in users}
        teams = Counter(str(u["team_id"]) for u in users if u.get("team_id"))
        # Two workspaces both have a #general.
        self.team = teams.most_common(1)[0][0] if teams else ""
        self.emails = {str(u.get("id")): email for u in users
                       if not u.get("deleted") and (email := _user_email(u))}
        self.public: Set[str] = set()
        self.channel_members: Dict[str, List[str]] = {}
        self.channels: Dict[str, str] = {}
        self.channel_ids: Dict[str, str] = {}
        private: Set[str] = set()
        for name in _CHANNEL_LISTS:
            for item in self._list(name):
                folder = str(item.get("name") or item.get("id"))
                label = folder
                members = item.get("members")
                members = [str(m) for m in members] if isinstance(members, list) else []
                if name == "channels.json" and not any(item.get(key) for key in _PRIVATE):
                    self.public.add(folder)
                else:
                    private.add(folder)
                    self.channel_members[folder] = members
                if name in ("dms.json", "mpims.json"):
                    people = [self.users.get(m, m) for m in members]
                    label = "DM: " + ", ".join(people) if people else folder
                self.channels[folder] = label
                self.channel_ids[str(item.get("id"))] = label
        self.public -= private

    # ------------------------- messages -------------------------

    def _message(self, message: Any) -> Optional[dict]:
        """A message as a record has it; None for one that says nothing."""
        if not isinstance(message, dict) or not utc_date(_seconds(message.get("ts"))):
            return None
        if str(message.get("subtype") or "").startswith(_NOTICES):
            return None
        text = self._clean(message.get("text"))
        if message.get("subtype") == "file_comment":
            # Exports from before 2018: "<@U1> commented on U2's file ...".
            text = _USER_ID.sub(lambda m: self.users.get(m.group(), m.group()), text)
        if not text:  # apps often write in attachments only
            parts = [self._clean(a.get(key)) for a in _dicts(message.get("attachments"))
                     for key in ("pretext", "title", "text")]
            text = "\n".join(p for p in parts if p) or "\n".join(
                filter(None, (self._clean(a.get("fallback"))
                              for a in _dicts(message.get("attachments")))))
        # (One "file" before 2018, a list of "files" since.)
        files = [str(f.get("name") or f.get("title"))
                 for f in _dicts(message.get("files")) or _dicts([message.get("file")])
                 if f.get("name") or f.get("title")]
        if not text and not files:
            return None
        return {"sender": self._sender(message), "date": utc_date(_seconds(message["ts"])),
                "text": text, "attachments": files}

    def _sender(self, message: dict) -> str:
        comment = message.get("comment")  # who wrote a comment on a file
        user = str(message.get("user") or
                   (comment.get("user") if isinstance(comment, dict) else None) or "")
        if user in self.users:
            return self.users[user]
        for profile in (message.get("user_profile"), message.get("bot_profile")):
            if isinstance(profile, dict):
                name = profile.get("real_name") or profile.get("display_name") or \
                    profile.get("name")
                if name:
                    return str(name)
        return str(message.get("username") or user or message.get("bot_id") or "Unknown")

    def _clean(self, text: Any) -> str:
        """Slack's markup as people see it: names for ids, links with their
        label."""
        if not isinstance(text, str):
            return ""
        text = _TOKEN.sub(self._token, text)
        for entity, character in _ENTITIES:
            text = text.replace(entity, character)
        return text.strip()

    def _token(self, match) -> str:
        target, _, label = match.group(1).partition("|")
        if target.startswith("@"):
            return "@" + (self.users.get(target[1:]) or label or target[1:])
        if target.startswith("#"):
            return "#" + (label or self.channel_ids.get(target[1:], target[1:]))
        if target.startswith("!"):  # <!here>, <!subteam^S123|@team>, <!date^...|May 1>
            return label or "@" + target[1:].split("^")[0]
        target = target[len("mailto:"):] if target.startswith("mailto:") else target
        return f"{label} ({target})" if label and label not in target else target


def _seconds(ts: Any) -> float:
    try:
        return float(ts)
    except (TypeError, ValueError):
        return float("nan")


def _in_order(messages: Dict[str, dict]) -> List[dict]:
    return [messages[ts] for ts in sorted(messages, key=_seconds)]


def _dicts(items: Any) -> List[dict]:
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


def _user_email(user: dict) -> Optional[str]:
    profile = user.get("profile") if isinstance(user.get("profile"), dict) else {}
    try:
        return check_user_id(profile.get("email")).lower()
    except ValueError:  # bots, and exports without email addresses
        return None


def _user_name(user: dict) -> str:
    profile = user.get("profile") if isinstance(user.get("profile"), dict) else {}
    return str(user.get("real_name") or profile.get("real_name") or
               profile.get("display_name") or user.get("name") or user.get("id"))
