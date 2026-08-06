from __future__ import annotations

from pathlib import Path

from ghsci.cache.sources import SourceCatalog


def test_use_available_pins_source_without_resolving_again(tmp_path: Path) -> None:
    catalog = SourceCatalog(tmp_path / "global.sqlite")
    calls = 0

    def resolve() -> tuple[str, str, str]:
        nonlocal calls
        calls += 1
        return "region", "https://example.test/region.pbf", f"validator-{calls}"

    encode = lambda value: (  # noqa: E731 - concise test adapter
        value[1],
        value[2],
        {"extract_id": value[0], "upstream_validator": value[2]},
    )
    decode = lambda row: (  # noqa: E731 - concise test adapter
        row.metadata["extract_id"],
        row.source_uri,
        row.upstream_validator,
    )

    first = catalog.resolve(
        provider="osm_extract",
        source_key="selector",
        selector_fingerprint="selector",
        mode="use_available",
        resolver=resolve,
        encode=encode,
        decode=decode,
    )
    second = catalog.resolve(
        provider="osm_extract",
        source_key="selector",
        selector_fingerprint="selector",
        mode="use_available",
        resolver=resolve,
        encode=encode,
        decode=decode,
    )

    assert first == second
    assert calls == 1


def test_check_for_updates_revalidates_and_replaces_validator(tmp_path: Path) -> None:
    catalog = SourceCatalog(tmp_path / "global.sqlite")
    validators = iter(("old", "new"))

    def resolve() -> tuple[str, str, str]:
        return "region", "https://example.test/region.pbf", next(validators)

    def encode(value: tuple[str, str, str]):
        return value[1], value[2], {"extract_id": value[0]}

    def decode(row):
        return row.metadata["extract_id"], row.source_uri, row.upstream_validator

    catalog.resolve(
        provider="osm_extract",
        source_key="selector",
        selector_fingerprint="selector",
        mode="use_available",
        resolver=resolve,
        encode=encode,
        decode=decode,
    )
    updated = catalog.resolve(
        provider="osm_extract",
        source_key="selector",
        selector_fingerprint="selector",
        mode="check_for_updates",
        resolver=resolve,
        encode=encode,
        decode=decode,
    )

    assert updated[2] == "new"
