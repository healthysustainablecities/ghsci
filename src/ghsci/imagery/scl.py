"""Sentinel-2 L2A scene classification classes."""

#: SCL classes that are not a clear observation of the ground.
SCL_EXCLUDED: frozenset[int] = frozenset({0, 1, 3, 8, 9, 10})
