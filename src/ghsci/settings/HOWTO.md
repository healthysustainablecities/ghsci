# HOWTO: Adding settings (clear, concise, correct)

This project’s settings are **Pydantic models** and the user-editable values live in **`config.yaml`**.

## Mental model (end-to-end)

- **Types + schema**: `src/ghsci/settings/config.py`
- **Load/save YAML**: `src/ghsci/settings/loader.py`
- **Runtime access (cached)**: `from ghsci.settings import get_settings` (use `reload_settings()` to re-read `config.yaml`)
- **API schema**: `/api/v1/settings/schema` (generated from `UserConfig`)
- **Job determinism**: on submission, the API snapshots `state.user.model_dump(mode="json")` into `runs.context["user_config"]`
  - Job execution should not read `config.yaml` or depend on global “active project”.
  - If a setting is needed during execution, read it from **run context** (`runs.context`).

---

## 1) Add a new settings section (a new top-level key in `config.yaml`)

Example goal: add a new section `bus` so users can configure bus-related inputs.

### Step 1 — Define the model(s) in `config.py`

Edit `src/ghsci/settings/config.py`:

- **Simple section** (single model): create `class BusConfig(BaseModel): ...`
- **Variant section** (discriminated union like `osm`/`population`): create base + variants + union alias using a `type` discriminator.

Minimal patterns:

```python
# Simple
class BusConfig(BaseModel):
    enabled: bool = Field(True, title="Enabled", description="Enable bus layer")
    headway_min: int = Field(10, ge=1, title="Headway (min)", description="Peak headway")
```

```python
# Discriminated union (file vs service)
class BaseBusSource(BaseModel):
    enabled: bool = Field(True, title="Enabled", description="Enable bus layer")

class BusFileSource(BaseBusSource):
    type: Literal["file"] = Field("file")
    file: str = Field("", min_length=1, title="File", description="Path to GTFS zip")

class BusServiceSource(BaseBusSource):
    type: Literal["service"] = Field("service")
    service_url: str = Field("", min_length=1, title="Service URL", description="GTFS endpoint")

BusConfig = Annotated[Union[BusFileSource, BusServiceSource], Field(discriminator="type")]
```

### Step 2 — Add it to `UserConfig`

Still in `src/ghsci/settings/config.py`, add a new field to `class UserConfig(BaseModel)`:

```python
bus: BusConfig = Field(
    default_factory=BusConfig,  # or lambda: BusServiceSource(...)
    title="Bus",
    description="Bus/GTFS configuration",
)
```

**Rule**: if it’s not a field on `UserConfig`, it won’t appear in `/api/v1/settings/schema` and won’t be part of the validated config.

### Step 3 — Do you need a loader migration?

Usually **no**. You only edit `src/ghsci/settings/loader.py` when you are:

- Renaming existing keys
- Changing an existing section’s shape non-backwards-compatibly
- Migrating an old pattern to a new one (see `_migrate_config_to_unified_pattern`)

If you’re just adding a new section with defaults, **Pydantic will handle it**.

### Step 4 — Update consumers (only if the new setting is used)

- **API/UI time**: `get_settings().user.bus...`
- **Job execution time**: read from `runs.context["user_config"]["bus"]...` (not from `get_settings()`)

### Step 5 — Verify

- Restart the server
- Check `/api/v1/settings/schema` includes `bus`
- Check `GET /api/v1/settings` returns `bus`
- Update `config.yaml` and ensure it validates
- Submit a job and confirm `runs.context["user_config"]["bus"]` is present

---

## 2) Add a setting to an existing section (example: Region)

### Step 1 — Identify where the setting belongs

- If the section is a **discriminated union** (`RegionConfig`, `OSMConfig`, etc.), add the field to the **base class** so all variants inherit it.
  - Example: `BaseRegion` in `src/ghsci/settings/config.py`
- If the section is a **single model** (example: `RasterConfig`), add the field directly to that model.

### Step 2 — Add the field with a default

Edit the appropriate model and add a `Field(...)` with:

- a default (or `default_factory`)
- a good description
- validation constraints when applicable

Example (Region):

```python
class BaseRegion(BaseModel):
    name: str = Field(...)
    buffer: float = Field(
        default=0.0,
        ge=0.0,
        title="Buffer Distance",
        description="Buffer distance in meters applied around the region boundary.",
    )
```

### Step 3 — Update any relevant factory/docs

If there is a factory that documents or interprets the section, update it.
For Region, update the expected-shape docstring in:

- `src/ghsci/spatial/region/RegionFactory.py` (`RegionFactory.from_settings()`)

### Step 4 — Verify

- Restart the server
- Confirm the new field appears in `/api/v1/settings/schema`
- Confirm loading a config **without** the field still works (default applied)
- Confirm invalid values are rejected (validation works)
- Submit a new job and confirm it’s present in `runs.context["user_config"]["region"]["buffer"]`

---

## Common mistakes

- **Added model but not `UserConfig` field**: schema/API won’t include it.
- **No default for new field**: existing configs may fail validation.
- **Using `get_settings()` during job execution**: breaks determinism; use `runs.context`.
- **Changed config shape without a migration**: old configs break; add a loader migration.

## Minimal checklist

- [ ] Add/modify Pydantic model(s) in `src/ghsci/settings/config.py`
- [ ] Add to `UserConfig` if it’s a new section
- [ ] Provide defaults + validation
- [ ] Update any factory/docs that reference the config shape
- [ ] Restart server and verify `/api/v1/settings/schema`
- [ ] Confirm job submission snapshot includes the new setting

---

## Example: Add optional `sample_points` (file/custom)

YAML shape:

```yaml
sample_points:
  type: file
  file: data/sampling/points.gpkg
  layer: points          # optional
  query: "group == 'A'"  # optional
```

Rules for this project:

- **Upload location**: sample point files live under `data/sampling/` (use the same project upload endpoint as other kinds).
- **Determinism**: file paths are resolved at config-load time (relative to `config.yaml`) and snapshotted into `runs.context["user_config"]` as **absolute paths**.
- **Execution**: jobs load sample points from `runs.context["user_config"]["sample_points"]` and inject them as `ctx.sample_points` in the indicator execution context (not in the layers dictionary).
