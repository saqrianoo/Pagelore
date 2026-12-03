from .pagelore_base import SQLAlchemyBase
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import relationship


class AccessGroup(SQLAlchemyBase):
    """A named set of users that document access lists can name
    (``group:<name>``). Groups are global, not per project. Requests can
    also name groups Pagelore does not store (from the caller's identity
    provider); stored groups add membership Pagelore resolves itself."""

    __tablename__ = "access_groups"

    id = Column(Integer, primary_key=True, autoincrement=True, nullable=False)
    # What access lists and requests refer to; never renamed.
    name = Column(String(128), nullable=False, unique=True)
    description = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
                        nullable=False)

    members = relationship("AccessGroupMember", back_populates="group",
                           cascade="all, delete-orphan", passive_deletes=True)

    def to_dict(self, member_count: int = 0, members=None) -> dict:
        data = {
            "name": self.name,
            "description": self.description,
            "member_count": member_count,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if members is not None:
            data["members"] = members
        return data


class AccessGroupMember(SQLAlchemyBase):
    """A user in a group. Users are the caller's ids (an email, a subject
    claim, ...): Pagelore has no user table."""

    __tablename__ = "access_group_members"

    group_id = Column(Integer, ForeignKey("access_groups.id", ondelete="CASCADE"),
                      primary_key=True, nullable=False)
    user_id = Column(String(256), primary_key=True, nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    group = relationship("AccessGroup", back_populates="members")
