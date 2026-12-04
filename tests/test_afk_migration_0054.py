"""Migration guard tests for the run-scoped runner binding (issue #863).

Migration 0054 adds the nullable ``afk_runs.runner`` column — the
run-scoped runner label bound **once** to the canonical ``afk_run_id`` at
provisioning time and restored by EDA after a cold cache.  These tests
guard the invariants the migration/ORM pair must uphold:

* the migration revision chain (0054 follows 0053),
* the migration is additive: nullable, no server default, no data rewrite,
* the ``AFKRun`` ORM model mirrors the column exactly (``String(100)``,
  nullable) so Alembic autogenerate (``alembic/env.py`` ``target_metadata``)
  never emits a spurious ``DROP COLUMN`` against the migrated shape.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import sqlalchemy as sa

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


def test_runner_column_is_additive() -> None:
    """Nullable with no server default — historic rows are never rewritten."""
    from app.db.models.afk import AFKRun

    column = AFKRun.__table__.columns["runner"]
    assert column.server_default is None
    assert column.default is None
    assert not any(
        "runner" in str(constraint.sqltext)
        for constraint in AFKRun.__table__.constraints
        if isinstance(constraint, sa.CheckConstraint)
    )
