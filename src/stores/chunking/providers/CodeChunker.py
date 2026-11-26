from typing import Dict, List

from ..ChunkerInterface import Chunk, ChunkerInterface, DocumentText
from ..ChunkingEnums import ChunkingStrategyEnums
from ..splitting import compile_separators

# Top-level boundaries of each language, tried first, then blank lines,
# lines, words and characters (the order matters: the first separator found
# splits the text, longer pieces are split by the ones after it).
_TAIL = [r"\n\s*\n", r"\n", r"\s+", ""]
_C_LIKE = [r"\n(?=(?:struct|enum|union|typedef|class|namespace|template)\b)",
           r"\n(?=[A-Za-z_][\w\s\*&:<>,]*\([^;]*\)\s*\{)", r"\n(?=\s*(?:if|for|while|switch|do)\b)"]
LANGUAGE_SEPARATORS: Dict[str, List[str]] = {
    "python": [r"\n(?=class\s)", r"\n(?=(?:async\s+)?def\s)", r"\n(?=@)",
               r"\n(?=[ \t]+(?:async\s+)?def\s)", r"\n(?=[ \t]+@)"],
    "javascript": [r"\n(?=(?:export\s+)?(?:default\s+)?(?:async\s+)?function\b)",
                   r"\n(?=(?:export\s+)?(?:default\s+)?class\b)",
                   r"\n(?=(?:export\s+)?(?:const|let|var)\s)", r"\n(?=\s*(?:if|for|while|switch)\b)"],
    "go": [r"\n(?=func\s)", r"\n(?=type\s)", r"\n(?=(?:var|const)\s)",
           r"\n(?=\s*(?:if|for|switch|select)\b)"],
    "rust": [r"\n(?=(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s)",
             r"\n(?=(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|impl|mod|const|static|type)\b)",
             r"\n(?=\s*(?:if|for|while|loop|match)\b)"],
    "java": [r"\n(?=(?:public|private|protected|abstract|final|static|\s)*(?:class|interface|enum|record)\s)",
             r"\n(?=\s+(?:public|private|protected|static|final|synchronized|abstract)\s)",
             r"\n(?=\s*(?:if|for|while|switch|do|try)\b)"],
    "kotlin": [r"\n(?=(?:\w+\s+)*(?:class|interface|object)\s)", r"\n(?=(?:\w+\s+)*fun\s)",
               r"\n(?=\s*(?:if|for|while|when|do)\b)"],
    "scala": [r"\n(?=(?:\w+\s+)*(?:class|object|trait)\s)", r"\n(?=\s*def\s)",
              r"\n(?=\s*(?:if|for|while|match)\b)"],
    "swift": [r"\n(?=(?:\w+\s+)*(?:class|struct|enum|protocol|extension)\s)",
              r"\n(?=(?:\w+\s+)*func\s)", r"\n(?=\s*(?:if|for|while|switch|guard)\b)"],
    "csharp": [r"\n(?=(?:\w+\s+)*(?:class|interface|struct|enum|record|namespace)\s)",
               r"\n(?=\s+(?:public|private|protected|internal|static|async|override|virtual)\s)",
               r"\n(?=\s*(?:if|for|foreach|while|switch|try)\b)"],
    "php": [r"\n(?=(?:\w+\s+)*(?:class|interface|trait|function)\s)",
            r"\n(?=\s+(?:public|private|protected|static)?\s*function\s)",
            r"\n(?=\s*(?:if|for|foreach|while|switch)\b)"],
    "ruby": [r"\n(?=(?:class|module)\s)", r"\n(?=\s*def\s)", r"\n(?=\s*(?:if|unless|while|case)\b)"],
    "lua": [r"\n(?=(?:local\s+)?function\s)", r"\n(?=\s*(?:if|for|while|repeat)\b)"],
    "perl": [r"\n(?=sub\s)", r"\n(?=package\s)"],
    "r": [r"\n(?=[\w.]+\s*(?:<-|=)\s*function)", r"\n(?=\s*(?:if|for|while)\b)"],
    "julia": [r"\n(?=(?:function|struct|module|macro)\s)"],
    "elixir": [r"\n(?=\s*defmodule\s)", r"\n(?=\s*defp?\s)"],
    "haskell": [r"\n(?=\S+\s*::)", r"\n(?=(?:data|type|newtype|class|instance)\s)"],
    "solidity": [r"\n(?=(?:contract|interface|library|struct|enum)\s)",
                 r"\n(?=\s*(?:function|modifier|event|constructor)\b)"],
    "proto": [r"\n(?=(?:message|service|enum|oneof)\s)", r"\n(?=\s*rpc\s)"],
    "sql": [r";\s*\n", r"\n(?=\s*(?:SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|DROP|WITH)\b)"],
    "shell": [r"\n(?=(?:function\s+)?[\w-]+\s*\(\)\s*\{)", r"\n(?=\s*(?:if|for|while|case)\b)"],
    "powershell": [r"\n(?=function\s)", r"\n(?=\s*(?:if|foreach|for|while|switch)\b)"],
    "css": [r"\n(?=@media)", r"\n(?=[^\s{}][^{}]*\{)"],
    "hcl": [r"\n(?=(?:resource|data|module|variable|output|provider|locals|terraform)\b)"],
    "cobol": [r"\n(?=\s*\S+\s+(?:DIVISION|SECTION)\.)"],
    "c": _C_LIKE,
    "cpp": _C_LIKE,
}
LANGUAGE_SEPARATORS["typescript"] = LANGUAGE_SEPARATORS["javascript"] + [
    r"\n(?=(?:export\s+)?(?:interface|type|enum|namespace)\s)"]
for _language, _separators in LANGUAGE_SEPARATORS.items():
    LANGUAGE_SEPARATORS[_language] = _separators + _TAIL


class CodeChunker(ChunkerInterface):
    """Source code split at class / function / block boundaries of its
    language (``language`` option, else from the file extension), then at
    blank lines and lines, merged up to ``chunk_size``."""

    STRATEGY = ChunkingStrategyEnums.CODE
    DESCRIPTION = "Source code split at class and function boundaries of its language"

    def split(self, document: DocumentText) -> List[Chunk]:
        language = self.config.language or document.document.metadata.get("language") or ""
        separators = LANGUAGE_SEPARATORS.get(language, _TAIL)
        text = document.text
        spans = self.split_range(text, 0, len(text), compile_separators(separators, True))
        return self.chunks_from_spans(text, spans, **({"language": language} if language else {}))
