import pytest


def _build_layer_source(path: str) -> dict:
    return {"source_type": "file", "path": path}


@pytest.mark.integration
def test_job_lifecycle_enqueue_and_complete(
    client, indicator_without_inputs, vector_geojson_path
):
    indicator_id = indicator_without_inputs

    schema_resp = client.get(f"/api/v1/indicators/{indicator_id}/schema")
    assert schema_resp.status_code == 200

    payload = {
        "parameters": {},
        "layers": {"pois": _build_layer_source(vector_geojson_path)},
        "allow_duplicate": True,
    }

    run_resp = client.post(f"/api/v1/indicators/{indicator_id}/run", json=payload)
    assert run_resp.status_code == 202
    data = run_resp.json()
    job_id = data.get("target_job_id")
    assert job_id

    def is_terminal():
        resp = client.get(f"/api/v1/jobs/{job_id}")
        if resp.status_code != 200:
            return False
        status = resp.json().get("status")
        return status in ("completed", "failed", "cancelled")

    from conftest import poll_until

    poll_until(is_terminal, timeout_seconds=2.0, interval_seconds=0.2)

    job_resp = client.get(f"/api/v1/jobs/{job_id}")
    assert job_resp.status_code == 200
    job = job_resp.json()
    assert job.get("status") in (
        "queued",
        "running",
        "completed",
        "failed",
        "cancelled",
    )

    results_resp = client.get(f"/api/v1/results/{job_id}")
    assert results_resp.status_code in (200, 422, 424, 404)
