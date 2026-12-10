"""The optional USGS account that heat's open route reads Level-1 Landsat with."""

from __future__ import annotations

import pytest

from ghsci.settings.deployment import DeploymentConfig


def test_usgs_credentials_need_both(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GHSCI_USGS__USERNAME", "someone")
    monkeypatch.delenv("GHSCI_USGS__M2M_TOKEN", raising=False)
    assert DeploymentConfig().usgs.credentials() is None
    monkeypatch.setenv("GHSCI_USGS__M2M_TOKEN", "secret-value")
    assert DeploymentConfig().usgs.credentials() == ("someone", "secret-value")
    monkeypatch.delenv("GHSCI_USGS__USERNAME")
    assert DeploymentConfig().usgs.credentials() is None


def test_usgs_empty_env_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GHSCI_USGS__USERNAME", "")
    monkeypatch.setenv("GHSCI_USGS__M2M_TOKEN", "")
    assert DeploymentConfig().usgs.credentials() is None


def test_usgs_token_masked_in_dump(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GHSCI_USGS__USERNAME", "someone")
    monkeypatch.setenv("GHSCI_USGS__M2M_TOKEN", "secret-value")
    config = DeploymentConfig()
    assert "secret-value" not in config.model_dump_json()
    assert "secret-value" not in repr(config)
