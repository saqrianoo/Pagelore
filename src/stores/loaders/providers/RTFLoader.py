from ..LoaderEnums import ContentTypeEnums, LoaderEnums
from ..LoaderInterface import LoaderError, LoaderInterface, Section, clean_text


class RTFLoader(LoaderInterface):
    LOADER = LoaderEnums.RTF
    EXTENSIONS = ("rtf",)
    CONTENT_TYPE = ContentTypeEnums.TEXT
    REQUIRES = ("striprtf",)
    DESCRIPTION = "Rich Text Format"

    def load(self, file_path: str, file_name: str):
        from striprtf.striprtf import rtf_to_text

        with open(file_path, "rb") as f:
            raw = f.read()
        if not raw.lstrip().startswith(b"{\\rtf"):
            raise LoaderError("The file is not an RTF document.")
        # RTF is 7-bit: non-ASCII text is escaped, so this never loses data.
        text = clean_text(rtf_to_text(raw.decode("latin-1"), errors="ignore"))
        return self._document([Section(text=text)])
