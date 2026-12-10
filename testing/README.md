# Testing the Earth Engine indicators against legacy

Notebooks that run GHSCI's own code for legacy's Earth Engine indicators outside the app, one city at a time, and
compare the result with legacy's Earth Engine run where one exists (ADR 0019, ADR 0025).

| Notebook | Indicator |
| --- | --- |
| `urban_heat_vulnerability_index.ipynb` | Urban heat vulnerability index (GUHVI), `urban_heat.method`: `legacy_open` or `legacy_ee` |

The green index (large public urban green space) gets its notebook once its Earth Engine route lands
(`docs/superpowers/specs/2026-11-30-green-index-earth-engine-design.md`).

## What they run

Nothing in a notebook computes. Every figure comes from the code an apply runs:

- `ghsci.testing.legacy_runs`: the app's own loaders through its runner, on a project kept in a folder of your choice
  (an embedded DuckDB): a second run reuses every step whose inputs did not change;
- `ghsci.imagery.legacy_reference`: legacy's seven reference runs (`tests/fixtures/legacy_ee`: Las Palmas, Olomouc,
  Wellington, Tallinn, Santo Domingo, Copenhagen, Djibouti), and the parity study's comparison protocol on its frozen
  statistics.

The live tests (`tests/integration/test_heat_layers_live.py`, `tests/integration/test_legacy_heat_index_live.py`) use
the same functions.

## Install and run

```bash
pip install -e . jupyterlab matplotlib
jupyter lab testing/
```

Set `CITY` in the first code cell: a reference city's code, or the path to a GeoPackage with your own region (and
`METRIC_CRS`).

## Credentials

The same settings as the app, read from the environment. A notebook prints only whether each is set, never its value.

| Setting | What it adds |
| --- | --- |
| `GHSCI_USGS__USERNAME`, `GHSCI_USGS__M2M_TOKEN` | Legacy's top-of-atmosphere albedo, and the Landsat scenes Planetary Computer lacks |
| `GHSCI_STORAGE__REFERENCE_DIR` | The folder holding the operator's GRDI copy (`<dir>/grdi`, see `docs/DEPLOY.md`): the deprivation inputs of the adaptive capability; the server's `/opt/ghsci/reference` by default |
| `GHSCI_EARTH_ENGINE__*` | The deployment's Earth Engine service account, for `legacy_ee` only |

Without them the run is "open only": albedo from surface reflectance, those scenes left out, and without GRDI no
adaptive capability, index or class. The notebook says which of these apply.

## Time

Downloads go to the run folder's cache. A second run in the same folder reuses every step and reads nothing.
`legacy_ee` also needs the deployment's Earth Engine service account (`GHSCI_EARTH_ENGINE__*`).
