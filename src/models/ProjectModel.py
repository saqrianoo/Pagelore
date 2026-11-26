from typing import List, Optional, Tuple

from sqlalchemy import func, select

from .BaseDataModel import BaseDataModel
from .db_schemes import Project

# Fields ``update_project`` may change.
UPDATABLE_FIELDS = ("project_name", "description", "chunking")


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
                             chunking: Optional[dict] = None) -> Project:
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

    def get_project_by_name(self, project_name: str) -> Optional[Project]:
        with self.db_client() as session:
            return session.execute(
                select(Project).where(Project.project_name == project_name)
            ).scalar_one_or_none()

    def list_projects(self, page: int = 1, page_size: int = 50) -> Tuple[List[Project], int]:
        """One page of projects, newest first, and the total count."""
        with self.db_client() as session:
            total = session.execute(select(func.count()).select_from(Project)).scalar_one()
            projects = session.execute(
                select(Project)
                .order_by(Project.project_id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            ).scalars().all()
        return list(projects), total

    def update_project(self, project_id: int, **values) -> Optional[Project]:
        """Change ``project_name``, ``description`` or ``chunking``; returns
        None if the project does not exist."""
        unknown = set(values) - set(UPDATABLE_FIELDS)
        if unknown:
            raise ValueError(f"Can not update {sorted(unknown)}.")
        with self.db_client() as session:
            with session.begin():
                project = session.get(Project, project_id, with_for_update=True)
                if project is None:
                    return None
                for name, value in values.items():
                    setattr(project, name, self.strip_nul(value))
            session.refresh(project)
        return project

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
