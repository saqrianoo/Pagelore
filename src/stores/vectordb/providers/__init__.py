# Providers are imported lazily by VectorDBProviderFactory so that each
# provider's client library is only required when that provider is used.
# Install one with e.g. `uv sync --extra chroma` (see pyproject.toml).
