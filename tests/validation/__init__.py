"""Independent validation of the routing engine.

Separate from the unit suite on purpose. Unit tests pin the behaviour we
INTENDED; these ask whether that behaviour is right, by checking it against
answers derived some other way: arithmetic on a network small enough to solve
by hand, an independent shortest-path implementation, and — where a Java
toolchain is available — a third-party routing engine.

Run with ``make test-validation``. Nothing here is required to install or run
GHSCI: the third-party tier is an optional dev extra and skips cleanly when it
is absent, so the community install never needs Java.
"""
