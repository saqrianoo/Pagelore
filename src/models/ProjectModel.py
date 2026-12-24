from typing import List, Optional, Tuple

from sqlalchemy import cast, func, select, text, update
from sqlalchemy.dialects.postgresql import REGCONFIG

from .BaseDataModel import BaseDataModel
from .ChunkModel import search_text
from .KeywordIndexModel import KeywordIndexModel
from .db_schemes import DataChunk, Project
from .text_search import normalized

# Fields ``update_project`` may change.
UPDATABLE_FIELDS = ("project_name", "description", "chunking", "text_search_language", "graph")


class ProjectModel(BaseDataModel):
    """Projects: a set of documents searched together in one vector DB
    collection. Synchronous; controllers call it from the threadpool."""

    COLLECTION_PREFIX = "pagelore_project_"

    def __init__(self, db_client: object):
        super().__init__(db_client=db_client)
        self.db_client = db_client

    @classmethod
    def create_instance(cls, db_client: object):
        instance = cls(db_client)
        return instance

    @classmethod
    def default_collection_name(cls, project_id: int) -> str:
        return f"{cls.COLLECTION_PREFIX}{project_id}"

    def create_project(self, project_name: str, description: Optional[str] = None,
                             collection_name: Optional[str] = None,
                             chunking: Optional[dict] = None,
                             text_search_language: Optional[str] = None,
                             graph: Optional[dict] = None) -> Project:
        """Insert a project. Its collection is ``pagelore_project_<id>``
        unless ``collection_name`` is given. Raises ``IntegrityError`` if the
        name is taken."""
        with self.db_client() as session:
            with session.begin():
                project = Project(
                    project_name=project_name,
                    description=self.strip_nul(description),
                    collection_name=collection_name,
                    chunking=chunking,
                    text_search_language=text_search_language,
                    graph=graph,
                )
                session.add(project)
                session.flush()  # assigns project_id
                if not project.collection_name:
                    project.collection_name = self.default_collection_name(project.project_id)
            session.refresh(project)
        return project

    def get_project(self, project_id: int) -> Optional[Project]:
        with self.db_client() as session:
            return session.get(Project, project_id)

    def missing_project_ids(self, project_ids: List[int]) -> List[int]:
        """The ids in ``project_ids`` that have no project."""
        if not project_ids:
            return []
        with self.db_client() as session:
            found = set(session.execute(
                select(Project.project_id).where(Project.project_id.in_(project_ids))
            ).scalars())
        return sorted(set(project_ids) - found)

    def get_project_by_name(self, project_name: str) -> Optional[Project]:
        with self.db_client() as session:
            return session.execute(
                select(Project).where(Project.project_name == project_name)
            ).scalar_one_or_none()

    def list_projects(self, page: int = 1, page_size: int = 50,
                      project_ids: Optional[List[int]] = None) -> Tuple[List[Project], int]:
        """One page of projects, newest first, and the total count.
        ``project_ids`` limits them to those projects."""
        where = (Project.project_id.in_(project_ids),) if project_ids is not None else ()
        with self.db_client() as session:
            total = session.execute(
                select(func.count()).select_from(Project).where(*where)).scalar_one()
            projects = session.execute(
                select(Project)
                .where(*where)
                .order_by(Project.project_id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            ).scalars().all()
        return list(projects), total

    def update_project(self, project_id: int, **values) -> Optional[Project]:
        """Change ``project_name``, ``description``, ``chunking`` or
        ``text_search_language`` (which rebuilds the chunks' full-text index
        in the same transaction); returns None if the project does not
        exist."""
        unknown = set(values) - set(UPDATABLE_FIELDS)
        if unknown:
            raise ValueError(f"Can not update {sorted(unknown)}.")
        with self.db_client() as session:
            with session.begin():
                project = session.get(Project, project_id, with_for_update=True)
                if project is None:
                    return None
                language = values.get("text_search_language")
                if language is not None and language != project.text_search_language:
                    self._rebuild_search_vectors(session, project_id, language)
                for name, value in values.items():
                    setattr(project, name, self.strip_nul(value))
            session.refresh(project)
        return project

    @staticmethod
    def _rebuild_search_vectors(session, project_id: int, language: str) -> None:
        KeywordIndexModel.drop(session, project_id)
        session.execute(
            update(DataChunk).where(DataChunk.project_id == project_id).values(
                search_vector=func.to_tsvector(
                    cast(language, REGCONFIG),
                    normalized(search_text(DataChunk.chunk_context, DataChunk.chunk_text),
                               language))))

    def text_search_languages(self) -> List[str]:
        """The Postgres text search configurations (english, arabic, simple, ...)."""
        with self.db_client() as session:
            return list(session.execute(
                text("SELECT cfgname FROM pg_ts_config ORDER BY cfgname")).scalars().all())

    def delete_project(self, project_id: int) -> bool:
        """Delete a project; its documents and chunks go with it (ON DELETE CASCADE)."""
        with self.db_client() as session:
            with session.begin():
                project = session.get(Project, project_id)
                if project is None:
                    return False
                session.delete(project)
        return True

    def count_projects_using_collection(self, collection_name: str,
                                              exclude_project_id: Optional[int] = None) -> int:
        """How many projects store their vectors in ``collection_name``."""
        query = select(func.count()).select_from(Project).where(
            Project.collection_name == collection_name
        )
        if exclude_project_id is not None:
            query = query.where(Project.project_id != exclude_project_id)
        with self.db_client() as session:
            return session.execute(query).scalar_one()
