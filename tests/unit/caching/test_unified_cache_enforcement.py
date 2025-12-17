from pathlib import Path


def test_no_direct_cache_primitives_outside_cache_module():
    """Prevent regressions: spatial modules should not bypass unified caching.

    We allow cache primitives only inside src/ghsci/cache/**.
    """

    repo_root = Path(__file__).resolve().parents[3]
    src_root = repo_root / "src" / "ghsci"

    forbidden = [
        "get_disk_cache(",
        "get_memory_cache(",
        "diskcache.Cache(",
        "diskcache.Lock(",
        "diskcache.RLock(",
    ]

    allow_prefix = str(src_root / "cache")

    violations: list[str] = []

    for path in src_root.rglob("*.py"):
        # Skip cache module itself
        if str(path).startswith(allow_prefix):
            continue

        text = path.read_text(encoding="utf-8")
        for token in forbidden:
            if token in text:
                violations.append(f"{path}: contains {token!r}")

    assert not violations, "\n".join(violations)
