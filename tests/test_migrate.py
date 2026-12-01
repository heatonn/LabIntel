from alembic import command
from sqlalchemy import create_engine, inspect, text

from jft.db.migrate import alembic_config, current_revision, head_revision, upgrade
from jft.db.schema import Base
from jft.db.store import Store


def test_fresh_database_is_upgraded_to_head(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    applied = upgrade(engine)
    assert applied and applied[0] == "0001"
    assert current_revision(engine) == head_revision()
    assert "movies" in inspect(engine).get_table_names()


def test_pre_migration_database_is_stamped_then_upgraded(tmp_path):
    """A jft.db made by create_all (before migrations existed) must keep working."""
    path = tmp_path / "legacy.db"
    engine = create_engine(f"sqlite:///{path}")
    # Build exactly the 0001 schema (what create_all produced back then), then remove the
    # version marker to look like a file from before migrations existed.
    cfg = alembic_config(str(engine.url))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0001")
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE alembic_version"))
    assert current_revision(engine) is None
    assert "tags" not in {c["name"] for c in inspect(engine).get_columns("radarr_movies")}

    applied = upgrade(engine)

    assert applied == [
        "0002",
        "0003",
        "0004",
        "0005",
        "0006",
        "0007",
        "0008",
    ]  # stamped as 0001, then only the newer revisions
    assert current_revision(engine) == head_revision()
    assert "tags" in {c["name"] for c in inspect(engine).get_columns("radarr_movies")}


def test_upgrade_is_idempotent(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'twice.db'}")
    upgrade(engine)
    assert upgrade(engine) == []


def test_migrations_match_the_models(tmp_path):
    """The schema the migrations build must equal the one the ORM describes."""
    migrated = create_engine(f"sqlite:///{tmp_path / 'migrated.db'}")
    upgrade(migrated)
    modelled = create_engine(f"sqlite:///{tmp_path / 'modelled.db'}")
    Base.metadata.create_all(modelled)

    def shape(engine):
        insp = inspect(engine)
        return {
            t: sorted((c["name"], str(c["type"]), c["nullable"]) for c in insp.get_columns(t))
            for t in insp.get_table_names()
            if t != "alembic_version"
        }

    assert shape(migrated) == shape(modelled)


def test_store_opens_and_reports_applied_migrations(tmp_path):
    store = Store(tmp_path / "test.db")
    assert store.applied_migrations == [
        "0001",
        "0002",
        "0003",
        "0004",
        "0005",
        "0006",
        "0007",
        "0008",
    ]
    assert Store(tmp_path / "test.db").applied_migrations == []
