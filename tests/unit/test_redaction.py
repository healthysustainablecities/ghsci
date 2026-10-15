"""Tier 2 — redaction is key-aware and type-preserving.

Redaction happens at PERSISTENCE time, not just on export, because the run,
task and incident endpoints are unauthenticated: by the time a support bundle is
built, the raw text has already been served over the API.

The key-aware requirement is the subtle one. A value-only scrubber cannot
redact ``{"api_key": "hunter2"}`` — "hunter2" carries no marker identifying it
as a credential — so a pass that only inspects values sails straight past it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.redaction import Redactor


@pytest.mark.unit
def test_inline_secret_in_free_text_is_redacted(tmp_path: Path) -> None:
    out = Redactor(tmp_path).text(
        "connecting with api_key=SEKRIT and token: ALSOSEKRIT"
    )
    assert "SEKRIT" not in out
    assert "ALSOSEKRIT" not in out


@pytest.mark.unit
def test_url_query_string_is_stripped(tmp_path: Path) -> None:
    """The Transitland API key travels in a query string, so any URL that
    reaches a log or an exception message leaks it verbatim."""
    out = Redactor(tmp_path).text(
        "GET https://transit.land/api/v2/rest/feeds?api_key=SEKRIT&limit=10 failed"
    )
    assert "SEKRIT" not in out
    assert "https://transit.land/api/v2/rest/feeds" in out


@pytest.mark.unit
def test_absolute_paths_below_data_dir_become_relative(tmp_path: Path) -> None:
    """Keeps the message useful without disclosing the deployment's layout."""
    out = Redactor(tmp_path).text(f"cannot open {tmp_path}/projects/abc/project.duckdb")
    assert str(tmp_path) not in out
    assert "projects/abc/project.duckdb" in out


@pytest.mark.unit
def test_json_value_is_key_aware(tmp_path: Path) -> None:
    """THE case a value-only scrubber cannot handle."""
    out = Redactor(tmp_path).json_value({"api_key": "hunter2", "note": "fine"})
    assert out["api_key"] == "[redacted]"
    assert out["note"] == "fine"


@pytest.mark.unit
def test_json_value_handles_mixed_case_keys(tmp_path: Path) -> None:
    out = Redactor(tmp_path).json_value(
        {"API_Key": "a", "Authorization": "b", "Set-Cookie": "c"}
    )
    assert set(out.values()) == {"[redacted]"}


@pytest.mark.unit
def test_json_value_recurses_nested_dicts_and_lists_of_objects(tmp_path: Path) -> None:
    out = Redactor(tmp_path).json_value(
        {
            "outer": {"inner": {"password": "p"}},
            "items": [{"token": "t"}, {"safe": "keep"}],
        }
    )
    assert out["outer"]["inner"]["password"] == "[redacted]"
    assert out["items"][0]["token"] == "[redacted]"
    assert out["items"][1]["safe"] == "keep"


@pytest.mark.unit
def test_json_value_preserves_native_types(tmp_path: Path) -> None:
    """Numeric diagnostic context (counts, durations) must survive redaction AS
    numbers — flattening them into strings would make the incident record
    unusable for anything quantitative."""
    out = Redactor(tmp_path).json_value(
        {
            "feature_count": 33598,
            "duration_ms": 1234.5,
            "database_invalidated": True,
            "retryable": False,
            "missing": None,
        }
    )
    assert out["feature_count"] == 33598
    assert isinstance(out["feature_count"], int)
    assert out["duration_ms"] == 1234.5
    assert out["database_invalidated"] is True
    assert out["retryable"] is False
    assert out["missing"] is None


@pytest.mark.unit
def test_secret_key_value_is_replaced_whatever_its_type(tmp_path: Path) -> None:
    """The key decides, not the value — so a numeric or structured secret is
    redacted too."""
    out = Redactor(tmp_path).json_value({"token": 12345, "secret": {"nested": "x"}})
    assert out["token"] == "[redacted]"
    assert out["secret"] == "[redacted]"


@pytest.mark.unit
@pytest.mark.parametrize(
    "name",
    [
        "transitland_api_key",
        "GHSCI_GTFS__TRANSITLAND_API_KEY",
        "mobilitydatabase_refresh_token",
        "GHSCI_GTFS__MOBILITYDATABASE_REFRESH_TOKEN",
        "smtp_password",
        "client_secret",
    ],
)
def test_a_secret_named_with_a_prefix_is_redacted(tmp_path: Path, name: str) -> None:
    """Settings name secrets ``<service>_api_key`` / ``…_token`` and the
    environment ``GHSCI_<SECTION>__<NAME>``: matched by suffix, in JSON and in
    free text (OWASP Logging: no secrets in logs)."""
    redactor = Redactor(tmp_path)
    assert redactor.json_value({name: "SEKRIT"}) == {name: "[redacted]"}
    assert "SEKRIT" not in redactor.text(f"settings: {name}=SEKRIT")


@pytest.mark.unit
def test_keys_that_only_end_in_key_are_kept(tmp_path: Path) -> None:
    """A bare ``_key`` suffix is no secret: cache and artifact keys stay readable."""
    redactor = Redactor(tmp_path)
    assert redactor.json_value({"artifact_key": "abc"}) == {"artifact_key": "abc"}
    assert "abc" in redactor.text("cache_key=abc")
