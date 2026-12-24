# Hybrid search

Embeddings find chunks that mean the same thing in other words, but they are
weak on exact tokens: names, error codes, part numbers and rare terms.
Keyword search is the opposite. Pagelore has both, and can fuse them.

```bash
curl -X POST localhost:8000/api/v1/projects/1/retrieve -H 'Content-Type: application/json' \
     -d '{"query": "error XK-2041 license server", "mode": "hybrid", "alpha": 0.5}'
```

| `mode` | Uses | Good for |
|---|---|---|
| `vector` | Embeddings | Questions in natural language, paraphrases |
| `keyword` | BM25 over Postgres full-text search | Exact names, codes, rare terms |
| `hybrid` | Both, fused | Most real queries: the safest default once you have measured it |

## Keyword search (BM25)

Every chunk gets a Postgres full-text vector (a `tsvector` with a GIN index),
built when the chunk is stored, from its text and its LLM-written context.

The `keyword` mode ranks the chunks that contain the query words with
[Okapi BM25](https://en.wikipedia.org/wiki/Okapi_BM25) (k1 1.2, b 0.75):

- words that are rare in the project weigh more;
- repeats in a long chunk weigh less than in a short one.

Postgres' own `ts_rank` has no document frequency, so Pagelore computes
BM25 in SQL from the matching chunks' vectors. Words are stemmed and stop
words dropped according to the project's language.
`stats.keyword_terms` shows what was searched.

### Large projects

Computing BM25 from every matching chunk gets slow as a project grows: with
2 million chunks, a question took over a minute. So Pagelore also keeps a
**compact keyword index** in Postgres: for each word, the chunks that hold it
and its weight in each, 4 bytes per chunk. With it, the same questions take
about 0.1 s (measured on a laptop with 2.1 million chunks), and find
practically the same chunks.

There is nothing to set up:

- New documents are found at once. They are searched directly until a
  background job merges them into the compact index, which it does once
  `KEYWORD_INDEX_MERGE_CHUNKS` (default 2,000) chunks of a project are
  waiting. Smaller projects never need it.
- Filters, permissions, deleted documents and new versions apply at once.
  They are checked on every search, not stored in the index.
- The merge runs in the processes that run [background
  jobs](../ingestion/jobs.md): with `JOB_WORKERS=0` everywhere, nothing is
  merged.
- After upgrading, existing projects are merged in the background, about
  3,500 chunks per second. A project is searched the old way while more than
  50,000 of its chunks are waiting.
- The index took about 1 KB per chunk.
- In a very large project, a page filter that few chunks meet, without a
  document filter, can still take several seconds.

`KEYWORD_INDEX_MERGE_CHUNKS=0` turns it off.

### Matching

| `keyword_match` | |
|---|---|
| `any` (default) | Chunks with any query word, best first |
| `all` | Web search syntax: every word must appear, `"quoted phrases"` must appear in order, `-word` excludes a word, and `or` gives alternatives |

```json
{"query": "\"notice period\" contractor -draft", "mode": "keyword", "keyword_match": "all"}
```

### Language

A project's `text_search_language` (default `TEXT_SEARCH_LANGUAGE`,
`arabic_english`) picks the stemmer and stop words. Set it when you create the
project, or `PATCH` it later, which rebuilds the project's keyword index.

- Use `simple` for no stemming, or for languages Postgres has no stemmer
  for.
- `GET /api/v1/data/text-search-languages` lists the choices (arabic_english,
  english, arabic, german, french, spanish, ... on a standard install).
- Projects with different languages can be searched together; each is
  searched with its own language.
- `arabic_english`, the default, stems each word in its own language:
  Arabic words as `arabic` does, English words as `english` does (with its
  stop words). So Arabic, English and mixed documents, and mixed queries
  such as «حجز booking», all work in one project. Postgres tells the two
  apart by script: words of plain ASCII letters are English. For languages
  that share the Latin script (French and English, say), a project has one
  stemmer: pick that language, or `simple`.

### Arabic

