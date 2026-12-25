# Reranking

A reranker (cross-encoder) reads the query **together with** each candidate
and scores how well the candidate answers it. That is slower than comparing
embeddings but more accurate, so it is used on a short list: retrieval finds
the candidates, and the reranker puts them in order.

```bash
curl -X POST localhost:8000/api/v1/projects/1/retrieve -H 'Content-Type: application/json' \
     -d '{"query": "What is the refund policy?", "mode": "hybrid", "rerank": true}'
```

## Set up a reranker

Set `RERANKER_PROVIDER` (and usually `RERANKER_MODEL`), install its extra,
then restart.

```ini
RERANKER_PROVIDER="SENTENCE_TRANSFORMERS"
RERANKER_MODEL="BAAI/bge-reranker-v2-m3"
```

| `RERANKER_PROVIDER` | Extra | Default model | Notes |
|---|---|---|---|
| `SENTENCE_TRANSFORMERS` | `sentence-transformers` | `cross-encoder/ms-marco-MiniLM-L6-v2` | Any CrossEncoder (bge-reranker, mxbai-rerank, ...), run locally. `RERANKER_DEVICE`, `RERANKER_MAX_LENGTH`, `RERANKER_TRUST_REMOTE_CODE` |
| `FASTEMBED` | `fastembed` | `Xenova/ms-marco-MiniLM-L-6-v2` | ONNX cross-encoders, no PyTorch |
| `COHERE` | `cohere` | `rerank-v3.5` | `RERANKER_URL` for Cohere on Azure AI Foundry |
| `VOYAGE` | `voyage` | `rerank-2.5` | |
| `JINA` | `jina` | `jina-reranker-v2-base-multilingual` | |
| `BEDROCK` | `bedrock` | `amazon.rerank-v1:0` | AWS credentials and `AWS_REGION`; also `cohere.rerank-v3-5:0` or a model ARN |
| `GEMINI` | `gemini` | `semantic-ranker-default@latest` | The Vertex AI Ranking API, with Application Default Credentials and `GOOGLE_CLOUD_PROJECT` |
| `OPENROUTER` | `rerank-http` | `cohere/rerank-v3.5` | Needs `RERANKER_API_KEY` |
| `HUGGINGFACE` | `rerank-http` | | A Text Embeddings Inference server or Inference Endpoint at `RERANKER_URL` |
| `OPENAI_COMPATIBLE` | `rerank-http` | | Any server with a Cohere / Jina-style `POST /rerank`: vLLM, llama.cpp (`--reranking`), Infinity, Together, ... `RERANKER_URL` is required |
| `LOCALAI`, `LEMONADE`, `LITELLM` | `rerank-http` | | Their rerank endpoints, at their default local URLs unless `RERANKER_URL` is set |

OpenAI, Azure OpenAI, Mistral, Ollama and LM Studio have no rerank API, so
those values are refused at startup, with the alternatives listed. For a
reranker on your own machine, use `SENTENCE_TRANSFORMERS` or `FASTEMBED`,
or serve one with llama.cpp or LocalAI.

Local rerankers load their model at startup (and download it the first
time). Hosted rerankers are not called at startup, so a wrong key shows up
on the first rerank (502).

`GET /api/v1/rerank/model` shows the configured reranker.

## Options

| Option | Default | |
|---|---|---|
| `rerank` | `RERANK_BY_DEFAULT` (off) | `true` reranks this request, `false` skips it |
| `rerank_candidates` | `4 x top_k`, at least 20, at most 100 | How many of the best candidates (after filters and de-duplication) the reranker scores, from `top_k` to 200. Candidates outside the pool are dropped |
| `rerank_threshold` | none | Drop results the reranker scores below this. The scale is the model's: 0-1 for the hosted APIs, raw logits for some local cross-encoders |
| `rerank_neighbors` | `0` | The reranker reads each candidate with this many chunks before and after it (0 to 10). More accurate on long documents, and slower. The results keep their own text |

- Asking for `rerank` with no reranker configured returns **409**, and a
  reranker that fails returns **502**.
- Reranked results carry the reranker's `score`, plus the
  `retrieval_score` and `retrieval_rank` they had before.
