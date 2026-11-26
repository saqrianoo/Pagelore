import re

from ..LoaderEnums import ContentTypeEnums, LoaderEnums
from ..LoaderInterface import LoaderError, LoaderInterface, Section, clean_text, read_text_file

_TIMESTAMP = r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})"
_CUE_TIMES = re.compile(_TIMESTAMP + r"\s*-->\s*" + _TIMESTAMP)
_TAGS = re.compile(r"<[^>]+>|\{\\[^}]*\}")


def _seconds(h, m, s, ms) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


class SubtitleLoader(LoaderInterface):
    """SubRip (.srt) and WebVTT (.vtt) captions: one section per cue, with
    its start and end time."""

    LOADER = LoaderEnums.SUBTITLE
    EXTENSIONS = ("srt", "vtt")
    CONTENT_TYPE = ContentTypeEnums.TRANSCRIPT
    DESCRIPTION = "Subtitles and captions, with timestamps"

    def load(self, file_path: str, file_name: str):
        text = read_text_file(file_path).replace("\r\n", "\n").replace("\r", "\n")
        sections = []
        for block in re.split(r"\n\s*\n", text):
            lines = block.strip().split("\n")
            for i, line in enumerate(lines):
                match = _CUE_TIMES.search(line)
                if match:
                    cue = clean_text(_TAGS.sub("", "\n".join(lines[i + 1:])))
                    if cue.strip():
                        g = match.groups()
                        sections.append(Section(text=cue, start_time=_seconds(*g[:4]),
                                                end_time=_seconds(*g[4:])))
                    break
        if not sections:
            raise LoaderError("No subtitle cues were found in the file.")
        return self._document(sections, duration=sections[-1].end_time)
