"""Add the run-scoped runner binding to ``afk_runs`` (issue #863).

The runner is the run-scoped worker label bound **once** to the canonical
``afk_run_id`` at provisioning time (the existing
``POST /api/v1/afk/executions/runs`` authority) so EDA can restore the
binding after a cold cache.  It is routing metadata, not an execution
result: subsequent lifecycle stages never change it, and a conflicting
provisioning replay is rejected by the repository conflict rules (no
reassignment, no second run ID).

This migration is strictly additive: ``runner`` is nullable with no server
default, so every historic ``afk_runs`` row (and every run provisioned by a
client that does not send a runner) reads back as ``NULL`` — no historic row
is rewritten and no runner is fabricated.

Downgrade drops the nullable column, restoring the migration 0053 shape;
historic rows are untouched.

Validation layering (mirrors migration 0051): the runner is deliberately NOT
guarded by a database CHECK constraint.  The column has exactly one writer —
the provisioning authority ``provision_afk_run`` — reachable only through
``POST /api/v1/afk/executions/runs``, whose Pydantic request model
(``AFKRunProvisionRequest.runner``) enforces the anchored shape
(``^[A-Za-z0-9][A-Za-z0-9._:-]*$``, 1-100 chars) before the repository layer
ever sees the value.  The Gateway does not validate runner membership; the
closed registry stays in EDA.

Revision ID: 0054
Revises:     0053
Create Date: 2026-12-05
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
    """Add the nullable runner column (additive-only)."""
    op.add_column(
        "afk_runs",
        sa.Column("runner", sa.String(length=100), nullable=True),
    )


def downgrade() -> None:
    """Drop the runner column (restores the 0053 shape)."""
    op.drop_column("afk_runs", "runner")
