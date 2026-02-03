import pytest


@pytest.mark.integration
def test_indicators_run_simple_indicator(
    client, indicator_without_inputs, vector_geojson_path
):
    indicator_id = indicator_without_inputs

    # Ensure the indicator exists
    schema_resp = client.get(f"/api/v1/indicators/{indicator_id}/schema")
    assert schema_resp.status_code == 200

    payload = {
        "parameters": {},
        "layers": {
            "pois": {
                "source_type": "file",
                "path": vector_geojson_path,
            }
        },
    }
    run_resp = client.post(f"/api/v1/indicators/{indicator_id}/run", json=payload)
    assert run_resp.status_code == 202
    data = run_resp.json()
    assert data.get("indicator_id") == indicator_id
    assert data.get("run_id")
    assert data.get("target_job_id")