Arabic is written many ways for the same word, and people type the plain
forms. Pagelore normalizes documents and queries the same way before
indexing, whatever the project's language:

- harakat (short vowel marks) and tatweel (ـ) are removed: «مَدْرَسَةٌ»
  matches «مدرسة», «مـــدرسة» matches «مدرسة»;
- أ, إ, آ and ٱ become ا: «أحمد» matches «احمد»;
- final ى becomes ي: «مستشفى» matches «مستشفي»;
- the Persian letters ی and ک become ي and ك;
- Arabic punctuation (، ؛ ؟ ٪) and « » become their ASCII forms, so they
  are never read as part of a word;
- ة and ه: «مدرسة» matches «مدرسه» (see below for how).

The Arabic stemmer of `arabic_english` (and `arabic`) also removes «ال», «و»,
«ب» and suffixes, so «المدرسة» matches «مدرسة»; the other languages keep «ال»
as part of the word. It doesn't join broken plurals («فندق», «فنادق»).
`arabic` leaves English words as they are: prefer `arabic_english`.

Both also drop common Arabic function words («في», «من», «التي», «ما»,
«كيف», ...), as `english` drops "the" and "and". Postgres' `arabic` has no
stop words, and in a project that is mostly English these words are rare
enough for BM25 to weigh them heavily: an Arabic question about an English
document, such as «ما هي فائدة caching في الـ API؟», would otherwise rank the
Arabic documents first.

How ة and ه are matched depends on the language:

- `english`, `simple` and the others: ة becomes ه.
- `arabic` and `arabic_english`: a word-final ه becomes ة, and the stemmer
  removes it, so «المدرسه» matches «المدرسة» and «مدرسة». Turning ة into ه
  instead would stop the stemmer from removing «ال» from such words. The
  stemmer removes a pronoun ه too («كتابه» and «كتابة» both become «كتاب»),
  and a few words whose root ends in ه, written with «ال» («الفقه»,
  «الوجه»), no longer match the form without it.

In `arabic` and `arabic_english`, accented Latin letters also lose their
accents (é becomes e): Postgres sends only plain-ASCII words to the English
stemmer, so «café» and «résumés» are stemmed too, and «resume» finds
«résumé».

## Fusion

The `hybrid` mode runs both searches and fuses the two lists.

=== "Reciprocal rank fusion (default)"

    ```json
    {"mode": "hybrid", "fusion": "rrf", "alpha": 0.5, "rrf_k": 60}
    ```

    Each list adds `weight / (rrf_k + rank)` to a chunk's score, with the
    vector list's weight `alpha` and the keyword list's `1 - alpha`. It uses
    ranks only, so the score scales of the two lists don't matter. A larger
    `rrf_k` (1 to 1000) flattens the difference between top and lower ranks.

=== "Relative score fusion"

    ```json
    {"mode": "hybrid", "fusion": "relative_score", "alpha": 0.7}
    ```

    Each list's scores are scaled to 0-1 (min-max), then added with the
    weights. It keeps how much better the first result is than the next,
    which RRF throws away.

`alpha` is 1 for vectors only and 0 for keywords only. Each hybrid result
reports its `vector_score` / `vector_rank` and `keyword_score` /
`keyword_rank`; a field is absent when the chunk was not in that list.

The best `alpha` depends on the documents and on what follows: with a strong
reranker, a little more keyword weight (`0.4`) worked best in
[our measurements](reranking.md#choosing-a-model).

## Notes

- Filters, `dedupe`, `neighbors`, `max_per_document`, parents and
  reranking work in every mode.
- `diversity` uses the embeddings in the vector mode and word overlap
  (Jaccard) in the others.
- The keyword index lives in Postgres and always matches the chunks, so the
  keyword mode keeps working while the vector index needs a reindex.
- `score_threshold` uses each mode's own scale: the vector DB's similarity,
  BM25 scores, or the fused score. BM25 scores can't be compared across
  projects with different languages, or with vector scores; to mix them,
  use fusion, not `score_threshold`.
- Hybrid also takes `vector` instead of embedding `query`; the keyword
  search still uses `query`.
