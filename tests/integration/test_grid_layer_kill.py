"""A process killed while it stores a grid layer (ADR 0028): the earlier values
stay, the same batch then completes, and a prune removes what was left behind."""

from __future__ import annotations

import multiprocessing
import os
import signal
from collections.abc import Callable
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

import pytest

from ghsci.loaders.types import CuratedWriteBatch
from ghsci.spatial import grid_file
from tests._support.backends import (
    CONTRACT_BACKENDS,
    POSTGRES_DSN_ENV,
    open_backend,
    open_project,
)
from tests._support.grid import layer_write, write_grid, write_layer


def _write_and_stop(kind: str, tmp_path: Path, point: str, pipe: Connection) -> None:
    """The child: store a layer, begin to replace it, and stop for good at ``point``,
    after sending what it wrote and the digest its own transaction sees."""
    with open_backend(kind, tmp_path) as home:
        project = open_project(home)
        backend = project.backend
        layers = backend.grid_layers
        a, b = write_grid(backend, {"a": (0, 0), "b": (0, 1)}).values()
        old = {a: 1.0, b: 2.0}
        write_layer(backend, "lst_c", old)

        def stop_at(do: Callable[..., None], *, before: bool) -> Callable[..., None]:
            def stop(*args: Any) -> None:
                if not before:
                    do(*args)
                pipe.send((project.project_id, old, layers.digest("lst_c")))
                signal.pause()

            return stop

        records = layers._records
        if point == "before the rename":
            grid_file.durable_replace = stop_at(grid_file.durable_replace, before=True)
        else:
            records.put_input = stop_at(
                records.put_input, before=point == "before the row"
            )
        _replace(backend, old)


def _replace(backend: Any, old: dict[Any, float]) -> dict[Any, float]:
    new = {fid: value + 10 for fid, value in old.items()}
    backend.apply_curated_write_batch(
        CuratedWriteBatch(grid_layers=[layer_write(backend, "lst_c", new)])
    )
    return new


@pytest.mark.parametrize("backend_kind", CONTRACT_BACKENDS)
@pytest.mark.parametrize(
    ("point", "stages", "files", "pruned"),
    [
        # The old file and the stage.
        ("before the rename", 1, 1, 2),
        # The old file: the second apply uses the new one.
        ("before the row", 0, 2, 1),
        ("before the commit", 0, 2, 1),
    ],
)
def test_a_killed_writer_leaves_the_earlier_layer(
    backend_kind: str,
    point: str,
    stages: int,
    files: int,
    pruned: int,
    tmp_path: Path,
) -> None:
    if backend_kind == "postgres" and not os.environ.get(POSTGRES_DSN_ENV):
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    spawn = multiprocessing.get_context("spawn")
    pipe, child_end = spawn.Pipe()
    child = spawn.Process(
        target=_write_and_stop, args=(backend_kind, tmp_path, point, child_end)
    )
    child.start()
    child_end.close()  # so that a child that fails ends the wait
    try:
        assert pipe.poll(60), "the child did not reach the point"
        project_id, old, seen_by_child = pipe.recv()
    finally:
        child.kill()
        child.join()
    assert child.exitcode == -signal.SIGKILL

    with open_backend(backend_kind, tmp_path) as home:
        directory = home.project_lifecycle.artifacts_dir(project_id) / "grid"
        assert len(list(directory.glob(".*.tmp"))) == stages
        assert len(list(directory.glob("*.tif"))) == files

        reopened = home.open_project_backend(project_id)
        layers = reopened.grid_layers
        assert layers.values("lst_c") == old
        # The child's transaction held the new row only at the last point.
        assert (layers.digest("lst_c") != seen_by_child) == (
            point == "before the commit"
        )

        new = _replace(reopened, old)
        assert layers.values("lst_c") == new
        assert layers.prune() == pruned
        assert layers.values("lst_c") == new
        assert [p.stem for p in directory.iterdir()] == [layers.digest("lst_c")]
