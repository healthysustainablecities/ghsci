import os
import socket
import sys

import pytest

# Add project root to Python path for imports
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if project_root not in sys.path:
    sys.path.insert(0, project_root)


def pytest_addoption(parser):
    parser.addoption(
        "--run-network",
        action="store_true",
        default=False,
        help="run tests that require external network access (Overpass API)",
    )


def _has_internet(host: str = "overpass-api.de") -> bool:
    try:
        socket.gethostbyname(host)
        return True
    except socket.gaierror:
        return False


def pytest_collection_modifyitems(config, items):
    if config.getoption("--run-network"):
        return

    skip_net = pytest.mark.skip(reason="need --run-network option to run")
    for item in items:
        if "network" in item.keywords:
            item.add_marker(skip_net)
            # Additionally, skip if no internet connection even when flag provided
        elif "network" in item.keywords and not _has_internet():
            item.add_marker(pytest.mark.skip(reason="no internet connection"))
