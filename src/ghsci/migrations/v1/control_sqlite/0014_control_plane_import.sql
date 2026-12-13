-- One-time imports into the control plane (spec D7, ADR 0026). A row means
-- the named import committed; it is written in the same transaction as the
-- imported rows, so an interrupted import leaves no marker and is redone.
CREATE TABLE control_plane_import (name TEXT NOT NULL PRIMARY KEY, completed_at TEXT NOT NULL) STRICT;
