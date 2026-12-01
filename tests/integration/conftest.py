import pytest
from sqlalchemy import text

pytestmark = pytest.mark.integration


class Api:
    """Small helpers over the TestClient for the integration tests."""

    def __init__(self, env, sample_files):
        self.env = env
        self.client = env.client
        self.files = sample_files

    def create_project(self, name="demo", expect=201, **body):
        response = self.client.post("/api/v1/projects", json={"project_name": name, **body})
        assert response.status_code == expect, response.text
        return response.json()

    def upload(self, project_id, names=(), raw=None, expect=200, **form):
        """Upload sample files by name, and/or ``raw`` (name, bytes) pairs."""
        files = [("files", (name, (self.files / name).read_bytes())) for name in names]
        files += [("files", (name, content)) for name, content in (raw or [])]
        response = self.client.post(f"/api/v1/projects/{project_id}/documents", files=files,
                                    data={k: str(v).lower() if isinstance(v, bool) else str(v)
                                          for k, v in form.items()})
        assert response.status_code == expect, response.text
        return response.json()

    def upload_one(self, project_id, name=None, raw=None, **form):
        result = self.upload(project_id, [name] if name else (), [raw] if raw else None,
                             **form)["results"][0]
        assert result["status"] == "indexed", result
        return result["document"]

    def documents(self, project_id, **params):
        response = self.client.get(f"/api/v1/projects/{project_id}/documents",
                                   params={"page_size": 200, **params})
        assert response.status_code == 200, response.text
        return response.json()

    def chunks(self, project_id, document_id):
        response = self.client.get(
            f"/api/v1/projects/{project_id}/documents/{document_id}/chunks",
            params={"page_size": 200})
        assert response.status_code == 200, response.text
        return response.json()["chunks"]

    def index(self, project_id):
        response = self.client.get(f"/api/v1/projects/{project_id}/index")
        assert response.status_code == 200, response.text
        return response.json()

    def reindex(self, project_id, expect=200, **body):
        response = self.client.post(f"/api/v1/projects/{project_id}/reindex", json=body)
        assert response.status_code == expect, response.text
        return response.json()

    def retrieve(self, project_id, expect=200, **body):
        response = self.client.post(f"/api/v1/projects/{project_id}/retrieve", json=body)
        assert response.status_code == expect, response.text
        return response.json()

    def worker(self, **settings):
        """A job worker (no threads) over the test app; ``settings``
        override JOB_* values, e.g. JOB_MAX_ATTEMPTS=1."""
        import main
        from utils.config import get_settings
        base = get_settings()
        merged = base.model_copy(update=settings) if settings else base
        return main.make_job_worker(self.env.app, merged)

    def run_jobs(self, **settings):
        """Run every queued job; their ids."""
        return self.worker(**settings).run_pending()

    def job(self, project_id, job_id, expect=200):
        response = self.client.get(f"/api/v1/projects/{project_id}/jobs/{job_id}")
        assert response.status_code == expect, response.text
        return response.json()

    def run_job(self, project_id, job_id):
        """Run the queued jobs, then return this one (it must be finished)."""
        self.run_jobs()
        job = self.job(project_id, job_id)
        assert job["status"] in ("succeeded", "failed", "cancelled"), job
        return job

    def sql(self, statement, **params):
        with self.env.engine.connect() as connection:
            return connection.execute(text(statement), params).scalar()

    def chunk_count(self, project_id=None):
        if project_id is None:
            return self.sql("select count(*) from chunks")
        return self.sql("select count(*) from chunks where project_id = :p", p=project_id)

    def vector_count(self, collection_name):
        info = self.env.app.state.vectordb_client.get_collection_info(collection_name)
        return info.get("record_count") if info else None


@pytest.fixture
def api(app_env, sample_files):
    return Api(app_env, sample_files)