- The response names the `reranker`, and `stats` reports `reranked` and
  `rerank_ms`.
- `diversity` still works: MMR then uses the reranker's scores for
  relevance.
- The reranker reads each text under its document's title (the file name
  without its extension), which a chunk often doesn't repeat.
- With parents, the reranker scores the parent text.
- A request with only a `vector` has no text to rerank against. That is an
  error if `rerank` was `true`, and a warning if reranking came from
  `RERANK_BY_DEFAULT`.

## Choosing a model

The default MiniLM model is small and runs on a CPU. On a GPU, a larger
model finds clearly more. For English documents we recommend
[`Alibaba-NLP/gte-reranker-modernbert-base`](https://huggingface.co/Alibaba-NLP/gte-reranker-modernbert-base)
(150 million parameters, Apache 2.0):

```ini
RERANKER_PROVIDER="SENTENCE_TRANSFORMERS"
RERANKER_MODEL="Alibaba-NLP/gte-reranker-modernbert-base"
```

```json
{"query": "...", "mode": "hybrid", "alpha": 0.4, "candidates": 100,
 "rerank": true, "rerank_candidates": 100, "rerank_neighbors": 1}
```

Recall@10, in percent (how many of the right documents are in the first 10):

| Search | EnterpriseRAG-Bench | HotpotQA | Reranking time |
|---|---|---|---|
| Keyword | 66.8 | 74.7 | |
| Hybrid | 63.2 | 86.7 | |
| Hybrid + MiniLM, 50 candidates | 66.9 | 87.7 | 0.1 s |
| Hybrid + gte, 50 candidates | 72.2 | 92.0 | 0.7 s |
| Hybrid + gte, 100 candidates, `alpha` 0.4 | 76.5 | **92.3** | 1.4 s |
| The same with `rerank_neighbors: 1` | **77.6** | | 3.4 s |

- EnterpriseRAG-Bench has 512,000 company documents. The numbers are for 282
  questions that were not used to choose the setup. The gain of the last row
  over keyword search is 10.8 points (95% range: 7.0 to 14.9). HotpotQA: 1,000
  questions on 66,581 paragraphs of one chunk each, so without neighbors.
- The time is per query, on one NVIDIA T4 in half precision, with queries
  scored together in large batches. Pagelore loads models in their default
  precision, so expect it to be slower. On a CPU, stay with MiniLM or rerank
  fewer candidates.
- The rankings were computed from saved search results with Pagelore's fusion,
  not through the API.
- gte reads **English only**. For Arabic and other languages use
  `BAAI/bge-reranker-v2-m3` (568 million parameters). On the English
  development questions it found 78 to 79, where gte found 80 to 83. We have
  not measured it on Arabic.
- These numbers used the embedding model `BAAI/bge-small-en-v1.5`. With
  `google/embeddinggemma-2` on the same 282 questions, hybrid search found
  71.4 and the setup of the last row **80.5**. On HotpotQA, gte with 100
  candidates found 94.2.
- With that model MiniLM no longer helped: on the development questions
  hybrid search found 73.2 alone, 71.2 with MiniLM and 81.7 with gte. With a
  strong embedding model, use a strong reranker or none.
- Without a reranker, keep `alpha` at 0.5: on HotpotQA, 0.4 found 85.4 instead
  of 86.7.

## Rerank any texts

`POST /api/v1/rerank` reranks a list of texts without a project:

```bash
curl -X POST localhost:8000/api/v1/rerank -H 'Content-Type: application/json' \
     -d '{"query": "refund policy", "documents": ["...", "..."], "top_n": 3}'
```

It returns `[{index, score}]`, best first (`return_documents: true` adds the
text), for up to 1000 documents per request.

## Settings

| Setting | |
|---|---|
| `RERANKER_PROVIDER` | Empty: no reranker |
| `RERANKER_MODEL` | Default: the provider's default model |
| `RERANKER_API_KEY` | For hosted providers |
| `RERANKER_URL` | Custom endpoint |
| `RERANKER_DEVICE`, `RERANKER_MAX_LENGTH`, `RERANKER_TRUST_REMOTE_CODE` | Local models |
| `RERANK_BY_DEFAULT` | Rerank requests that don't set `rerank` |
