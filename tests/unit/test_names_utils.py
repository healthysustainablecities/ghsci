from pathlib import Path

from ghsci.api.utils.names import is_safe_child, safe_path_component


def test_safe_path_component_basic():
    assert safe_path_component("a b/c..d-_") == "abcd-_"
    assert safe_path_component("") == "default"


def test_is_safe_child(tmp_path: Path):
    base = tmp_path / "base"
    base.mkdir()
    child = base / "file.txt"
    assert is_safe_child(base, child)

    outside = tmp_path / "outside.txt"
    assert not is_safe_child(base, outside)
