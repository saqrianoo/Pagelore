from enum import Enum


class ApiKeyScopeEnum(str, Enum):
    """What an API key may do. Each scope includes the ones before it."""

    # Look things up: GET endpoints, retrieval, reranking and embeddings.
    READ = "read"
    # Also change things: projects, documents, imports, processing, evaluation.
    WRITE = "write"
    # Everything: API keys and the raw vector DB API too.
    ADMIN = "admin"

    @property
    def level(self) -> int:
        return SCOPE_LEVELS[self]

    def allows(self, required: "ApiKeyScopeEnum") -> bool:
        return self.level >= required.level


SCOPE_LEVELS = {ApiKeyScopeEnum.READ: 1, ApiKeyScopeEnum.WRITE: 2, ApiKeyScopeEnum.ADMIN: 3}
