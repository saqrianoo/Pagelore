import os
from logging.config import fileConfig

from sqlalchemy import engine_from_config
from sqlalchemy import pool
from sqlalchemy import text
from sqlalchemy.engine import URL
from schemes import SQLAlchemyBase

from alembic import context

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# add your model's MetaData object here
# for 'autogenerate' support
# from myapp import mymodel
# target_metadata = mymodel.Base.metadata
target_metadata = SQLAlchemyBase.metadata

# sqlalchemy.url from alembic.ini, or (left empty, as in the Docker image)
# built from the app's POSTGRES_* environment variables.
if not config.get_main_option("sqlalchemy.url"):
    try:
        url = URL.create(
            "postgresql+psycopg",
            username=os.environ["POSTGRES_USERNAME"],
            password=os.environ["POSTGRES_PASSWORD"],
            host=os.environ.get("POSTGRES_HOST", "localhost"),
            port=int(os.environ.get("POSTGRES_PORT", 5432)),
            database=os.environ["POSTGRES_MAIN_DATABASE"],
        )
    except KeyError as missing:
        raise SystemExit(
            f"Set sqlalchemy.url in alembic.ini, or the {missing} environment variable."
        )
    # The .ini parser treats "%" as interpolation.
    config.set_main_option(
        "sqlalchemy.url", url.render_as_string(hide_password=False).replace("%", "%%")
    )

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


# Postgres advisory lock key that serializes migrations ("PAGE").
MIGRATION_LOCK_ID = 0x5041_4745


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    # One transaction for the lock and the migrations: commits on success,
    # rolls everything back on failure.
    with connectable.begin() as connection:
        # Several app replicas starting together (Kubernetes autoscaling,
        # docker compose --scale) all run `alembic upgrade head`. The first
        # takes this lock and migrates; the others wait for it, then find
        # the DB already at head and do nothing. Released when the
        # transaction ends.
        connection.execute(text("SELECT pg_advisory_xact_lock(:id)"),
                           {"id": MIGRATION_LOCK_ID})

        context.configure(
            connection=connection, target_metadata=target_metadata
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
