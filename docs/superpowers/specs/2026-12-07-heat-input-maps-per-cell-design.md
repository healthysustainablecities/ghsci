# Heat's satellite input maps on each cell's own pixels

Date: 2026-12-07. Status: approved by the owner ("Approve", 2026-12-07) and built.

## Why

The map "Hot-season vegetation" on a 100 m grid showed blocks of ten by ten cells with one value. Not a fault
of the pipeline: urban heat averages every layer over 1 km squares, the scale of the published index, and each cell
took the value of its squares. For the index that is right. For a map of an input whose source has 30 m or 40 m
pixels it reads as an error.

## Goal

The four satellite inputs (land surface temperature, albedo, hot-season NDVI and NDBI) are mapped from the pixels
inside each cell. The index, its three scores, the class, every city figure and the other six inputs do not move.

Not a goal: a finer index. Not allowed: any computed figure reading the finer values.

## Approaches

1. **Explain only.** Keep the squares, add a note on every heat map. Cheapest, and the first thing built; the owner
   then asked for the input layers at their own grain.
2. **Everything per cell.** Measure all inputs per cell and score them there. Changes every published number and
   gives the index a precision its 1 km inputs do not have. Rejected.
3. **Two values for the four satellite layers (chosen).** The loader writes the squares' value and, beside it, the
   cell's own (`<key>_cell`). The maps of the four inputs read the second; all else reads the first.

## Design

- Loader (`loaders/builtins/urban_heat.py`): `_measured` returns the squares' values and the cells' own from the
  same land pixels, one read. `OWN_PIXELS = "_cell"` is the one mark, in `_heat_keys.py`, a module that imports nothing so that reading it does not tie every indicator's code hash to the loader.
- Indicators (`indicators/builtins/urban_heat.py`): `HeatInput.own_pixels` marks the four. Each gets a second grid
  indicator `urban_heat_<input>_cell`, tagged `metric_family=<the 1 km slug>`: one metric, its map from the cell, its
  city figure from the squares. The 1 km grid indicator stays, unpublished, because the scores and the city rollup
  read it.
- Portal (`indicators/metrics.py`): a family shows one member per grain, the publication owner first. Heat maps on
  the squares carry the basis note `per_km_square`.
- No setting, no migration, no frontend change. Heat is measured again once per project; until that run the four
  input maps of an existing project are empty (their figures and every other heat map stay).

## Held by tests

- The value pins (`tests/fixtures/imagery/value_pins.json`): the twenty old observations are identical.
  `test_with_squares_the_size_of_the_cells_the_two_values_agree`: same pixels, same land rule.
- `test_only_the_input_maps_read_what_a_cell_saw_itself`: nothing computed reads `_cell`.
- `test_a_satellite_input_is_mapped_on_the_cells_own_pixels`, `test_what_is_measured_on_the_squares_says_so`.

## Left as it is

The PDF report's surface temperature map shows the squares, as legacy's report does.
