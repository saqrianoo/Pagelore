from sqlalchemy import MetaData
from sqlalchemy.orm import declarative_base

# Deterministic constraint names, so migrations can refer to (and later drop
# or alter) them by name.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

SQLAlchemyBase = declarative_base(metadata=MetaData(naming_convention=NAMING_CONVENTION))
