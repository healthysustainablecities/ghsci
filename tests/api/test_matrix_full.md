# API Test Matrix — Full Coverage (Initial)

## Status
- GET /api/v1/status
  - 200, {"status":"ok"}

## Settings
- GET /api/v1/settings
  - No active project => {"config":{}}
  - With active project => config dict
- PUT /api/v1/settings
  - No active project => 400
  - Invalid config => 400
  - Valid config => 200 + hash
- POST /api/v1/settings/reload
  - With active project => 200
- GET /api/v1/settings/raw
  - Missing config => empty content
  - Existing config => raw yaml
- PUT /api/v1/settings/raw
  - Invalid YAML => 400
  - Valid YAML => 200
- GET /api/v1/settings/schema
  - 200 + schema

## Projects
- GET /api/v1/projects
  - 200 + [] (empty)
- POST /api/v1/projects
  - 201 + Location
  - 409 duplicate
  - 422 invalid name
- GET /api/v1/projects/active
  - empty when none, name when selected
- POST /api/v1/projects/{name}/select
  - 204 valid, 404 missing
- DELETE /api/v1/projects/{name}
  - 400 active, 403 example, 404 missing
- GET /api/v1/projects/{name}
  - exists true/false
- GET /api/v1/projects/{name}/region/bounds
  - bounds resolved or error
- GET /api/v1/projects/{name}/files
  - list or 404
- POST /api/v1/projects/{name}/files/upload
  - valid upload, invalid extension, oversized

## Indicators
- GET /api/v1/indicators
  - list schemas
- GET /api/v1/indicators/{id}/schema
  - 200 valid, 404 invalid
- POST /api/v1/indicators/{id}/run
  - 400 missing active project
  - 400 missing layers/params
  - 202 valid

## Jobs
- GET /api/v1/jobs
  - no active => []
- GET /api/v1/jobs/{job_id}
  - 404 missing
- PATCH /api/v1/jobs/{job_id}
  - 404 missing
- GET /api/v1/jobs/{job_id}/log
  - 404 missing
- DELETE /api/v1/jobs/{job_id}
  - 404 missing
- DELETE /api/v1/jobs
  - 200 deleted_count (0 if no active)
- DELETE /api/v1/jobs/truncate
  - 200 deleted_count

## Results
- GET /api/v1/results
  - 200 []
- GET /api/v1/results/latest
  - 200 []
- GET /api/v1/results/{job_id}
  - 422 invalid format
  - 404 missing
- DELETE /api/v1/results/{job_id}
  - 404 missing

## Tiles
- GET /api/v1/tiles/_selfcheck
  - 200 or 503
- GET /api/v1/tiles/_cache/stats
  - 200
- POST /api/v1/tiles/_cache_clear
  - 200
- GET /api/v1/tiles/tilejson.json
  - 400 for relative path
- GET /api/v1/tiles/{z}/{x}/{y}.{ext}
  - 400 for relative path
- GET /api/v1/tiles/bounds
  - 400 for relative path
- GET /api/v1/tiles/info
  - 400 for relative path
- GET /api/v1/tiles/metadata
  - 400 for relative path

## Vectors
- GET /api/v1/vectors/metadata
  - 4xx invalid path
- GET /api/v1/vectors/geojson
  - 4xx invalid path
- GET /api/v1/vectors/bounds
  - 4xx invalid path
- GET /api/v1/vectors/tiles/{z}/{x}/{y}.mvt
  - 4xx invalid path
- GET /api/v1/vectors/tilejson.json
  - 4xx invalid path

## MVT
- GET /api/v1/mvt/tiles/{z}/{x}/{y}.mvt
  - 4xx/500 invalid path
- GET /api/v1/mvt/features
  - 4xx/500 invalid path
- GET /api/v1/mvt/metadata
  - 4xx/500 invalid path

## SSE
- GET /api/v1/sse/jobs/stream
  - 503 if shutting down
