"""Migration guard tests for the execution binding stage (PR #862).

Migration 0053 adds the nullable ``execution_bindings.stage`` column — the
canonical lifecycle stage supplied by the trusted AWX playbook at execution
start and read back as authoritative routing metadata.  These tests guard
the two invariants the ORM metadata must uphold:

* the migration revision chain (0053 follows 0052), and
* the ``ExecutionBinding`` ORM model mirrors the column exactly
  (``String``, nullable) so Alembic autogenerate (``alembic/env.py``
  ``target_metadata``) never emits a spurious ``DROP COLUMN`` against the
  migrated shape.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import sqlalchemy as sa

_ROOT = Path(__file__).resolve().parent.parent
_MIGRATION_PATH = _ROOT / "alembic" / "versions" / "0053_execution_binding_stage.py"


def _load_migration():
    spec = importlib.util.spec_from_file_location("migration_0053", _MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_revision_follows_current_head() -> None:
    migration = _load_migration()
    assert migration.revision == "0053"
    assert migration.down_revision == "0052"
    assert callable(migration.upgrade)
    assert callable(migration.downgrade)


def test_orm_model_mirrors_stage() -> None:
    """The ORM mirrors the column so autogenerate never drops it."""
    from app.db.models.afk import ExecutionBinding

    column = ExecutionBinding.__table__.columns["stage"]
    assert isinstance(column.type, sa.String)
    assert column.nullable is True
