import asyncio
import logging
import re
import time
from typing import Any, Callable, Dict, Optional

from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

from stores.vectordb.VectorDBInterface import VectorDBInterface

logger = logging.getLogger(__name__)

# A collection name the vector DB check asks about. It need not exist: the
# question is only a cheap round trip to the server.
PROBE_COLLECTION = "pagelore_health_check"

_CREDENTIALS = re.compile(r"(://[^:/@\s]+:)[^@\s]+@")


class HealthController:
    """Readiness: can the app reach Postgres and the vector DB?"""

    def __init__(self, db_client: Optional[Callable] = None,
                 vectordb_client: Optional[VectorDBInterface] = None,
                 timeout: float = 5.0):
        self.db_client = db_client
        self.vectordb_client = vectordb_client
        self.timeout = timeout

    def _database(self) -> None:
        if self.db_client is None:
            raise RuntimeError("not connected")
        with self.db_client() as session:
            session.execute(text("SELECT 1"))

    def _vector_db(self) -> None:
        if self.vectordb_client is None:
            raise RuntimeError("not connected")
        self.vectordb_client.is_collection_existed(PROBE_COLLECTION)

    async def _check(self, name: str, probe: Callable[[], None]) -> Dict[str, Any]:
        started = time.perf_counter()
        try:
            await asyncio.wait_for(run_in_threadpool(probe), timeout=self.timeout)
            result: Dict[str, Any] = {"ok": True}
        except asyncio.TimeoutError:
            result = {"ok": False, "error": f"no answer within {self.timeout:g}s"}
        except Exception as error:  # any failure means "not ready"
            logger.warning("Health check '%s' failed: %s", name,
                           _CREDENTIALS.sub(r"\1***@", str(error)))
            # Only the error's type: the endpoint is public, and messages
            # can carry hosts or connection details.
            result = {"ok": False, "error": type(error).__name__}
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
        return result

    async def check(self) -> Dict[str, Dict[str, Any]]:
        """``{check name: {ok, latency_ms, error?}}``, the checks run together."""
        database, vector_db = await asyncio.gather(
            self._check("database", self._database),
            self._check("vector_db", self._vector_db))
        return {"database": database, "vector_db": vector_db}
