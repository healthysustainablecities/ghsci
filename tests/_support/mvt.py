"""A minimal Mapbox Vector Tile reader for tests: layers, features, properties.

Enough of the protobuf wire format to read what ``ST_AsMVT`` writes — the
attribute values a tile actually serves — without a decoder dependency.
Geometry is skipped. Spec: github.com/mapbox/vector-tile-spec (2.1).
"""

from __future__ import annotations

import struct
from typing import Any


def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7


def _fields(buf: bytes) -> list[tuple[int, int, Any]]:
    """(field number, wire type, value) for every field of one message."""
    out: list[tuple[int, int, Any]] = []
    pos = 0
    while pos < len(buf):
        key, pos = _varint(buf, pos)
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, pos = _varint(buf, pos)
        elif wire == 1:
            value, pos = buf[pos : pos + 8], pos + 8
        elif wire == 2:
            length, pos = _varint(buf, pos)
            value, pos = buf[pos : pos + length], pos + length
        elif wire == 5:
            value, pos = buf[pos : pos + 4], pos + 4
        else:
            raise ValueError(f"unsupported wire type {wire}")
        out.append((number, wire, value))
    return out


def _value(buf: bytes) -> Any:
    [(number, _, raw)] = _fields(buf)
    if number == 1:
        return raw.decode()
    if number == 2:
        return struct.unpack("<f", raw)[0]
    if number == 3:
        return struct.unpack("<d", raw)[0]
    if number in (4, 5):
        return raw
    if number == 6:
        return (raw >> 1) ^ -(raw & 1)
    return bool(raw)


def _packed(buf: bytes) -> list[int]:
    values, pos = [], 0
    while pos < len(buf):
        value, pos = _varint(buf, pos)
        values.append(value)
    return values


def decode(tile: bytes) -> dict[str, list[dict[str, Any]]]:
    """Every layer's features, as their property dicts."""
    layers: dict[str, list[dict[str, Any]]] = {}
    for number, _, layer_buf in _fields(tile):
        if number != 3:
            continue
        name = ""
        keys: list[str] = []
        values: list[Any] = []
        features: list[bytes] = []
        for field, _, raw in _fields(layer_buf):
            if field == 1:
                name = raw.decode()
            elif field == 2:
                features.append(raw)
            elif field == 3:
                keys.append(raw.decode())
            elif field == 4:
                values.append(_value(raw))
        props = []
        for feature in features:
            tags = next((_packed(raw) for f, _, raw in _fields(feature) if f == 2), [])
            props.append(
                {keys[tags[i]]: values[tags[i + 1]] for i in range(0, len(tags), 2)}
            )
        layers[name] = props
    return layers
