"""The exact texts Pagelore embeds for a document, made by its own splitter.
Reads the product code from ``pkg`` (put there by kaggle_pack.py)."""
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "pkg"))
from stores.chunking.ChunkerFactory import ChunkerFactory, contextual_text  # noqa: E402
from stores.chunking.ChunkerInterface import ChunkingConfig  # noqa: E402
from stores.loaders.LoaderEnums import ContentTypeEnums  # noqa: E402
from stores.loaders.LoaderInterface import LoadedDocument, Section, clean_text  # noqa: E402


def texts(raw, size=1500):
    config = ChunkingConfig(strategy="recursive", chunk_size=size, chunk_overlap=size // 10,
                            length_unit="chars", contextual_header=True)
    text = raw.decode("utf8", "replace").replace("\x00", "")
    title = re.sub(r"[\x00-\x1f/\\]+", " ", text.split("\n", 1)[0]).strip()[:180] or "untitled"
    text = clean_text(text)
    if not text.strip():
        return []
    document = LoadedDocument(sections=[Section(text=text)], loader="text",
                              content_type=ContentTypeEnums.TEXT.value)
    return [contextual_text(c, title + ".txt", {}, None) for c in ChunkerFactory().chunk(document, config)]
