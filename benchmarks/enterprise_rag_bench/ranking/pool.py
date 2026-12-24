"""The documents to rerank: each question's first 100 documents after fusion,
with their best chunk, title and text.

usage: pool.py out.pkl part[,part] cache.pkl...   (part: dev, extra, test)
"""
import os
import pickle
import sys

import psycopg
import rank

ALPHA, DEPTH, SIZE = 0.4, 100, 100
DSN = os.environ.get("ERB_DSN", "postgresql://pagelore@127.0.0.1:5545/erb_bench")
data = rank.load(*sys.argv[3:])
pool = {}
for question in (q for part in sys.argv[2].split(",") for q in rank.split(part)):
    found = data["found"][question]
    chunks = rank.fuse([c for c, _ in found["vector100"]],
                       [c for c, _ in found["keyword"][:DEPTH]], ALPHA)
    first = {}
    for chunk_id in chunks:
        first.setdefault(data["chunks"][chunk_id][2], chunk_id)
    pool[question] = list(first.items())[:SIZE]
wanted = sorted({c for docs in pool.values() for _, c in docs})
with psycopg.connect(DSN) as db:
    rows = db.execute(
        "select c.chunk_id, c.document_id, c.chunk_index, c.chunk_text, d.file_name, "
        "d.user_metadata->>'source' from chunks c join documents d using (document_id) "
        "where c.chunk_id = any(%s)", (wanted,)).fetchall()
    chunks = {r[0]: {"document": r[1], "index": r[2], "text": r[3], "title": r[4],
                     "source": r[5]} for r in rows}
    documents = dict(db.execute(
        "select document_id, (select string_agg(s->>'text', E'\\n\\n') "
        "from jsonb_array_elements(sections) s) from documents where document_id = any(%s)",
        (sorted({c["document"] for c in chunks.values()}),)).fetchall())
questions = {q: data["questions"][q]["question"] for q in pool}
pickle.dump({"pool": pool, "chunks": chunks, "documents": documents, "questions": questions},
            open(sys.argv[1], "wb"))
sizes = sorted(len(t) for t in documents.values())
print(len(pool), "questions,", len(chunks), "chunks,", len(documents), "documents; characters",
      "median", sizes[len(sizes) // 2], "90%", sizes[len(sizes) * 9 // 10], "sum", sum(sizes))
