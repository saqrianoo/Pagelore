import importlib.util
from typing import Optional, Tuple

from ..LoaderEnums import ContentTypeEnums, LoaderEnums
from ..LoaderInterface import LoaderInterface, Section, clean_text, decode_bytes

# Never content: scripts, styles, embedded objects.
_DROP_TAGS = ["script", "style", "noscript", "template", "svg", "canvas", "iframe",
              "object", "embed", "head", "link", "meta"]


def html_to_markdown(html, base_title: Optional[str] = None) -> Tuple[str, Optional[str]]:
    """Convert HTML (str or bytes) to Markdown; returns (markdown, title)."""
    from bs4 import BeautifulSoup
    from markdownify import markdownify

    if isinstance(html, bytes):
        html = decode_bytes(html)
    parser = "lxml" if importlib.util.find_spec("lxml") else "html.parser"
    soup = BeautifulSoup(html, parser)

    title = None
    if soup.title and soup.title.get_text(strip=True):
        title = soup.title.get_text(strip=True)
    for tag in soup(_DROP_TAGS):
        tag.decompose()

    body = soup.body or soup
    markdown = markdownify(str(body), heading_style="ATX", bullets="-",
                           strip=["a"], escape_underscores=False, escape_asterisks=False)
    if title is None:
        heading = soup.find(["h1", "h2"])
        title = heading.get_text(strip=True) if heading else base_title
    return clean_text(markdown), title


class HTMLLoader(LoaderInterface):
    """HTML pages converted to Markdown (headings, lists, tables), without
    scripts, styles and embedded objects."""

    LOADER = LoaderEnums.HTML
    EXTENSIONS = ("html", "htm", "xhtml", "shtml", "mht", "mhtml")
    CONTENT_TYPE = ContentTypeEnums.MARKDOWN
    REQUIRES = ("bs4", "markdownify")
    DESCRIPTION = "Web pages, converted to Markdown"

    def load(self, file_path: str, file_name: str):
        with open(file_path, "rb") as f:
            data = f.read()
        if file_name.lower().endswith((".mht", ".mhtml")):
            data = self._mhtml_html(data) or data
        markdown, title = html_to_markdown(data)
        return self._document([Section(text=markdown, title=title)], title=title)

    @staticmethod
    def _mhtml_html(data: bytes) -> Optional[bytes]:
        """The HTML part of a saved web archive (MIME multipart)."""
        import email
        from email import policy

        message = email.message_from_bytes(data, policy=policy.default)
        for part in message.walk():
            if part.get_content_type() == "text/html":
                return part.get_payload(decode=True)
        return None
