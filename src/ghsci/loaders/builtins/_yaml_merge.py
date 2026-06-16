"""Base + overlay merge for YAML-authored taxonomy lists.

``PoiLoader`` (Layer 2 destination categories) and ``OpenSpaceLoader``
(cascade kinds) both let an operator overlay extend a packaged base
list with identical semantics: an overlay entry whose ``id`` matches a
base entry REPLACES it in place (operator-overlay wins, mirroring the
OpenPOIService ``categories_docker.yml`` pattern); new ids are appended
in overlay order. This module is the single home for that merge.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol


class _HasId(Protocol):
    @property
    def id(self) -> str: ...


def merge_by_id[T: _HasId](base: Iterable[T], overlay: Iterable[T]) -> list[T]:
    """Merge ``overlay`` into ``base`` by each item's ``id``.

    Overlay items replace same-``id`` base items without moving them
    (base order is preserved); overlay items with new ids are appended
    in overlay order.
    """
    by_id: dict[str, T] = {item.id: item for item in base}
    for item in overlay:
        by_id[item.id] = item
    return list(by_id.values())


__all__ = ["merge_by_id"]
