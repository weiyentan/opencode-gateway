"""Schema tests for the optional provisioned AFK runner binding (issue #865).

The runner is the run-scoped execution-runner name resolved by the EDA
Gateway from its closed registry.  Optional for backward compatibility
(runner-less payloads keep the exact legacy contract), bounded, and
validated at the API boundary before the repository sees the value.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.schemas.afk_lifecycle import AFKRunProvisionRequest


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


def test_runner_is_optional_and_defaults_to_none() -> None:
    """Old clients omit the field; the run carries no runner binding."""
    request = AFKRunProvisionRequest(**_payload())
    assert request.runner is None


@pytest.mark.parametrize(
    "runner",
    [
        "raf",
        "shared",
        "weiyentan",
        "a",
        "r" * 100,  # 100 characters — the inclusive maximum
    ],
)
def test_runner_accepts_registry_style_names(runner: str) -> None:
    request = AFKRunProvisionRequest(**_payload(runner=runner))
    assert request.runner == runner


@pytest.mark.parametrize(
    "runner",
    [
        "",  # empty is not a name — omit the field instead
        "-raf",  # must start with an alphanumeric
        "bad runner",  # whitespace is not a name character
        "r" * 101,  # 101 characters — over the maximum
    ],
)
def test_runner_rejects_invalid_values(runner: str) -> None:
    with pytest.raises(ValidationError):
        AFKRunProvisionRequest(**_payload(runner=runner))


def test_runner_omitted_keeps_legacy_contract() -> None:
    """A payload without runner still validates (no extra-forbid rejection)."""
    request = AFKRunProvisionRequest(**_payload(logical_target="rafa"))
    assert request.runner is None
    assert request.logical_target == "rafa"
