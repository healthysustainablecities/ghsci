import uuid

import pytest


@pytest.mark.integration
def test_results_list_no_active_project(client, clear_active_project):
    resp = client.get("/api/v1/results")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.integration
def test_results_latest_no_active_project(client, clear_active_project):
    resp = client.get("/api/v1/results/latest")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.integration
def test_results_invalid_job_id(client):
    resp = client.get("/api/v1/results/not-a-uuid")
    assert resp.status_code == 422


@pytest.mark.integration
def test_results_job_not_found(client):
    job_id = str(uuid.uuid4())
    resp = client.get(f"/api/v1/results/{job_id}")
    assert resp.status_code == 404


@pytest.mark.integration
def test_results_delete_job_not_found(client):
    job_id = str(uuid.uuid4())
    resp = client.delete(f"/api/v1/results/{job_id}")
    assert resp.status_code == 404


@pytest.mark.integration
def test_results_list_with_completed_job(client, job_factory):
    job_factory["create_completed_job_with_output"]()
    resp = client.get("/api/v1/results")
    assert resp.status_code == 200
    data = resp.json()
    assert isinstance(data, list)
    assert len(data) >= 1


@pytest.mark.integration
def test_results_all_with_completed_job(client, job_factory):
    job_factory["create_completed_job_with_output"]()
    resp = client.get("/api/v1/results/all")
    assert resp.status_code == 200
    data = resp.json()
    assert isinstance(data, list)
    assert len(data) >= 1


@pytest.mark.integration
def test_results_job_with_output(client, job_factory):
    job_id = job_factory["create_completed_job_with_output"]()
    resp = client.get(f"/api/v1/results/{job_id}")
    assert resp.status_code == 200
    data = resp.json()
    assert isinstance(data, list)
    assert len(data) >= 1
