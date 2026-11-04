"""``make dev``'s API: uvicorn's auto-reload, which waits for a run to finish.

``uvicorn --reload`` restarts the server the moment a watched file changes, and
a ``git pull`` into the checkout is such a change. The restart is a clean
shutdown, the shutdown stops the workers, and the run they were executing ends
``failed`` with ``worker exited (code=-9)``, an hour of a large city gone to a
pull that had nothing to do with it.

This is the same reload, held back while the server is executing: it reads
``GET /api/v1/system/admission``, the two counts the deploy drain waits on
(``deploy/switch.sh``), and restarts at the first poll, a few seconds apart, that
finds both at zero. A server process that has died has nothing to interrupt, so
a file that broke the last start reloads as soon as it is fixed.

Only ``src/`` is watched: a pull of tests, docs or the web app restarts nothing.

Development only. Production runs one release that nothing edits (``make run``,
``deploy/systemd/ghsci-api.service``).
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
from typing import Any
from urllib.request import ProxyHandler, build_opener

import uvicorn
from uvicorn.supervisors import ChangeReload

# ponytail: a phase that starts during a hold spawns its worker from the files on
# disk, so it runs the pulled code under an API still on the old. The worst case is
# that worker failing, which is what the restart did to the whole run. Run the
# server from a checkout nobody pulls into if that ever matters.
_SRC = Path(__file__).resolve().parent.parent / "src"
_PROBE_TIMEOUT_S = 5.0

# A proxy configured for the machine has no business between us and loopback.
_OPENER = build_opener(ProxyHandler({}))
_log = logging.getLogger("uvicorn.error")


def is_busy(host: str, port: int) -> bool:
    """Whether a restart now would interrupt work: phases executing, or mutating
    requests in flight. A probe that times out counts as busy: the server is
    there and may be working. So only ask a server whose process is alive, since
    the reloader holds the listening socket, and a dead one times out as well."""
    url = f"http://{host}:{port}/api/v1/system/admission"
    try:
        with _OPENER.open(url, timeout=_PROBE_TIMEOUT_S) as response:
            state = json.load(response)
    except TimeoutError:
        return True
    except (OSError, ValueError):
        return False
    return bool(state["executing"] or state["shared_lease_count"])


class DrainingReload(ChangeReload):
    """A reloader that keeps what changed until the server is not busy."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._held: set[Path] = set()

    def should_restart(self) -> list[Path] | None:
        changes = super().should_restart()
        holding = bool(self._held)
        self._held.update(changes or ())
        if not self._held:
            return None
        if self.process.is_alive() and is_busy(self.config.host, self.config.port):
            if not holding:
                _log.warning(
                    "%d changed file(s): reload held until the server is idle",
                    len(self._held),
                )
            return None
        held, self._held = sorted(self._held), set()
        return held


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    config = uvicorn.Config(
        "ghsci.api:create_app_from_deployment",
        factory=True,
        host=args.host,
        port=args.port,
        reload=True,
        reload_dirs=[str(_SRC)],
    )
    server = uvicorn.Server(config)
    DrainingReload(config, target=server.run, sockets=[config.bind_socket()]).run()


if __name__ == "__main__":
    main()
