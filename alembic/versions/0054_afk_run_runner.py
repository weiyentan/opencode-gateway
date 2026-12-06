"""Add the execution-runner binding to ``afk_runs`` (issue #867).

The runner is the run-scoped execution-runner name resolved by the EDA
Gateway from its closed registry (for example ``raf``).  It is captured by
the producing system (FastAPI EDA Gateway) and bound **once** to the
canonical ``afk_run_id`` at provisioning time (the existing
``POST /api/v1/afk/executions/runs`` authority).  Review and later
lifecycle stages read it back to resolve their AWX job template — without
it they fail closed with ``runner_binding_missing``.

Immutability and conflict/idempotency behavior mirror the logical execution
target (migration 0051, issue #856) and the original trigger actor
(migration 0052, issue #859), which this column sits beside:

* the provisioning authority is the only writer;
* an identical replay (same runner) returns the same run and runner;
* a replay carrying a different runner for the same provisioning key — or
  omitting a runner against a stored one — is a conflict (409) with no
  reassignment and no erasure;
* later lifecycle operations (change-request binding, execution bindings,
  recoveries, review/developer events) never update the column.

This migration is strictly additive: ``runner`` is nullable with no server
default, so every historic ``afk_runs`` row (and every run provisioned by a
client that does not send a runner) reads back as ``NULL`` — no historic row
is rewritten and no runner is fabricated.

Downgrade drops the nullable column, restoring the migration 0053 shape;
historic rows are untouched.

Validation layering mirrors migration 0051: the runner is deliberately NOT
guarded by a database CHECK constraint.  The column has exactly one writer —
the provisioning authority ``provision_afk_run`` — reachable only through
``POST /api/v1/afk/executions/runs``, whose Pydantic request model
(``AFKRunProvisionRequest.runner``) enforces the anchored registry-name shape
(``^[A-Za-z0-9][A-Za-z0-9._:-]*$``, max length 100) before the repository
layer ever sees the value.

Revision ID: 0054
Revises:     0053
Create Date: 2026-12-07
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0054"
down_revision: Union[str, None] = "0053"  # noqa: UP007
branch_labels: Union[str, Sequence[str], None] = None  # noqa: UP007
depends_on: Union[str, Sequence[str], None] = None  # noqa: UP007


def upgrade() -> None:
    """Add the nullable runner-binding column (additive-only)."""
    op.add_column(
        "afk_runs",
        sa.Column("runner", sa.String(length=100), nullable=True),
    )


def downgrade() -> None:
    """Drop the runner column (restores the 0053 shape)."""
    op.drop_column("afk_runs", "runner")
