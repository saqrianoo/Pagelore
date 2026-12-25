# Embedding model experiments on EnterpriseRAG-Bench

Choose an embedding model on a sample, then embed the whole benchmark with it on
Kaggle's GPUs. The rules are those of the [ranking experiments](../ranking/README.md):
choices use the development questions, and the held-out ones are scored once.

## Steps

1. `sample.py`: the sample's hard negatives, which are the gold documents and the top
   10 of keyword and vector search for each question. Needs the loaded index.
2. `kaggle_pack.py`: builds the notebook, with question texts, document ids and the
   scripts. It holds no document texts.
3. `kaggle_compare.py` (runs there): the comparison below, and the speed of each model.
4. `questions.py`, `kaggle_embed.py` (runs there): every chunk's vector with the chosen
   model, in one or more parts, and each question's exact nearest 500 chunks.
5. `chunk_keys.py`, `merge_top.py`: put those nearest chunks into the caches of the
   ranking experiments, in place of the old vectors. The ranking scripts then compare
   fusion weights and rerankers as before. With `bge-small` this gives its known exact
   recall (44.4, 54.9 and 62.3 at 10, 50 and 100).
6. `rerank_pack.py`, `rerank_kaggle.py` (runs there): the rerankers' scores for every
   candidate of both searches, and for HotpotQA with the new embeddings.
7. `rerank_evaluate.py`: fusion weight by number of candidates, from those scores.
8. `qdrant_check.py`: loads the vectors into Qdrant through the product's provider,
   with compression, and compares its search with the exact one.

`chunk_texts.py` gives the text the product embeds for each chunk.

## Comparison

188 development questions; 3,165 pool documents and 10,000 random ones, 57,673 chunks.
A gold document's rank among all 511,962 documents is estimated from the sample. For
`bge-small` this gives 61.2 for recall@100, and the full index gives 62.3. The
estimate of recall@10 is too high (47.5 against 44.4), so models are compared on
recall@100. HotpotQA and Arabic (MIRACL, 250 questions) have their own small corpora.

Recall in percent, all dimensions:

| Model | Dimensions | @100 | @50 | HotpotQA @10 | Arabic @10 | English to Arabic @10 | Chunks/s, one T4 |
|---|---|---|---|---|---|---|---|
| **embeddinggemma-2** | 768 | **80.8** | 72.1 | **95.5** | **96.7** | 98.9 | 15 (float32) |
| harrier-oss-v1-0.6b | 1024 | 77.5 | 73.1 | 93.5 | not measured | not measured | 22 |
| snowflake-arctic-embed-l-v2.0 | 1024 | 75.2 | 67.3 | 84.9 | 95.8 | 98.1 | 46 |
| Qwen3-Embedding-0.6B | 1024 | 75.1 | 67.1 | 87.5 | not measured | not measured | 21 |
| harrier-oss-v1-270m | 640 | 70.7 | 66.3 | 92.9 | 96.1 | 99.3 | 23 (float32) |
| multilingual-e5-small | 384 | 62.3 | 55.1 | 93.2 | 95.1 | 98.5 | |
| bge-small-en-v1.5 (first run) | 384 | 61.2 | 53.5 | 91.9 | 1.6 | 19.3 | |
| granite-embedding-278m-multilingual | 768 | 60.2 | 48.3 | 85.9 | 91.0 | 97.8 | |

The two "not measured" models ran out of GPU memory on long Arabic texts.

Shorter vectors, recall@100: embeddinggemma-2 gives 79.2 with 512 dimensions and 74.5
with 256; harrier-0.6b 74.4 and 56.8; arctic 74.2 and 71.9.

Longer chunks with embeddinggemma-2:

| Characters | Chunks | @100 | @50 | @1 | Chunks/s, one T4 (mixed precision) |
|---|---|---|---|---|---|
| **1500** (the index we have) | 57,673 | 80.8 | 72.1 | 44.1 | about 30, expected |
| 2200 | 40,390 | 79.6 | 73.0 | 46.3 | 23 |
| 3000 | 30,635 | 82.8 | 75.8 | 48.5 | 19 |

The differences are within the uncertainty of 188 questions (about 5 points), so the
chunks stay at 1500 characters. Mixed precision (float32 weights, float16 matrix
products) is twice as fast as float32 and gives the same vectors.

## The whole benchmark with embeddinggemma-2

2,086,931 different texts, about 9.4 hours on two T4s. Recall@10 on the 188
development and 90 extra questions, and on HotpotQA. The new vector
results are from exact search.

| Search | Dev | Extra | HotpotQA |
|---|---|---|---|
| Vector, bge-small (Qdrant) | 39.5 | 24.4 | |
| Vector | 61.4 | 54.4 | 90.5 |
| Keyword | 70.9 | 48.9 | 74.7 |
| Hybrid, alpha 0.5 | 78.5 | 62.2 | 88.8 |
| Hybrid + MiniLM, 50 candidates, alpha 0.5 | 72.9 | 67.8 | 88.8 |
| Hybrid + gte, 100 candidates, alpha 0.4 | **85.2** | **74.4** | **94.2** |
| Hybrid + gte, 200 candidates | 86.8 | 72.2 | |

On the benchmark the rerankers' texts have the title, and gte's also one neighbor on
each side. The setup chosen with bge-small stays: 200 candidates gain 0.4 points on dev
and extra together, which is noise, for twice the work. MiniLM no longer helps.

## Compressed vectors in Qdrant

All vectors with `QDRANT_QUANTIZATION_BITS=4`, against exact search, on dev and extra
(278 questions, top 100, one at a time on a laptop):

| `QDRANT_HNSW_EF` | Same top 10 | Same top 100 | Dev recall@10 | Median time |
|---|---|---|---|---|
| exact | 100 | 100 | 61.4 | |
| default | 93.4 | 90.5 | 56.9 | 28 ms (first, cold cache) |
| 256 | 94.7 | 92.4 | 56.9 | 9 ms |
| 512 | 97.1 | 96.4 | 58.0 | 11 ms |
| **1024** | 98.3 | 98.4 | 59.1 | 10 ms |
| 2048 | 99.1 | 99.3 | 60.3 | 11 ms |

With 1024, the hybrid search gives 77.2 on dev instead of 78.5, and with gte 85.0
instead of 85.2 (extra is the same). The held-out questions are scored with these
results, not with the exact ones.

## Held-out questions

282 questions, scored once, after every choice above was final. Vector results are
from the compressed index with `QDRANT_HNSW_EF=1024`. The bge-small column is the
[ranking experiments'](../ranking/README.md) result on the same questions; its vector
results used Qdrant's default accuracy. Recall@10:

| Search | bge-small | embeddinggemma-2 |
|---|---|---|
| Vector | 37.7 | 60.9 |
| Keyword | 66.8 | 66.8 |
| Hybrid, alpha 0.5 | 63.2 | 71.4 |
| Hybrid + gte, 100 candidates, alpha 0.4, neighbors 1 | 77.6 | **80.5** |

Question by question, with the 95% range:

- The last row gains 2.9 points from the new embeddings (0.9 to 5.1; 12 questions
  better, 5 worse), and is 13.7 above keyword search (9.4 to 18.2).
- Hybrid search without a reranker gains 8.2 (4.4 to 12.1). It is now better than
  keyword search, by 4.7 (0.7 to 8.7); with bge-small it was worse.
