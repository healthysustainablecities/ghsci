"""A single remote image request may yield the owning thread to local work."""

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar

from ghsci._abort import raise_if_aborted

_work: ContextVar[Callable[[], bool] | None] = ContextVar("ndvi_work", default=None)


@contextmanager
def bind_ndvi_work(work: Callable[[], bool] | None) -> Iterator[None]:
    token = _work.set(work)
    try:
        yield
    finally:
        _work.reset(token)


def request_image[T](fetch: Callable[[], T]) -> T:
    """Only the blocking HTTP call leaves the writer. Drain it on every exit."""
    work = _work.get()
    if work is None:
        return fetch()
    raise_if_aborted()
    with bind_ndvi_work(None), ThreadPoolExecutor(1, thread_name_prefix="ndvi") as pool:
        future = pool.submit(fetch)
        while not future.done():
            raise_if_aborted()
            if not work():
                break
        image = future.result()
        raise_if_aborted()
        return image
