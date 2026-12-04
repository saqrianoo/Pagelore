# Reference

<div class="grid cards" markdown>

-   :material-api:{ .lg .middle } **[API reference](api.md)**

    ---

    Every endpoint and every parameter: allowed values, defaults,
    responses, errors and examples.

-   :material-file-tree:{ .lg .middle } **[Project structure](project-structure.md)**

    ---

    The code layout, the layers, and how to add a provider.

-   :material-alert-circle-outline:{ .lg .middle } **[Limitations](limitations.md)**

    ---

    What Pagelore does not do yet, and the workarounds.

-   :material-cog-outline:{ .lg .middle } **[Settings](../configuration/index.md)**

    ---

    Every environment variable with its default.

</div>

## Glossary

The main terms are defined in [Concepts](../concepts/index.md). A few more:

BM25
:   The keyword ranking function used by the `keyword` and `hybrid` modes.
    It weighs rare words more, and repeats in long chunks less.

RRF
:   Reciprocal rank fusion: the default way `hybrid` merges the vector and
    keyword lists, using ranks only.

MMR
:   Maximal marginal relevance: the `diversity` option. It trades some
    relevance for results that don't repeat each other.

Cross-encoder
:   A model that reads the query and a passage together and scores them.
    Used by rerankers.

Contextual retrieval
:   An LLM writes a short context for each chunk, which is embedded and
    keyword-indexed with it (`llm_context`).

Small-to-big
:   Search small chunks, return the larger parent passage around them
    (`parent_chunk_size`).

Stale
:   An indexed document whose vectors were made with another vector DB or
    embedding model than the configured one.
