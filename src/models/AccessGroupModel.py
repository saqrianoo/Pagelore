from typing import Dict, List, Optional, Sequence, Tuple

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from .BaseDataModel import BaseDataModel
from .db_schemes import AccessGroup, AccessGroupMember


class AccessGroupModel(BaseDataModel):
    """Stored access groups and their members. Synchronous; controllers
    call it from the threadpool."""

    def __init__(self, db_client: object):
        super().__init__(db_client=db_client)
        self.db_client = db_client

    @classmethod
    def create_instance(cls, db_client: object):
        instance = cls(db_client)
        return instance

    @staticmethod
    def _member_counts(session, group_ids: Sequence[int]) -> Dict[int, int]:
        if not group_ids:
            return {}
        rows = session.execute(
            select(AccessGroupMember.group_id, func.count())
            .where(AccessGroupMember.group_id.in_(list(group_ids)))
            .group_by(AccessGroupMember.group_id)
        ).all()
        return dict(rows)

    def put_group(self, name: str, members: Optional[Sequence[str]],
                  description: Optional[str] = None) -> Tuple[AccessGroup, bool]:
        """Create the group or update it; ``members`` (when not None)
        replaces its members, so a sync can send the full list each time.
        Returns the group and whether it was created."""
        with self.db_client() as session:
            with session.begin():
                # Two writers of the same group wait for each other (the row
                # lock below); a new name is inserted first.
                inserted = session.execute(
                    insert(AccessGroup)
                    .values(name=name, description=self.strip_nul(description))
                    .on_conflict_do_nothing(index_elements=["name"])
                    .returning(AccessGroup.id)
                ).scalar_one_or_none()
                group = session.execute(
                    select(AccessGroup).where(AccessGroup.name == name).with_for_update()
                ).scalar_one()
                created = inserted is not None
                if description is not None:
                    group.description = self.strip_nul(description)
                if members is not None:
                    session.execute(delete(AccessGroupMember)
                                    .where(AccessGroupMember.group_id == group.id))
                    self._insert_members(session, group.id, members)
                group.updated_at = func.now()
            session.refresh(group)
        return group, created

    @staticmethod
    def _insert_members(session, group_id: int, members: Sequence[str]) -> int:
        members = sorted(set(members))
        if not members:
            return 0
        inserted = session.execute(
            insert(AccessGroupMember)
            .values([{"group_id": group_id, "user_id": user_id} for user_id in members])
            .on_conflict_do_nothing()
            .returning(AccessGroupMember.user_id)).all()
        return len(inserted)

    def get_group(self, name: str) -> Optional[AccessGroup]:
        with self.db_client() as session:
            return session.execute(
                select(AccessGroup).where(AccessGroup.name == name)
            ).scalar_one_or_none()

    def group_dict(self, group: AccessGroup, with_members: bool = False) -> dict:
        with self.db_client() as session:
            count = self._member_counts(session, [group.id]).get(group.id, 0)
            members = None
            if with_members:
                members = list(session.execute(
                    select(AccessGroupMember.user_id)
                    .where(AccessGroupMember.group_id == group.id)
                    .order_by(AccessGroupMember.user_id)
                ).scalars().all())
        return group.to_dict(member_count=count, members=members)

    def list_groups(self, page: int = 1, page_size: int = 50) -> Tuple[List[dict], int]:
        """One page of groups by name (with member counts), and the total."""
        with self.db_client() as session:
            total = session.execute(select(func.count()).select_from(AccessGroup)).scalar_one()
            groups = list(session.execute(
                select(AccessGroup).order_by(AccessGroup.name)
                .offset((page - 1) * page_size).limit(page_size)
            ).scalars().all())
            counts = self._member_counts(session, [g.id for g in groups])
        return [g.to_dict(member_count=counts.get(g.id, 0)) for g in groups], total

    def delete_group(self, name: str) -> bool:
        """Delete a group and its members. Access lists naming it keep the
        entry, which then matches no one (fail closed)."""
        with self.db_client() as session:
            with session.begin():
                result = session.execute(delete(AccessGroup).where(AccessGroup.name == name))
        return result.rowcount > 0

    def add_members(self, name: str, members: Sequence[str]) -> Optional[int]:
        """Add users to a group; how many were new (None: no such group)."""
        with self.db_client() as session:
            with session.begin():
                group = session.execute(
                    select(AccessGroup).where(AccessGroup.name == name).with_for_update()
                ).scalar_one_or_none()
                if group is None:
                    return None
                added = self._insert_members(session, group.id, members)
                group.updated_at = func.now()
        return added

    def remove_members(self, name: str, members: Sequence[str]) -> Optional[int]:
        """Remove users from a group; how many were removed (None: no such
        group)."""
        with self.db_client() as session:
            with session.begin():
                group = session.execute(
                    select(AccessGroup).where(AccessGroup.name == name).with_for_update()
                ).scalar_one_or_none()
                if group is None:
                    return None
                result = session.execute(
                    delete(AccessGroupMember)
                    .where(AccessGroupMember.group_id == group.id,
                           AccessGroupMember.user_id.in_(sorted(set(members)))))
                group.updated_at = func.now()
        return result.rowcount or 0

    def groups_of(self, user_id: str) -> List[str]:
        """The names of the stored groups ``user_id`` is in."""
        with self.db_client() as session:
            return list(session.execute(
                select(AccessGroup.name)
                .join(AccessGroupMember, AccessGroupMember.group_id == AccessGroup.id)
                .where(AccessGroupMember.user_id == user_id)
                .order_by(AccessGroup.name)
            ).scalars().all())
