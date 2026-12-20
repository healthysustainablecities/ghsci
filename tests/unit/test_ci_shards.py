"""GHSCI_TEST_SHARD splits the tests into even parts of whole files."""

from scripts.shard_weights import total_seconds
from tests.conftest import shard_files


def test_every_file_lands_in_one_part_and_the_parts_come_out_even() -> None:
    counts = {"a.py": 50, "b.py": 30, "c.py": 20, "d.py": 20, "e.py": 10, "f.py": 1}
    assigned = shard_files(counts, 3)
    assert set(assigned) == set(counts)
    loads = [sum(n for f, n in counts.items() if assigned[f] == p) for p in range(3)]
    assert sorted(loads) == [40, 41, 50]
    assert shard_files(counts, 3) == assigned  # the same split on every worker


def test_recorded_seconds_outweigh_test_counts() -> None:
    """A file of few slow tests no longer lands beside the files of many fast ones."""
    counts = {"slow.py": 2, "a.py": 40, "b.py": 40}
    seconds = {"slow.py": 300.0, "a.py": 20.0, "b.py": 20.0}
    assigned = shard_files(counts, 2, seconds)
    assert assigned["a.py"] == assigned["b.py"] != assigned["slow.py"]


def test_a_file_without_seconds_weighs_its_tests_at_the_known_rate() -> None:
    # 1 s per test among the known files: new.py's 30 tests weigh 30 s, not 30
    # "tests" against seconds. Weights of files not collected are ignored.
    counts = {"known.py": 10, "new.py": 30, "other.py": 25}
    seconds = {"known.py": 10.0, "other.py": 25.0, "gone.py": 999.0}
    assigned = shard_files(counts, 2, seconds)
    assert assigned["new.py"] != assigned["other.py"] == assigned["known.py"]


def test_a_ci_run_s_lines_sum_per_file() -> None:
    lines = ['{"a.py": 1.25, "b.py": 2.0}', '{"a.py": 0.5}']
    assert total_seconds(lines) == {"a.py": 1.8, "b.py": 2.0}
