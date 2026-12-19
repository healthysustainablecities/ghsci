"""GHSCI_TEST_SHARD splits the tests into even parts of whole files."""

from tests.conftest import shard_files


def test_every_file_lands_in_one_part_and_the_parts_come_out_even() -> None:
    counts = {"a.py": 50, "b.py": 30, "c.py": 20, "d.py": 20, "e.py": 10, "f.py": 1}
    assigned = shard_files(counts, 3)
    assert set(assigned) == set(counts)
    loads = [sum(n for f, n in counts.items() if assigned[f] == p) for p in range(3)]
    assert sorted(loads) == [40, 41, 50]
    assert shard_files(counts, 3) == assigned  # the same split on every worker
