"""Migration guard tests for the AFK run runner binding (issue #867).

Migration 0054 adds the nullable ``afk_runs.runner`` column — the
execution-runner binding resolved by the EDA Gateway from its closed
registry and bound **once** at provisioning time.  These tests guard the
two invariants the ORM metadata must uphold:

* the migration revision chain (0054 follows 0053), and
* the ``AFKRun`` ORM model mirrors the column exactly (``String(100)``,
  nullable) so Alembic autogenerate (``alembic/env.py`` ``target_metadata``)
  never emits a spurious ``DROP COLUMN`` against the migrated shape.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
from pathlib import Path

import sqlalchemy as sa
from alembic.config import Config

from alembic import command

_ROOT = Path(__file__).resolve().parent.parent
_MIGRATION_PATH = _ROOT / "alembic" / "versions" / "0054_afk_run_runner.py"


def _load_migration():
    spec = importlib.util.spec_from_file_location("migration_0054", _MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_revision_follows_current_head() -> None:
    migration = _load_migration()
    assert migration.revision == "0054"
    assert migration.down_revision == "0053"
    assert callable(migration.upgrade)
    assert callable(migration.downgrade)


def test_orm_model_mirrors_runner() -> None:
    """The ORM mirrors the column so autogenerate never drops it."""
    from app.db.models.afk import AFKRun

    column = AFKRun.__table__.columns["runner"]
    assert isinstance(column.type, sa.String)
    assert column.type.length == 100
    assert column.nullable is True


def _alembic_cfg() -> Config:
    """Build a minimal Alembic Config for offline SQL rendering."""
    cfg = Config()
    cfg.set_main_option("script_location", str(_ROOT / "alembic"))
    cfg.set_main_option(
        "sqlalchemy.url", "postgresql://none:none@localhost/none"
    )
    return cfg


def _upgrade_sql() -> str:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        command.upgrade(_alembic_cfg(), "0053:0054", sql=True)
    return buf.getvalue()


def _downgrade_sql() -> str:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        command.downgrade(_alembic_cfg(), "0054:0053", sql=True)
    return buf.getvalue()


def test_upgrade_adds_nullable_runner_column(monkeypatch) -> None:
    """Upgrade is additive: one nullable TEXT column, no destructive DDL."""
    monkeypatch.setenv("GATEWAY_ENV", "development")
    sql = _upgrade_sql()
    assert "ALTER TABLE afk_runs ADD COLUMN runner VARCHAR(100);" in sql
    assert "NOT NULL" not in sql
    assert "DROP" not in sql
    assert "UPDATE alembic_version SET version_num='0054'" in sql


def test_downgrade_drops_only_the_runner_column(monkeypatch) -> None:
    """Downgrade removes exactly this column and restores revision 0053."""
    monkeypatch.setenv("GATEWAY_ENV", "development")
    sql = _downgrade_sql()
    assert "ALTER TABLE afk_runs DROP COLUMN runner;" in sql
    assert sql.count("ALTER TABLE") == 1
    assert sql.count("DROP COLUMN") == 1
    assert "UPDATE alembic_version SET version_num='0053'" in sql
