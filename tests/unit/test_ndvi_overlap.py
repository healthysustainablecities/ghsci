from concurrent.futures import ThreadPoolExecutor
from threading import Event, get_ident

import pytest

from ghsci._abort import IndicatorAbortedError, bind_abort_check
from ghsci._ndvi_overlap import bind_ndvi_work, request_image

pytestmark = pytest.mark.unit


def test_unbound_is_serial() -> None:
    assert request_image(get_ident) == get_ident()


def test_requests_are_scoped_and_joined() -> None:
    def project(i: int) -> int:
        ready = Event()
        done = Event()
        main = get_ident()

        def request() -> int:
            assert get_ident() != main
            ready.set()
            assert done.wait(3)
            return i

        def local() -> bool:
            assert get_ident() == main
            assert ready.wait(3)
            assert request_image(get_ident) == main
            done.set()
            return False

        with bind_ndvi_work(local):
            return request_image(request)

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(project, range(2))) == [0, 1]


def test_timeout_and_empty_response_propagate() -> None:
    def timeout() -> bytes:
        raise TimeoutError

    with bind_ndvi_work(lambda: False):
        with pytest.raises(TimeoutError):
            request_image(timeout)
        assert request_image(lambda: b"") == b""


def test_cancel_during_final_wait_discards_bytes_and_restores_context() -> None:
    stopped = Event()

    def request() -> bytes:
        stopped.set()
        return b"late"

    with bind_abort_check(stopped.is_set), bind_ndvi_work(lambda: False):
        with pytest.raises(IndicatorAbortedError):
            request_image(request)
    assert request_image(get_ident) == get_ident()


def test_cancel_before_request_avoids_fetch() -> None:
    with bind_abort_check(lambda: True), bind_ndvi_work(lambda: False):
        with pytest.raises(IndicatorAbortedError):
            request_image(lambda: pytest.fail("unexpected request"))


def test_local_failure_joins_request_and_restores_context() -> None:
    release = Event()
    finished = Event()

    def fetch() -> bytes:
        assert release.wait(5)
        finished.set()
        return b"discard"

    def stop() -> bool:
        release.set()
        raise RuntimeError("local failure")

    with bind_ndvi_work(stop), pytest.raises(RuntimeError, match="local failure"):
        request_image(fetch)
    assert finished.is_set()
    assert request_image(get_ident) == get_ident()
