"""Add canonical lifecycle stage to AFK execution bindings.

The stage is supplied by the trusted AWX playbook at execution start and
read back by the recovery gateway as authoritative routing metadata. The
nullable, additive column leaves all existing execution bindings unchanged;
legacy bindings remain readable and fail closed for stage-based recovery.

Revision ID: 0052
Revises:     0051
Create Date: 2026-12-01
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa

from alembic import op

revision: str = "0052"
down_revision: Union[str, None] = "0051"  # noqa: UP007
branch_labels: Union[str, Sequence[str], None] = None  # noqa: UP007
depends_on: Union[str, Sequence[str], None] = None  # noqa: UP007


def upgrade() -> None:
    """Add the nullable stage column without rewriting historical rows."""
    op.add_column(
        "execution_bindings",
        sa.Column("stage", sa.String(), nullable=True),
    )


def downgrade() -> None:
    """Drop the nullable stage column."""
    op.drop_column("execution_bindings", "stage")
