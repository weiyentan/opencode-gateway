"""SQLAlchemy ORM models for the AFK outcome persistence tables (migration 0026).

These models are used by Alembic for autogenerate (metadata reflection)
and serve as canonical type documentation.  Runtime database access is
raw asyncpg — the ``afk_outcomes.repository`` package is the only writer.

Write semantics are documented on the migration (0026): engineering
events are immutable facts (conflict-ignore); state rows are enrich-only
(raise confidence, append evidence, update first/last_seen, correct
derived outcome, mark superseded links, never hard-delete).

Retention tiers (issue #483, ADR 0022 — configurable via ``GATEWAY_RETENTION_*``):

* **Aggregates (indefinite)** — ``afk_runs``, ``afk_run_sessions``: the
  reconstructed run read-model is never swept by default.
* **Metadata (12 months)** — ``engineering_events`` (the event rows),
  ``delivery_log``, ``afk_run_entities``, ``unresolved_correlations``.
* **Redacted payload (90 days)** — the ``engineering_events.payload``
  redacted projection (the event row itself is 12-month metadata).
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base


def _utcnow() -> datetime:
    """Return the current UTC time — usable as a Python-side column default."""
    return datetime.now(UTC)


class AFKRun(Base):
    """The aggregate root: one AFK run and its derived engineering outcome.

    ``afk_run_id`` is the ULID primary key carried by the domain
    ``afk_outcomes.models.AFKRun``.  ``outcome_status`` is the derived
    ``EngineeringOutcomeStatus``; ``outcome`` is the full JSONB projection
    of the ``EngineeringOutcome`` (change-request ids, resolved issue ids,
    merge event id, merged-at).  ``first_seen_at``/``last_seen_at`` are
    advanced by the enrich-only upsert.

    The provisional lifecycle columns (migration 0039) extend the aggregate
    root into a Gateway-owned anchor for an AFK run provisioned *before*
    its AWX launch: source provenance (``host``, ``source_event_id``), a
    provider-qualified ``repository`` identity, ``trigger_type`` metadata,
    a nullable change-request binding (the three ``change_request_*``
    columns), and a nullable ``recovered_from_afk_run_id`` recovery
    reference.  Two partial unique indexes enforce the lifecycle write
    semantics: idempotent provisioning keyed by
    ``(provider, host, source_event_id)`` and the 1:1
    lifecycle<->change-request invariant.  Legacy rows (NULL keys) are
    excluded from both.
    """

    __tablename__ = "afk_runs"

    __table_args__ = (
        # Idempotency key for provisional provisioning — partial, so legacy
        # rows (NULL host/source_event_id) never participate.
        Index(
            "uq_afk_runs_provisioning_key",
            "provider",
            "host",
            "source_event_id",
            unique=True,
            postgresql_where=text(
                "host IS NOT NULL AND source_event_id IS NOT NULL"
            ),
        ),
        # 1:1 lifecycle<->change_request — a change request belongs to at
        # most one lifecycle.  Partial — unbound rows (any NULL) excluded.
        Index(
            "uq_afk_runs_change_request_identity",
            "change_request_provider",
            "change_request_repository",
            "change_request_external_id",
            unique=True,
            postgresql_where=text(
                "change_request_provider IS NOT NULL AND "
                "change_request_repository IS NOT NULL AND "
                "change_request_external_id IS NOT NULL"
            ),
        ),
        # Provider-aware 1:1 identity: GitHub repository path casing is
        # insignificant, while GitLab casing remains significant. The exact
        # index above continues to enforce the existing cross-provider key;
        # this expression index closes the GitHub case-folding gap.
        Index(
            "uq_afk_runs_github_change_request_identity_casefold",
            text(
                r"lower(regexp_replace(regexp_replace("
                r"rtrim(change_request_repository, '/'), '(\.git)+$', '', 'i'), "
                r"'^([^/]+):(80|443)/', '\1/', 'i'))"
            ),
            "change_request_external_id",
            unique=True,
            postgresql_where=text(
                "change_request_provider = 'github' AND "
                "change_request_repository IS NOT NULL AND "
                "change_request_external_id IS NOT NULL"
            ),
        ),
        # Lookup index for recovery relationships.
        Index("ix_afk_runs_recovered_from", "recovered_from_afk_run_id"),
    )

    afk_run_id: Mapped[str] = mapped_column(String(26), primary_key=True)
    provider: Mapped[str] = mapped_column(String, nullable=False)
    title: Mapped[str | None] = mapped_column(String, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    outcome_status: Mapped[str | None] = mapped_column(String, nullable=True)
    outcome: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )

    # ── Provisional lifecycle columns (migration 0039) — all nullable ──
    host: Mapped[str | None] = mapped_column(String, nullable=True)
    source_event_id: Mapped[str | None] = mapped_column(String, nullable=True)
    repository: Mapped[str | None] = mapped_column(String, nullable=True)
    trigger_type: Mapped[str | None] = mapped_column(String, nullable=True)
    change_request_provider: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    change_request_repository: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    change_request_external_id: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    recovered_from_afk_run_id: Mapped[str | None] = mapped_column(
        String(26),
        ForeignKey("afk_runs.afk_run_id", ondelete="SET NULL"),
        nullable=True,
    )

    # ── Batch provenance (migration 0040, issue #595) — nullable ──
    first_delivery_id: Mapped[str | None] = mapped_column(
        String, nullable=True
    )

    # ── Immutable logical execution target (migration 0051, issue #856) ──
    logical_target: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # ── Original trigger actor (migration 0052, issue #859) ──
    # Provider-qualified username of the account that originally triggered
    # the run (``github:login`` / ``gitlab:username``).  Bound once at
    # provisioning and never replaced by later lifecycle identities.
    actor: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # ── Immutable execution-runner binding (migration 0054, issue #867) ──
    # Run-scoped execution-runner name resolved by the EDA Gateway from its
    # closed registry.  Bound once at provisioning; review and later
    # lifecycle stages read it back to resolve their AWX job template.
    runner: Mapped[str | None] = mapped_column(String(100), nullable=True)


class AFKRunSessionLink(Base):
    """An association between an AFK run and an OpenCode session.

    ``afk_run_id`` is ``NOT NULL``.  ``session_id`` (internal Gateway session
    UUID) and ``external_session_id`` (external OpenCode ``ses_*`` id) are
    both nullable and deliberately carry no foreign key toward ``sessions``
    so this schema does not couple to the exact session table shape.
    """

    __tablename__ = "afk_run_sessions"

    __table_args__ = (
        UniqueConstraint(
            "afk_run_id",
            "external_session_id",
            name="uq_afk_run_sessions_run_external_session",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    afk_run_id: Mapped[str] = mapped_column(
        String(26),
        ForeignKey("afk_runs.afk_run_id", ondelete="CASCADE"),
        nullable=False,
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    external_session_id: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class AFKRunDeliveryBatch(Base):
    """One contributing delivery identity of an accepted provisioning batch
    (migration 0040, issue #595).

    Batch provenance: one row per delivery identity of the webhook batch that
    provisioned an AFK run, in accepted-batch order (``position``).
    ``afk_run_id`` is NOT NULL (batch provenance has no meaning without its
    run); ``delivery_id`` is the provider delivery identity as an opaque
    string.  Keyed by ``UNIQUE (afk_run_id, delivery_id)`` so the same batch
    membership never duplicates a row — written with ``ON CONFLICT DO
    NOTHING`` by the repository, atomically with the run INSERT.

    Retention (issue #483, ADR 0022): metadata tier — 12 months
    (``GATEWAY_RETENTION_AFK_METADATA_DAYS``).
    """

    __tablename__ = "afk_run_delivery_batches"

    __table_args__ = (
        UniqueConstraint(
            "afk_run_id",
            "delivery_id",
            name="uq_afk_run_delivery_batches_run_delivery",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    afk_run_id: Mapped[str] = mapped_column(
        String(26),
        ForeignKey("afk_runs.afk_run_id", ondelete="CASCADE"),
        nullable=False,
    )
    delivery_id: Mapped[str] = mapped_column(String, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class AFKRunEntityLink(Base):
    """A derived association between an AFK run and one engineering entity.

    Keyed by ``UNIQUE (provider, repository, entity_type, external_id,
    afk_run_id)`` — one row per (entity, run).  ``afk_run_id`` is ``NOT
    NULL``.  Every derived link stores ``correlation_method``,
    ``correlation_confidence``, ``evidence`` (JSONB array of
    ``CorrelationEvidence``), and ``resolver_version``.  ``superseded_at``
    is set — never deleted — when a higher-confidence link supersedes this
    one.
    """

    __tablename__ = "afk_run_entities"

    __table_args__ = (
        UniqueConstraint(
            "provider",
            "repository",
            "entity_type",
            "external_id",
            "afk_run_id",
            name="uq_afk_run_entities_entity_run",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    afk_run_id: Mapped[str] = mapped_column(
        String(26),
        ForeignKey("afk_runs.afk_run_id", ondelete="CASCADE"),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(String, nullable=False)
    repository: Mapped[str] = mapped_column(String, nullable=False)
    entity_type: Mapped[str] = mapped_column(String, nullable=False)
    external_id: Mapped[str] = mapped_column(String, nullable=False)
    owning_change_request_id: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    role: Mapped[str] = mapped_column(String, nullable=False)
    correlation_method: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    correlation_source: Mapped[str] = mapped_column(
        String, nullable=False, server_default=text("'direct'")
    )
    correlation_confidence: Mapped[float] = mapped_column(
        Float, nullable=False
    )
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    resolver_version: Mapped[str | None] = mapped_column(String, nullable=True)
    superseded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class EngineeringEvent(Base):
    """An immutable, timestamped observation about an engineering entity.

    Identity is ``UNIQUE (provider, repository, entity_type, external_id,
    event_type, occurred_at)``.  Re-delivery no-ops via
    ``ON CONFLICT DO NOTHING``.  ``provider_event_id`` is stored when a
    provider emits one and is the authority for ``occurred_at`` in that case.

    ``observation_key`` (issue #523) is the fact's deterministic, NOT NULL,
    UNIQUE natural key derived from the six identity fields; ``observed_via``
    (``webhook``/``backfill``) and ``snapshot_at`` record observation
    provenance.  The 6-column identity UNIQUE is unchanged — the key is
    additive, never a replacement.

    Retention (issue #483, ADR 0022): the event row is metadata (12 months,
    ``GATEWAY_RETENTION_AFK_METADATA_DAYS``); the ``payload`` column is the
    redacted-payload tier (90 days, ``GATEWAY_RETENTION_AFK_PAYLOAD_DAYS``).
    """

    __tablename__ = "engineering_events"

    __table_args__ = (
        UniqueConstraint(
            "provider",
            "repository",
            "entity_type",
            "external_id",
            "event_type",
            "occurred_at",
            name="uq_engineering_events_identity",
        ),
        UniqueConstraint(
            "observation_key",
            name="uq_engineering_events_observation_key",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    provider: Mapped[str] = mapped_column(String, nullable=False)
    repository: Mapped[str] = mapped_column(String, nullable=False)
    entity_type: Mapped[str] = mapped_column(String, nullable=False)
    external_id: Mapped[str] = mapped_column(String, nullable=False)
    event_type: Mapped[str] = mapped_column(String, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    provider_event_id: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    actor: Mapped[str | None] = mapped_column(String, nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    observation_key: Mapped[str] = mapped_column(String, nullable=False)
    observed_via: Mapped[str] = mapped_column(
        String, nullable=False, server_default=text("'webhook'")
    )
    snapshot_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    first_ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class DeliveryLog(Base):
    """A replay-safe record of one AFK outcome delivery.

    Keyed by ``UNIQUE (provider, delivery_id)``; written with
    ``ON CONFLICT DO NOTHING`` so a delivery is processed at most once.

    Retention (issue #483, ADR 0022): metadata tier — 12 months
    (``GATEWAY_RETENTION_AFK_METADATA_DAYS``).
    """

    __tablename__ = "delivery_log"

    __table_args__ = (
        UniqueConstraint(
            "provider",
            "delivery_id",
            name="uq_delivery_log_provider_delivery",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    provider: Mapped[str] = mapped_column(String, nullable=False)
    delivery_id: Mapped[str] = mapped_column(String, nullable=False)
    afk_run_id: Mapped[str | None] = mapped_column(
        String(26),
        ForeignKey("afk_runs.afk_run_id"),
        nullable=True,
    )
    status: Mapped[str | None] = mapped_column(String, nullable=True)
    delivered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class UnresolvedCorrelation(Base):
    """A correlation that could not be confidently resolved to a run.

    Stored only here (never in ``afk_run_entities``) so unresolved
    correlations remain visible for later manual or algorithmic resolution.
    ``afk_run_id`` is NOT NULL — every unresolved correlation is attributed to
    the run that produced it.  Keyed by ``UNIQUE (provider, repository,
    entity_type, external_id, afk_run_id, method)`` so the run is part of the
    row identity (replay-safe across runs).

    Two kinds of row share this table under the enrich-only contract:

    * **Low-confidence links** — a ``Correlation`` below the resolved-role
      threshold (a ``referenced`` link).  ``entity_type``/``external_id``/
      ``method`` are the real entity identity + correlation method;
      ``reason`` is NULL and ``candidates`` is the empty array.
    * **Engine ambiguous/unmatched outcomes** — run-level results from the
      correlation engine with no single entity or method.  ``entity_type``
      is the ``afk_run`` sentinel, ``external_id`` is the run id, ``method``
      mirrors ``reason`` (``ambiguous``/``unmatched``), and ``candidates``
      holds the competing candidate entity ids (empty for ``unmatched``).
    """

    __tablename__ = "unresolved_correlations"

    __table_args__ = (
        UniqueConstraint(
            "provider",
            "repository",
            "entity_type",
            "external_id",
            "afk_run_id",
            "method",
            name="uq_unresolved_correlations_entity_run_method",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    provider: Mapped[str] = mapped_column(String, nullable=False)
    repository: Mapped[str] = mapped_column(String, nullable=False)
    entity_type: Mapped[str] = mapped_column(String, nullable=False)
    external_id: Mapped[str] = mapped_column(String, nullable=False)
    afk_run_id: Mapped[str] = mapped_column(String(26), nullable=False)
    method: Mapped[str] = mapped_column(String, nullable=False)
    reason: Mapped[str | None] = mapped_column(String, nullable=True)
    correlation_confidence: Mapped[float] = mapped_column(
        Float, nullable=False
    )
    candidates: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    resolver_version: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class ResourceSessionAssociation(Base):
    """A deterministic many-to-many association between a resource and a session.

    One resource may link to many sessions and one session may link to many
    resources (migration 0034).  Each association derives only from an
    explicit stable resource reference carried in session metadata — never
    temporal/heuristic inference — and records ``source_reference`` (JSONB
    array of ``ReferenceSource``) so each link is provable and reproducible.

    Keyed by ``UNIQUE (provider, repository, resource_type, resource_number,
    external_session_id)`` — the stable resource identity plus the session's
    external identity — and written with
    ``ON CONFLICT (...) DO UPDATE SET last_seen_at = now()`` so the same
    explicit reference converging on the same association never duplicates a
    row, while re-observation advances ``last_seen_at`` (consistent with the
    AFK enrich-only upsert convention).  ``session_id`` (internal Gateway
    session UUID) is a
    nullable enrichment (no FK, mirroring ``afk_run_sessions``); the external
    session id is the deterministic anchor.  No completion/finished claim is
    carried (PRD Implementation Decision 13).
    """

    __tablename__ = "resource_session_associations"

    __table_args__ = (
        UniqueConstraint(
            "provider",
            "repository",
            "resource_type",
            "resource_number",
            "external_session_id",
            name="uq_resource_session_associations_resource_session",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    external_session_id: Mapped[str] = mapped_column(String, nullable=False)
    provider: Mapped[str] = mapped_column(String, nullable=False)
    repository: Mapped[str] = mapped_column(String, nullable=False)
    resource_type: Mapped[str] = mapped_column(String, nullable=False)
    resource_number: Mapped[str] = mapped_column(String, nullable=False)
    source_reference: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    resolver_version: Mapped[str | None] = mapped_column(String, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class ExecutionBinding(Base):
    """A durable Gateway record linking one AWX execution to one OpenCode
    external session and one provider resource identity (migration 0037).

    One row per AWX job.  ``awx_job_id`` carries a ``UNIQUE`` constraint
    so repeating the same binding is a no-op.  The provider resource
    identity (``provider``, ``repository_url``, ``entity_type``,
    ``entity_number``) is NOT unique — multiple failed and successful
    executions for the same change request are allowed.

    The two-phase lifecycle (issue #590, migration 0041) makes the
    change-request identity nullable: a failed or cancelled execution may
    persist without a change request, so the four resource-identity columns
    accept NULL (``external_session_id`` was already nullable).

    ``failure_reason`` and ``failure_summary`` carry bounded diagnostic
    information.  Raw ``extra_vars``, stdout, prompts, tokens, or
    arbitrary AWX payloads are never stored.
    """

    __tablename__ = "execution_bindings"

    __table_args__ = (
        UniqueConstraint(
            "awx_job_id",
            name="uq_execution_bindings_awx_job_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    awx_job_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    job_template_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    external_session_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # Normalized session attribution collection (issue #627, migration 0042):
    # every external OpenCode session id attributed to the execution,
    # deduplicated with the first entry as the primary session.  Nullable —
    # historical / run-level-only bindings carry no collection.
    external_session_ids: Mapped[list[str] | None] = mapped_column(
        JSONB, nullable=True
    )
    provider: Mapped[str | None] = mapped_column(String, nullable=True)
    repository_url: Mapped[str | None] = mapped_column(String, nullable=True)
    entity_type: Mapped[str | None] = mapped_column(String, nullable=True)
    entity_number: Mapped[str | None] = mapped_column(String, nullable=True)
    outcome: Mapped[str | None] = mapped_column(String, nullable=True)
    source_event_id: Mapped[str | None] = mapped_column(String, nullable=True)
    branch: Mapped[str | None] = mapped_column(String, nullable=True)
    title: Mapped[str | None] = mapped_column(String, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    failure_summary: Mapped[str | None] = mapped_column(String, nullable=True)
    # FK to the AFK run this binding produced (issue #582).
    afk_run_id: Mapped[str | None] = mapped_column(
        String(26),
        ForeignKey("afk_runs.afk_run_id", ondelete="SET NULL"),
        nullable=True,
    )
    # Trigger origin (issue #582) — nullable, populated by a later slice.
    trigger_type: Mapped[str | None] = mapped_column(String, nullable=True)
    # Canonical AFK stage used by the execution-recovery watcher.
    stage: Mapped[str | None] = mapped_column(String, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class RecoveryCheckpoint(Base):
    """Durable recovery metadata for one failed AFK execution (migration 0049).

    One row per ``(execution, ref, commit_sha)``: the emergency recovery
    branch/ref that survived a failed execution plus the commit SHA it
    points at.  A checkpoint is execution-scoped — it references an existing
    ``execution_bindings`` row by its natural ``awx_job_id`` and inherits
    that execution's ``afk_run_id``.  It is additive recovery metadata, not a
    new AFK Run and never a rewrite of the execution outcome.

    The ``UNIQUE (awx_job_id, ref, commit_sha)`` constraint makes a repeated
    write idempotent; distinct refs pointing at the same SHA are preserved
    because ``ref`` is part of the key.  Runtime access is raw asyncpg — the
    ``afk_outcomes.repository.AsyncpgOutcomeRepository`` is the only writer.
    """

    __tablename__ = "recovery_checkpoints"

    __table_args__ = (
        UniqueConstraint(
            "awx_job_id",
            "ref",
            "commit_sha",
            name="uq_recovery_checkpoints_execution_ref_sha",
        ),
        Index("ix_recovery_checkpoints_afk_run_id", "afk_run_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    awx_job_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("execution_bindings.awx_job_id", ondelete="CASCADE"),
        nullable=False,
    )
    afk_run_id: Mapped[str | None] = mapped_column(
        String(26),
        ForeignKey("afk_runs.afk_run_id", ondelete="SET NULL"),
        nullable=True,
    )
    ref: Mapped[str] = mapped_column(String(1024), nullable=False)
    commit_sha: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class ClosureLink(Base):
    """The derived current state of one change-request->issue link (migration 0036).

    Keyed by ``UNIQUE (change_request_provider, change_request_repository,
    change_request_external_id, issue_provider, issue_repository,
    issue_external_id, kind)`` — both endpoint identities (flattened stable
    resource identities, no ``engineering_resources`` registry) plus the
    relationship kind (``references`` vs ``declares_closure``, never
    conflated).  ``state`` is ``active`` / ``revoked`` (explicit
    snapshot-diff revocation) / ``parked`` (conflicting same-timestamp
    snapshots, never arbitrarily won); ``revoked_at`` stamps the revocation
    and is cleared on re-activation.  The projection is a recomputed view
    over the immutable ``engineering_events`` facts: state is corrected
    toward the latest derivation on every recompute (conflict-update),
    never a separate source of truth.  Revoked rows are retained so the
    declaring set of an issue stays complete for incremental recomputes.
    """

    __tablename__ = "closure_links"

    __table_args__ = (
        UniqueConstraint(
            "change_request_provider",
            "change_request_repository",
            "change_request_external_id",
            "issue_provider",
            "issue_repository",
            "issue_external_id",
            "kind",
            name="uq_closure_links_identity",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    change_request_provider: Mapped[str] = mapped_column(String, nullable=False)
    change_request_repository: Mapped[str] = mapped_column(String, nullable=False)
    change_request_external_id: Mapped[str] = mapped_column(String, nullable=False)
    issue_provider: Mapped[str] = mapped_column(String, nullable=False)
    issue_repository: Mapped[str] = mapped_column(String, nullable=False)
    issue_external_id: Mapped[str] = mapped_column(String, nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    state: Mapped[str] = mapped_column(String, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    resolver_version: Mapped[str | None] = mapped_column(String, nullable=True)
    derived_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class ClosureEpisode(Base):
    """One immutable closure episode: an open->close interval for one issue
    (migration 0036).

    Keyed by the issue endpoint identity (its flattened stable resource
    identity) plus the close observation time; ``closed_at IS NULL`` marks
    the currently-open interval.  ``status`` carries the fixed episode
    vocabulary (``pending``, ``awaiting_closure``, ``unmatched``,
    ``ambiguous``, ``inferred``, ``superseded``); the attributed
    change-request tuple is set only for ``inferred`` episodes.  The partial
    unique index ``uq_closure_episodes_current_issue`` (``superseded_at IS
    NULL``) guarantees at most one current episode per issue; a
    reopen/reclose cycle marks the earlier episode ``superseded`` — never
    deleted.  Episode identity and historical attribution are immutable; the
    outcome is recomputed toward the latest facts.
    """

    __tablename__ = "closure_episodes"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    issue_provider: Mapped[str] = mapped_column(String, nullable=False)
    issue_repository: Mapped[str] = mapped_column(String, nullable=False)
    issue_external_id: Mapped[str] = mapped_column(String, nullable=False)
    opened_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(String, nullable=False)
    change_request_provider: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    change_request_repository: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    change_request_external_id: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    resolver_version: Mapped[str | None] = mapped_column(String, nullable=True)
    derived_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    superseded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class ClosureUnresolved(Base):
    """A versioned unresolved record for one closed closure episode
    (migration 0036).

    Keyed by ``UNIQUE (issue_provider, issue_repository, issue_external_id,
    closed_at, reason)`` — one record per (episode, outcome), versioned via
    ``resolver_version`` / ``derived_at``.  ``reason`` is ``unmatched``
    (zero candidates) or ``ambiguous`` (multiple candidates, or an eligible
    parked declaration); ``candidates`` holds the competing change-request
    identities (empty for unmatched).  Never tie-broken, never scored;
    historical records of episodes that later resolved are retained (no
    hard delete anywhere in the projection).
    """

    __tablename__ = "closure_unresolved"

    __table_args__ = (
        UniqueConstraint(
            "issue_provider",
            "issue_repository",
            "issue_external_id",
            "closed_at",
            "reason",
            name="uq_closure_unresolved_episode_reason",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    issue_provider: Mapped[str] = mapped_column(String, nullable=False)
    issue_repository: Mapped[str] = mapped_column(String, nullable=False)
    issue_external_id: Mapped[str] = mapped_column(String, nullable=False)
    closed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    reason: Mapped[str] = mapped_column(String, nullable=False)
    candidates: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    resolver_version: Mapped[str | None] = mapped_column(String, nullable=True)
    derived_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class ExecutionOutcomeCorrection(Base):
    """An auditable correction of one execution binding outcome (migration 0043,
    issue #654).

    One append-only row per correction, written in the same transaction as
    the outcome flip by ``scripts/correct_execution_outcome.py``.  Records
    the full before/after story: the corrected binding, its AWX job id, the
    previous and new outcome, the previous bounded failure metadata (cleared
    on correction — a completed execution carries no Failure Summary), the
    operator reason, and the correction time.  Rows are never updated or
    deleted.

    The only correction class the script permits is ``cancelled`` →
    ``completed`` (the prose-substring false-cancellation root cause); the
    normal two-phase lifecycle owns every other transition.
    """

    __tablename__ = "execution_outcome_corrections"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    execution_binding_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("execution_bindings.id", ondelete="SET NULL"),
        nullable=True,
    )
    awx_job_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    previous_outcome: Mapped[str] = mapped_column(String, nullable=False)
    new_outcome: Mapped[str] = mapped_column(String, nullable=False)
    previous_failure_reason: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    previous_failure_summary: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    reason: Mapped[str] = mapped_column(String(1000), nullable=False)
    corrected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class AFKDashboardDaily(Base):
    """The AFK dashboard daily rollup — one row per UTC day / provider /
    repository bucket (migration 0046, issue #714).

    A pre-aggregated operational read-model following the
    ``client_project_rollup`` precedent (migration 0023): the composite
    primary key is the bucket identity ``(day, provider, repository)`` and
    every metric column is additive, ``NOT NULL DEFAULT 0``.  Non-additive
    values (distinct counts, ratios, percentiles) are deliberately absent —
    they cannot be summed across buckets.

    ``derived_at``/``updated_at`` are freshness markers and
    ``rollup_version`` records the recomputation rule version, so consumers
    can detect stale or version-skewed buckets.  Runtime access is raw
    asyncpg (the recomputation engine is the only writer); this model exists
    for Alembic autogenerate only.
    """

    __tablename__ = "afk_dashboard_daily"

    __table_args__ = (
        # Provider/repository-scoped day-range scans; the composite primary
        # key already covers unfiltered date-range scans.
        Index(
            "ix_afk_dashboard_daily_provider_repository_day",
            "provider",
            "repository",
            "day",
        ),
        # Date-range-only scans (migration 0047): the summary endpoint filters
        # on ``day`` with no provider/repository predicate.
        Index(
            "ix_afk_dashboard_daily_day",
            "day",
        ),
    )

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    provider: Mapped[str] = mapped_column(String, primary_key=True)
    repository: Mapped[str] = mapped_column(String, primary_key=True)

    # ── Additive AFK metrics ──
    runs_started: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    change_requests_opened: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    change_requests_merged: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    change_requests_closed: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    execution_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    successful_execution_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    failed_execution_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    cancelled_execution_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    session_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    input_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    output_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    cache_read_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    cache_write_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    estimated_cost_usd: Mapped[float] = mapped_column(
        Numeric, nullable=False, server_default=text("0")
    )

    # ── Freshness / versioning metadata ──
    derived_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=text("now()"),
        nullable=False,
    )
    rollup_version: Mapped[str] = mapped_column(String, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=text("now()"),
        nullable=False,
    )

