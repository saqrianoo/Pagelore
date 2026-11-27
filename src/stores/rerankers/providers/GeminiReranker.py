from typing import List, Optional

import google.auth
from google.auth.transport.requests import AuthorizedSession

from ..RerankerEnums import RerankerProviderEnums
from ..RerankerInterface import RerankerError, RerankerInterface, scores_from_results


class GeminiReranker(RerankerInterface):
    """Google's semantic ranker through the Vertex AI Ranking API (Vertex AI
    Search / Discovery Engine): semantic-ranker-default@latest,
    semantic-ranker-fast@latest, ... Scores are 0-1 relevance.

    The Gemini API has no rerank endpoint, so this needs Google Cloud
    credentials (Application Default Credentials: ``gcloud auth
    application-default login`` or a service account) with the Discovery
    Engine API enabled, not an API key. The project is ``project`` or the
    credentials' default project."""

    PROVIDER = RerankerProviderEnums.GEMINI
    MAX_BATCH_SIZE = 200  # records per rank request
    DEFAULT_URL = "https://discoveryengine.googleapis.com/v1"
    LOCATION = "global"
    SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]

    def __init__(self, model_name: str, project: Optional[str] = None,
                       api_key: Optional[str] = None, base_url: Optional[str] = None,
                       timeout: float = 60.0, **kwargs):
        super().__init__(model_name, **kwargs)
        if api_key:
            raise ValueError(
                "GEMINI reranking uses the Vertex AI Ranking API, which takes Google Cloud "
                "credentials, not an API key: leave RERANKER_API_KEY empty and set "
                "GOOGLE_CLOUD_PROJECT (or use COHERE, VOYAGE, JINA, ...).")
        self.project = project
        self.base_url = (base_url or self.DEFAULT_URL).rstrip("/")
        self.timeout = timeout
        self.session = None

    def connect(self):
        credentials, default_project = google.auth.default(scopes=self.SCOPES)
        self.project = self.project or default_project
        if not self.project:
            raise ValueError("GEMINI reranking needs a Google Cloud project: set "
                             "GOOGLE_CLOUD_PROJECT.")
        self.session = AuthorizedSession(credentials)

    def disconnect(self):
        if self.session is not None:
            self.session.close()
        self.session = None

    @property
    def rank_url(self) -> str:
        return (f"{self.base_url}/projects/{self.project}/locations/{self.LOCATION}/"
                "rankingConfigs/default_ranking_config:rank")

    def _rerank(self, query: str, documents: List[str]):
        body = {
            "model": self.model_name,
            "query": query,
            "records": [{"id": str(i), "content": document}
                        for i, document in enumerate(documents)],
            "topN": len(documents),
            "ignoreRecordDetailsInResponse": True,
        }
        response = self.session.post(self.rank_url, json=body, timeout=self.timeout,
                                     headers={"x-goog-user-project": self.project})
        if not response.ok:
            raise RerankerError(f"GEMINI HTTP {response.status_code}: {response.text[:500]}")
        records = response.json().get("records", [])
        # JSON omits a score of 0.
        return scores_from_results(
            [{"index": int(r["id"]), "score": r.get("score", 0.0)} for r in records],
            len(documents))
