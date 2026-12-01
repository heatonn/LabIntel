"""Bring a database file up to the current schema.

The migration scripts live inside the package (jft/db/migrations) so an installed toolkit
can upgrade any database it opens. Databases created before migrations existed (by
`create_all`) have the tables but no version marker; `upgrade` recognises that case and
stamps them as the initial revision before applying anything newer.
"""

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, inspect

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
INITIAL_REVISION = "0001"


def alembic_config(url: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    # configparser treats % as interpolation; Windows paths come percent-encoded in URLs.
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return cfg


def current_revision(engine: Engine) -> str | None:
    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def head_revision() -> str:
    cfg = alembic_config("sqlite://")
    return ScriptDirectory.from_config(cfg).get_current_head()


def upgrade(engine: Engine) -> list[str]:
    """Apply every migration not yet applied. Returns the revisions that were applied."""
    cfg = alembic_config(str(engine.url))
    before = current_revision(engine)
    if before is None and "movies" in inspect(engine).get_table_names():
        # A pre-migration database: its tables match the initial revision exactly.
        with engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.stamp(cfg, INITIAL_REVISION)
        before = INITIAL_REVISION
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
    after = current_revision(engine)
    script = ScriptDirectory.from_config(cfg)
    applied = [rev.revision for rev in script.iterate_revisions(after, before)] if after else []
    return list(reversed(applied))
