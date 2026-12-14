import logging
import os
import shutil
from typing import List, Optional, Tuple

from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from .BaseController import BaseController
from .VectorDBController import VectorDBController
from models import ProjectModel
from models.db_schemes import Project
from stores.chunking.ChunkerInterface import ChunkingConfig
from stores.graph.settings import GraphSettings
from utils.config import get_settings


class ProjectNotFoundError(LookupError):
    def __init__(self, project_id: int):
        super().__init__(f"Project {project_id} does not exist.")


class ProjectExistsError(Exception):
    def __init__(self, project_name: str):
        super().__init__(f"A project named '{project_name}' already exists.")


class UnknownTextSearchLanguageError(ValueError):
    def __init__(self, language: str, available: List[str]):
        super().__init__(f"Unknown text search language '{language}'. Available: "
                         f"{', '.join(available)}.")


def chunking_overrides(options: Optional[dict]) -> Optional[dict]:
    """Validate chunking options (against the configured defaults) and keep
    only the ones that were set, normalized. Raises ``ChunkingError``."""
    options = {k: v for k, v in (options or {}).items() if v is not None}
    if not options:
        return None
    config = ChunkingConfig.from_settings(get_settings(), **options).to_dict()
    return {name: config[name] for name in options}


class ProjectController(BaseController):
    """Projects and their vector DB collection. Each project stores its
    vectors in one collection (``pagelore_project_<id>`` unless named at
    creation; several projects may share a named one, their vectors are told
    apart by ``project_id``)."""

    def __init__(self, project_model: ProjectModel, vectordb_controller: VectorDBController):
        super().__init__()
        self.project_model = project_model
        self.vectordb_controller = vectordb_controller
        self.logger = logging.getLogger("pagelore.projects")

    def get_project_files_dir(self, project_id: int) -> str:
        """Where a project's uploaded files are kept."""
        return os.path.join(self.files_dir, str(project_id))

    # ------------------------- async API -------------------------

    async def create_project(self, project_name: str, description: Optional[str] = None,
                                   collection_name: Optional[str] = None,
                                   chunking: Optional[dict] = None,
                                   text_search_language: Optional[str] = None,
                                   graph: Optional[dict] = None) -> Project:
        return await run_in_threadpool(self._create_project, project_name, description,
                                       collection_name, chunking, text_search_language, graph)

    async def get_project(self, project_id: int) -> Project:
        return await run_in_threadpool(self._get_project, project_id)

    async def list_projects(self, page: int, page_size: int,
                            project_ids: Optional[List[int]] = None) -> Tuple[List[Project], int]:
        return await run_in_threadpool(self.project_model.list_projects, page, page_size,
                                       project_ids)

    async def update_project(self, project_id: int, **values) -> Project:
        return await run_in_threadpool(self._update_project, project_id, values)

    async def delete_project(self, project_id: int) -> None:
        await run_in_threadpool(self._delete_project, project_id)

    async def text_search_languages(self) -> List[str]:
        return await run_in_threadpool(self.project_model.text_search_languages)

    # ------------------------- sync implementation -------------------------

    def _get_project(self, project_id: int) -> Project:
        project = self.project_model.get_project(project_id)
        if project is None:
            raise ProjectNotFoundError(project_id)
        return project

    def _text_search_language(self, language: Optional[str]) -> str:
        """``language`` (default: the configured one), checked against the
        database's text search configurations."""
        language = (language or get_settings().TEXT_SEARCH_LANGUAGE).strip().lower()
        available = self.project_model.text_search_languages()
        if language not in available:
            raise UnknownTextSearchLanguageError(language, available)
        return language

    def _create_project(self, project_name: str, description: Optional[str],
                              collection_name: Optional[str], chunking: Optional[dict],
                              text_search_language: Optional[str] = None,
                              graph: Optional[dict] = None) -> Project:
        chunking = chunking_overrides(chunking)
        language = self._text_search_language(text_search_language)
        graph = GraphSettings.from_dict(graph).to_dict() if graph is not None else None
        try:
            project = self.project_model.create_project(
                project_name=project_name, description=description,
                collection_name=collection_name, chunking=chunking,
                text_search_language=language, graph=graph,
            )
        except IntegrityError:
            raise ProjectExistsError(project_name)

        try:
            # A named collection that already exists is shared: it must belong
            # to the configured embedding model.
            self.vectordb_controller._ensure_collection(project.collection_name)
        except Exception:
            self.project_model.delete_project(project.project_id)
            raise
        return project

    def _update_project(self, project_id: int, values: dict) -> Project:
        values = {k: v for k, v in values.items() if v is not None}
        if "chunking" in values:
            # An empty dict resets the project to the configured defaults.
            values["chunking"] = chunking_overrides(values["chunking"])
        if "text_search_language" in values:
            values["text_search_language"] = self._text_search_language(
                values["text_search_language"])
        if "graph" in values:
            # The settings given change; the others stay.
            current = self._get_project(project_id).graph or {}
            values["graph"] = GraphSettings.from_dict({**current, **values["graph"]}).to_dict()
        try:
            project = self.project_model.update_project(project_id, **values)
        except IntegrityError:
            raise ProjectExistsError(values.get("project_name", ""))
        if project is None:
            raise ProjectNotFoundError(project_id)
        return project

    def _delete_project(self, project_id: int) -> None:
        project = self._get_project(project_id)
        collection_name = project.collection_name

        # Vectors first: if this fails, the project (and the way to retry) remains.
        if collection_name:
            shared = self.project_model.count_projects_using_collection(
                collection_name, exclude_project_id=project_id)
            if shared:
                self.vectordb_controller.vectordb_client.delete_by_filter(
                    collection_name=collection_name, filters={"project_id": project_id})
            else:
                self.vectordb_controller._delete_collection(collection_name)

        # Documents and chunks go with it (ON DELETE CASCADE).
        self.project_model.delete_project(project_id)
        shutil.rmtree(self.get_project_files_dir(project_id), ignore_errors=True)
        self.logger.info(f"Deleted project {project_id} ('{project.project_name}')")
