"""Fakes shared by the tests: an embedding model that needs no download,
and a PDF writer that needs no library."""
import hashlib
import re
from pathlib import Path

EMBEDDING_SIZE = 64


def hash_vector(text: str, size: int = EMBEDDING_SIZE):
    """Bag of words hashed into ``size`` buckets: texts sharing words are close."""
    vector = [0.0] * size
    for word in re.findall(r"\w+", text.lower()):
        vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % size] += 1.0
    return vector if any(vector) else [1.0] + [0.0] * (size - 1)


def make_hash_embedder(model_name: str = "hash-64"):
    from stores.embeddings.EmbeddingEnums import EmbeddingProviderEnums
    from stores.embeddings.EmbeddingInterface import EmbeddingInterface

    class HashEmbed(EmbeddingInterface):
        PROVIDER = EmbeddingProviderEnums.OPENAI_COMPATIBLE

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.calls = []

        def _embed(self, texts, input_type):
            self.calls.append(list(texts))
            return [hash_vector(t) for t in texts]

    return HashEmbed(model_name=model_name)


def write_pdf(path: Path, pages):
    """A minimal PDF with one text line per ``\\n`` on each page."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>"]
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>")
    objects.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for i, text in enumerate(pages):
        stream = "".join(f"BT /F1 12 Tf 72 {720 - 16 * j} Td ({line}) Tj ET\n"
                         for j, line in enumerate(text.split("\n")) if line)
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources "
                       f"<< /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>")
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}endstream")
    body, offsets = "%PDF-1.4\n", []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(body))
        body += f"{number} 0 obj\n{obj}\nendobj\n"
    xref = len(body)
    body += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
    body += "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
    body += (f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info << /Title (Test Paper) >> "
             f">>\nstartxref\n{xref}\n%%EOF\n")
    path.write_text(body)
