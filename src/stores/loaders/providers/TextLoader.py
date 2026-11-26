import os

from ..LoaderEnums import ContentTypeEnums, LoaderEnums
from ..LoaderInterface import LoaderError, LoaderInterface, clean_text, read_text_file, Section

# extension -> language (CodeChunker picks its separators from it)
CODE_LANGUAGES = {
    "py": "python", "pyi": "python", "pyw": "python",
    "js": "js", "jsx": "js", "mjs": "js", "cjs": "js",
    "ts": "ts", "tsx": "ts", "mts": "ts", "cts": "ts",
    "vue": "js", "svelte": "js", "astro": "js",
    "java": "java", "kt": "kotlin", "kts": "kotlin", "scala": "scala", "sc": "scala",
    "groovy": "java", "gradle": "java",
    "go": "go", "rs": "rust", "swift": "swift", "dart": "java",
    "c": "c", "h": "c", "cpp": "cpp", "cc": "cpp", "cxx": "cpp", "hpp": "cpp",
    "hh": "cpp", "hxx": "cpp", "ino": "cpp", "cu": "cpp", "m": "c", "mm": "cpp",
    "cs": "csharp", "fs": "generic", "vb": "generic",
    "php": "php", "rb": "ruby", "rake": "ruby", "lua": "lua", "pl": "perl", "pm": "perl",
    "r": "r", "jl": "julia", "ex": "elixir", "exs": "elixir", "erl": "generic",
    "hs": "haskell", "ml": "generic", "clj": "generic", "nim": "generic", "zig": "c",
    "sol": "solidity", "proto": "proto", "graphql": "generic", "gql": "generic",
    "sql": "sql", "sh": "shell", "bash": "shell", "zsh": "shell", "fish": "shell",
    "ps1": "powershell", "psm1": "powershell", "bat": "shell", "cmd": "shell",
    "css": "css", "scss": "css", "sass": "css", "less": "css",
    "tf": "hcl", "hcl": "hcl", "cob": "cobol", "cbl": "cobol",
    "f90": "generic", "f": "generic", "asm": "generic", "s": "generic",
    "dockerfile": "shell", "makefile": "shell", "mk": "shell", "cmake": "shell",
}
# Files known by their name rather than their extension.
CODE_FILE_NAMES = {"dockerfile": "shell", "makefile": "shell", "jenkinsfile": "java",
                   "rakefile": "ruby", "gemfile": "ruby", "vagrantfile": "ruby"}

MARKDOWN_EXTENSIONS = ("md", "markdown", "mdx", "mdown", "mkd", "qmd", "rmd")
TEXT_EXTENSIONS = (
    "txt", "text", "rst", "org", "adoc", "asciidoc", "asc", "tex", "latex", "bib",
    "log", "out", "nfo", "me", "readme", "1st", "wiki", "textile", "pod",
    "yaml", "yml", "toml", "ini", "cfg", "conf", "config", "properties", "env",
    "editorconfig", "gitignore", "dockerignore", "lock",
    "diff", "patch", "ics", "vcf", "gpx", "kml", "svg",
)


class TextLoader(LoaderInterface):
    """Plain text, config and markup files, decoded like anything-llm:
    a BOM's encoding, else UTF-8, else Windows-1252."""

    LOADER = LoaderEnums.TEXT
    EXTENSIONS = TEXT_EXTENSIONS
    CONTENT_TYPE = ContentTypeEnums.TEXT
    DESCRIPTION = "Plain text, reStructuredText, Org, AsciiDoc, LaTeX, logs, YAML, TOML, INI, ..."

    def load(self, file_path: str, file_name: str):
        text = clean_text(read_text_file(file_path))
        if not text.strip():
            raise LoaderError("The file is empty.")
        return self._document([Section(text=text)], **self._extra_metadata(file_name))

    def _extra_metadata(self, file_name: str) -> dict:
        return {}


class MarkdownLoader(TextLoader):
    LOADER = LoaderEnums.MARKDOWN
    EXTENSIONS = MARKDOWN_EXTENSIONS
    CONTENT_TYPE = ContentTypeEnums.MARKDOWN
    DESCRIPTION = "Markdown, MDX, Quarto and R Markdown"

    def _extra_metadata(self, file_name: str) -> dict:
        return {}


class CodeLoader(TextLoader):
    LOADER = LoaderEnums.CODE
    EXTENSIONS = tuple(CODE_LANGUAGES)
    CONTENT_TYPE = ContentTypeEnums.CODE
    DESCRIPTION = "Source code (Python, JS/TS, Java, Go, Rust, C/C++, C#, PHP, Ruby, SQL, shell, ...)"

    def _extra_metadata(self, file_name: str) -> dict:
        return {"language": code_language(file_name)}


def code_language(file_name: str) -> str:
    base = os.path.basename(file_name).lower()
    if base in CODE_FILE_NAMES:
        return CODE_FILE_NAMES[base]
    extension = os.path.splitext(base)[1].lstrip(".")
    return CODE_LANGUAGES.get(extension, "generic")
