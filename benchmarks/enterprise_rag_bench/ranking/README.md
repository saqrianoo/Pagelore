# Ranking experiments on EnterpriseRAG-Bench

Compare fusion weights, rerankers, reranking depth and text sizes without
searching again: the candidates are cached once, and rerankers score them on
Kaggle's GPUs.

**Rules.** Choices are made on the development questions only. The held-out
questions are scored once, after the choices are final. They are not fully
unseen: our first run's totals were computed on all questions.

| Part | Questions | |
|---|---|---|
| `dev` | 188 | 40% of the questions with gold documents, split within each type |
| `extra` | 90 | The benchmark's metadata questions, without 10 that share gold documents with the main ones |
| `test` | 282 | Held out |

`split.json` holds the ids; `split.py` made it.

## Steps

They need the loaded benchmark index: Postgres (`ERB_DSN`), Qdrant
(`ERB_QDRANT`), and the archive `all_documents.zip` (`ERB_ZIP`).

1. `cache.py`: each question's keyword and vector candidates. `reproduce.py`
   checks that they give the first run's results. `cache.py` uses the fast
   in-memory BM25 of that run (`bmfast.py`), which is not in the repository yet,
   so this step cannot be repeated from the repository alone.
2. `pool.py`, `kaggle_pack.py`: the documents to rerank, as a notebook. It
   holds questions, document ids and positions, no document texts.
3. `kaggle_rerank.py` (runs there): 4 rerankers with 3 text sizes.
4. `evaluate.py`: recall@10 for each, and the paired difference with keyword
   search.
5. `final_work.py`, `final_pack.py`, `final_kaggle.py`, `final_evaluate.py`:
   the same for the chosen setup, on the text the product gives the reranker,
   plus HotpotQA as a second check.

`rank.py` has the fusion and the paired bootstrap that the others share.

## Result

Setup, fixed before the held-out questions were scored:
`gte-reranker-modernbert-base`, `candidates` 100, `alpha` 0.4,
`rerank_candidates` 100, `rerank_neighbors` 1. Recall@10 in percent:

| | dev | extra | **test (held out)** | HotpotQA |
|---|---|---|---|---|
| Keyword | 70.9 | 48.9 | 66.8 | 74.7 |
| First run: hybrid + MiniLM | 67.2 | | 67.0 | |
| MiniLM with title, 50 candidates, `alpha` 0.5 | 69.8 | 56.7 | 66.9 | 87.7 |
| gte, 50 candidates, `alpha` 0.5 | 79.4 | 62.2 | 72.2 | 92.0 |
| gte, 100 candidates, `alpha` 0.4 | 80.3 | 67.8 | 76.5 | 92.3 |
| The same, one neighbor on each side (chosen) | 82.4 | 67.8 | **77.6** | |

Chosen setup, paired difference on the held-out questions (95% range):
+10.8 over keyword (+7.0 to +14.9; better on 47 questions, worse on 8), +10.6
over the first run's hybrid + MiniLM (+6.9 to +14.6), +1.1 over no neighbors
(+0.0 to +2.4).

HotpotQA has one chunk per paragraph, so no neighbors.
