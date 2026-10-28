-- A project's study area drawn small, for its card on the home page.
--
-- Computed once from the data-preparation output that wrote the region, and
-- keyed by that output: a new preparation publishes a new output and gets a
-- new row, and an output pruned by retention or deleted with its project takes
-- its row with it. ``outline_path`` is an SVG path in a 160 x 100 box;
-- ``area_km2`` is the region's geodesic area.
CREATE TABLE region_thumbnail (
    phase_output_id TEXT PRIMARY KEY
        REFERENCES phase_outputs(id) ON DELETE CASCADE,
    area_km2        REAL NOT NULL,
    outline_path    TEXT NOT NULL
);
