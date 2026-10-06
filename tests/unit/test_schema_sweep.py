"""The sweep drops schemas by name, so its one safety property is which names.

It must reach every schema the fixtures generate, and none of the persistent ones
that share the test database (the performance certification's ``ghsci_cert_*``).
"""

from __future__ import annotations

import pytest

from tests._support.schema_sweep import is_test_schema

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "name",
    [
        "ghsci_test_0123456789abcdef",
        "ghsci_test_0123456789abcdef_catalog",
        "ghsci_test_0123456789abcdef_curated",
        "ghsci_test_0123456789abcdef_serving",
        "ghsci_be_gw13_55732331",
        "ghsci_appdsn_main_28959858_serving",
        "ghsci_rls_gw3_14647314_catalog",
        "ghsci_plan_gw10_1",
    ],
)
def test_the_names_the_fixtures_generate_are_swept(name: str) -> None:
    assert is_test_schema(name)


@pytest.mark.parametrize(
    "name",
    [
        "public",
        "ghsci_local",
        "ghsci_cert_medium",
        "ghsci_cert_medium_curated",
        "ghsci_cert_apply_small_1_4242",
        "ghsci_test_0123456789abcde",
        "ghsci_test_0123456789abcdefg",
        "ghsci_test_0123456789ABCDEF",
        "ghsci_test_0123456789abcdef_other",
        "ghsci_test_0123456789abcdef_catalog_x",
        "ghsci_be_gw13_555327310",
        "ghsci_be_main",
        "xghsci_test_0123456789abcdef",
        "myapp_gw1_123",
        "ghsci_test_0123456789abcdef\n",
    ],
)
def test_every_other_schema_is_left_alone(name: str) -> None:
    assert not is_test_schema(name)
