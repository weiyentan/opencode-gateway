"""Schema tests for the optional run-scoped runner binding (issue #863).

The runner is the run-scoped worker binding restored by EDA after a cold
cache.  It is optional for backward compatibility, bounded (1-100 chars),
anchored on an alphanumeric first character (``^[A-Za-z0-9][A-Za-z0-9._:-]*$``),
and deliberately opaque: the Gateway validates the shape only and never
checks membership against the EDA-owned runner registry.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from afk_outcomes.models import AFKRunLifecycle, Provider
from app.core.schemas.afk_lifecycle import (
    AFKRunLifecycleResponse,
    AFKRunProvisionRequest,
)


def _payload(**overrides) -> dict:
    payload = {
        "provider": "github",
        "host": "awx-01.internal",
        "source_event_id": "eda-1234",
        "repository": "https://github.com/acme/proj",
        "trigger_type": "eda",
    }
    payload.update(overrides)
    return payload


def _lifecycle(**overrides) -> AFKRunLifecycle:
    """Minimal fully-populated lifecycle kwargs."""
    kwargs = {
        "afk_run_id": "01JZABCDEFGHJKLMNPQRSTVWX",
        "provider": Provider.GITHUB,
        "host": "awx-01.internal",
        "source_event_id": "eda-1234",
        "repository": "github.com/acme/proj",
        "trigger_type": "eda",
    }
    kwargs.update(overrides)
    return AFKRunLifecycle(**kwargs)


# ── Provisioning request ────────────────────────────────────────────────────


def test_runner_is_optional_and_defaults_to_none() -> None:
    """Old clients omit the field; the run carries no runner."""
    request = AFKRunProvisionRequest(**_payload())
    assert request.runner is None


@pytest.mark.parametrize(
    "runner",
    [
        "raf",
        "shared",
        "unknown-runner",  # opaque — no membership validation
        "a",  # 1 character — the inclusive minimum
        "A0._:-z",  # every allowed continuation character
        "x" * 100,  # 100 characters — the inclusive maximum
    ],
)
def test_runner_accepts_well_formed_opaque_labels(runner: str) -> None:
    request = AFKRunProvisionRequest(**_payload(runner=runner))
    assert request.runner == runner


@pytest.mark.parametrize(
    "runner",
    [
        "",  # empty
        "x" * 101,  # 101 characters — over the maximum
        "-runner",  # leading punctuation
        ".runner",
        "_runner",
        ":runner",
        "runner vm",  # whitespace
        " runner",  # leading whitespace
        "runner ",  # trailing whitespace
        "runner/1",  # disallowed character
        "runner!",  # disallowed character
    ],
)
def test_runner_rejects_malformed_labels(runner: str) -> None:
    with pytest.raises(ValidationError):
        AFKRunProvisionRequest(**_payload(runner=runner))


# ── Lifecycle response ──────────────────────────────────────────────────────


def test_from_domain_surfaces_explicit_runner() -> None:
    """The provisioning path echoes the accepted runner."""
    response = AFKRunLifecycleResponse.from_domain(
        _lifecycle(),
        runner="raf",
    )
    assert response.runner == "raf"


def test_from_domain_falls_back_to_readback_runner() -> None:
    """A lifecycle readback carrying ``runner`` surfaces it without an argument."""
    from afk_outcomes.repository.lifecycle import AFKRunLifecycleReadback

    readback = AFKRunLifecycleReadback(
        **_lifecycle().model_dump(),
        runner="shared",
    )
    response = AFKRunLifecycleResponse.from_domain(readback)
    assert response.runner == "shared"


def test_from_domain_renders_none_for_runnerless_runs() -> None:
    """Runs provisioned without a runner (and legacy rows) render null."""
    response = AFKRunLifecycleResponse.from_domain(_lifecycle())
    assert response.runner is None
