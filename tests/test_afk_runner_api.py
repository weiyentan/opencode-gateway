"""API tests for the run-scoped runner binding (issue #863).

Covers the provisioning write path and the durable lifecycle readback:

* ``POST /api/v1/afk/executions/runs`` accepts, persists, and echoes a
  well-formed ``runner`` (no 422 for the merged EDA payload).
* ``GET /api/v1/afk/executions/runs/{id}/lifecycle`` reads the same runner
  back; a run provisioned without one reads back ``None``.
* Write-once semantics: an identical replay preserves the runner, a
  different runner is ``409``, and omitting an already-bound runner is
  ``409`` (mirrors ``logical_target``/``actor``).
* Malformed labels are rejected with ``422`` at the API boundary before any
  provisioning write; well-formed unknown names are accepted (the Gateway
  does not validate runner membership).
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.conftest import mock_row

_CLIENT_ID = uuid.uuid4()
_CREDENTIAL_ID = uuid.uuid4()

_RUN_ID = "01JZABCDEFGHJKLMNPQRSTVWX"


# ── Mock helpers ─────────────────────────────────────────────────────────────


def _auth_row() -> MagicMock:
    """Return a mock row that passes require_collector_token (dedicated client)."""
    from app.api.afk_executions import AWX_EXECUTION_BINDING_CLIENT_NAME

    return mock_row(
        {
            "credential_id": _CREDENTIAL_ID,
            "revoked_at": None,
            "last_used_at": None,
            "client_id": _CLIENT_ID,
            "client_name": AWX_EXECUTION_BINDING_CLIENT_NAME,
            "client_is_active": True,
        }
    )


def _mk_conn() -> AsyncMock:
    """Build a mock asyncpg connection with transaction support."""
    conn = AsyncMock()
    mock_tx = AsyncMock()
    mock_tx.__aenter__ = AsyncMock(return_value=mock_tx)
    mock_tx.__aexit__ = AsyncMock(return_value=None)
    conn.transaction = MagicMock(return_value=mock_tx)
    return conn


def _mk_lifecycle_row(
    *,
    afk_run_id: str = _RUN_ID,
    provider: str = "github",
    host: str | None = "awx-01.internal",
    source_event_id: str | None = "eda-1234",
    repository: str | None = "github.com/acme/proj",
    trigger_type: str | None = "eda",
    title: str | None = "Implement auth",
    recovered_from_afk_run_id: str | None = None,
    logical_target: str | None = None,
    actor: str | None = None,
    runner: str | None = None,
) -> MagicMock:
    """Build a mock asyncpg Record for an afk_runs lifecycle row."""
    return mock_row(
        {
            "afk_run_id": afk_run_id,
            "provider": provider,
            "host": host,
            "source_event_id": source_event_id,
            "repository": repository,
            "trigger_type": trigger_type,
            "title": title,
            "change_request_provider": None,
            "change_request_repository": None,
            "change_request_external_id": None,
            "recovered_from_afk_run_id": recovered_from_afk_run_id,
            "logical_target": logical_target,
            "actor": actor,
            # Run-scoped runner binding (migration 0054, issue #863).
            "runner": runner,
            "first_seen_at": None,
            "last_seen_at": None,
        }
    )


def _existing_key_row(**overrides) -> MagicMock:
    """Build the row returned by the provisioning idempotency-key SELECT."""
    row = {
        "afk_run_id": _RUN_ID,
        "repository": "github.com/acme/proj",
        "trigger_type": "eda",
        "title": "Implement auth",
        "recovered_from_afk_run_id": None,
        "logical_target": None,
        "actor": None,
        "runner": None,
    }
    row.update(overrides)
    return mock_row(row)


def _provision_payload(**overrides) -> dict:
    payload = {
        "provider": "github",
        "host": "awx-01.internal",
        "source_event_id": "eda-1234",
        "repository": "https://github.com/acme/proj",
        "trigger_type": "eda",
        "title": "Implement auth",
    }
    payload.update(overrides)
    return payload


def _inserted_runner_args(conn: AsyncMock) -> list:
    """Return the parameter tuple of every ``INSERT INTO afk_runs`` call."""
    return [
        call.args
        for call in conn.fetch.call_args_list
        if call.args and "INSERT INTO afk_runs" in call.args[0]
    ]


# ── Provisioning ────────────────────────────────────────────────────────────


class TestProvisionRunner:
    """POST /runs — accept, persist, and echo the run-scoped runner."""

    @pytest.mark.asyncio
    async def test_provision_with_runner_echoes_and_persists(self) -> None:
        """A well-formed runner no longer 422s and is carried to storage."""
        from tests.conftest import create_client

        conn = _mk_conn()
        conn.fetchrow = AsyncMock(
            side_effect=[
                _auth_row(),
                None,
                _mk_lifecycle_row(runner="raf"),
            ]
        )
        conn.fetch = AsyncMock(
            return_value=[mock_row({"afk_run_id": _RUN_ID})]
        )
        conn.execute = AsyncMock()
        client = create_client(conn)

        resp = await client.post(
            "/api/v1/afk/executions/runs",
            json=_provision_payload(runner="raf"),
        )
        assert resp.status_code == 201, resp.text
        assert resp.json()["data"]["runner"] == "raf"
        # The accepted runner reaches the provisioning INSERT (write-once
        # authority); no stripping/tolerating-only behavior.
        insert_args = _inserted_runner_args(conn)
        assert insert_args, "expected an afk_runs INSERT"
        assert "raf" in insert_args[0]

    @pytest.mark.asyncio
    async def test_provision_with_unknown_runner_is_accepted(self) -> None:
        """Membership is opaque — an unknown well-formed label is accepted."""
        from tests.conftest import create_client

        conn = _mk_conn()
        conn.fetchrow = AsyncMock(
            side_effect=[
                _auth_row(),
                None,
                _mk_lifecycle_row(runner="future-runner"),
            ]
        )
        conn.fetch = AsyncMock(
            return_value=[mock_row({"afk_run_id": _RUN_ID})]
        )
        conn.execute = AsyncMock()
        client = create_client(conn)

        resp = await client.post(
            "/api/v1/afk/executions/runs",
            json=_provision_payload(runner="future-runner"),
        )
        assert resp.status_code == 201, resp.text
        assert resp.json()["data"]["runner"] == "future-runner"

    @pytest.mark.asyncio
    async def test_provision_without_runner_surfaces_null(self) -> None:
        """Legacy clients omit the field; the run carries no runner."""
        from tests.conftest import create_client

        conn = _mk_conn()
        conn.fetchrow = AsyncMock(
            side_effect=[_auth_row(), None, _mk_lifecycle_row(runner=None)]
        )
        conn.fetch = AsyncMock(
            return_value=[mock_row({"afk_run_id": _RUN_ID})]
        )
        conn.execute = AsyncMock()
        client = create_client(conn)

        resp = await client.post(
            "/api/v1/afk/executions/runs", json=_provision_payload()
        )
        assert resp.status_code == 201, resp.text
        assert resp.json()["data"]["runner"] is None

    @pytest.mark.asyncio
    async def test_identical_replay_preserves_runner(self) -> None:
        """An identical retry returns the same run and runner (200, no write)."""
        from tests.conftest import create_client

        conn = _mk_conn()
        conn.fetchrow = AsyncMock(
            side_effect=[
                _auth_row(),
                _existing_key_row(runner="raf"),
                _mk_lifecycle_row(runner="raf"),
            ]
        )
        conn.fetch = AsyncMock(return_value=[])
        conn.execute = AsyncMock()
        client = create_client(conn)

        resp = await client.post(
            "/api/v1/afk/executions/runs",
            json=_provision_payload(runner="raf"),
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["afk_run_id"] == _RUN_ID
        assert resp.json()["data"]["runner"] == "raf"
        assert _inserted_runner_args(conn) == []

    @pytest.mark.asyncio
    async def test_changed_runner_on_replay_is_conflict(self) -> None:
        """A replay carrying a different runner is 409 — no reassignment."""
        from tests.conftest import create_client

        conn = _mk_conn()
        conn.fetchrow = AsyncMock(
            side_effect=[
                _auth_row(),
                _existing_key_row(runner="raf"),
            ]
        )
        conn.fetch = AsyncMock(return_value=[])
        conn.execute = AsyncMock()
        client = create_client(conn)

        resp = await client.post(
            "/api/v1/afk/executions/runs",
            json=_provision_payload(runner="shared"),
        )
        assert resp.status_code == 409, resp.text

    @pytest.mark.asyncio
    async def test_omitting_bound_runner_on_replay_is_conflict(self) -> None:
        """Omitting a bound runner is 409, never an erasure (mirrors target)."""
        from tests.conftest import create_client

        conn = _mk_conn()
        conn.fetchrow = AsyncMock(
            side_effect=[
                _auth_row(),
                _existing_key_row(runner="raf"),
            ]
        )
        conn.fetch = AsyncMock(return_value=[])
        conn.execute = AsyncMock()
        client = create_client(conn)

        resp = await client.post(
            "/api/v1/afk/executions/runs", json=_provision_payload()
        )
        assert resp.status_code == 409, resp.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "runner",
        [
            "",
            "x" * 101,
            "-runner",
            ".runner",
            "_runner",
            ":runner",
            "runner vm",
            " runner",
        ],
    )
    async def test_malformed_runner_is_rejected_before_storage(
        self, runner: str
    ) -> None:
        """Malformed runners are rejected with 422 before any INSERT."""
        from tests.conftest import create_client

        conn = _mk_conn()
        conn.fetchrow = AsyncMock(return_value=_auth_row())
        conn.fetch = AsyncMock(return_value=[])
        conn.execute = AsyncMock()
        client = create_client(conn)

        resp = await client.post(
            "/api/v1/afk/executions/runs",
            json=_provision_payload(runner=runner),
        )
        assert resp.status_code == 422, resp.text
        assert _inserted_runner_args(conn) == []


# ── Durable lifecycle readback ──────────────────────────────────────────────


class TestLifecycleReadbackRunner:
    """GET /runs/{id}/lifecycle — read the stored runner back."""

    @pytest.mark.asyncio
    async def test_readback_returns_runner(self) -> None:
        """The durable lifecycle readback surfaces the stored runner."""
        from tests.conftest import create_client

        conn = _mk_conn()
        conn.fetchrow = AsyncMock(
            return_value=_mk_lifecycle_row(runner="raf")
        )
        conn.fetch = AsyncMock(return_value=[])
        client = create_client(conn)

        resp = await client.get(
            f"/api/v1/afk/executions/runs/{_RUN_ID}/lifecycle"
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["runner"] == "raf"

    @pytest.mark.asyncio
    async def test_readback_legacy_row_surfaces_null_runner(self) -> None:
        """A legacy row (no runner) reads back null — never fabricated."""
        from tests.conftest import create_client

        conn = _mk_conn()
        conn.fetchrow = AsyncMock(
            return_value=_mk_lifecycle_row(
                host=None,
                source_event_id=None,
                repository=None,
                trigger_type=None,
                runner=None,
            )
        )
        conn.fetch = AsyncMock(return_value=[])
        client = create_client(conn)

        resp = await client.get(
            f"/api/v1/afk/executions/runs/{_RUN_ID}/lifecycle"
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["runner"] is None

    @pytest.mark.asyncio
    async def test_readback_carries_runner_without_separate_round_trip(
        self,
    ) -> None:
        """The runner rides the lifecycle SELECT — no second afk_runs read."""
        from tests.conftest import create_client

        conn = _mk_conn()
        conn.fetchrow = AsyncMock(
            return_value=_mk_lifecycle_row(runner="shared")
        )
        conn.fetch = AsyncMock(return_value=[])
        client = create_client(conn)

        resp = await client.get(
            f"/api/v1/afk/executions/runs/{_RUN_ID}/lifecycle"
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["runner"] == "shared"
        assert conn.fetchval.await_count == 0
