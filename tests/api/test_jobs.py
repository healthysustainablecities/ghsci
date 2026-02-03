import uuid

import pytest


@pytest.mark.integration
def test_jobs_list_no_active_project(client, clear_active_project):
    resp = client.get("/api/v1/jobs")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.integration
def test_jobs_get_not_found(client):
    job_id = str(uuid.uuid4())
    resp = client.get(f"/api/v1/jobs/{job_id}")
    assert resp.status_code == 404


@pytest.mark.integration
def test_jobs_update_not_found(client):
    job_id = str(uuid.uuid4())
    resp = client.patch(f"/api/v1/jobs/{job_id}", json={"status": "running"})
    assert resp.status_code == 404


@pytest.mark.integration
def test_jobs_log_not_found(client):
    job_id = str(uuid.uuid4())
    resp = client.get(f"/api/v1/jobs/{job_id}/log")
    assert resp.status_code == 404


@pytest.mark.integration
def test_jobs_delete_not_found(client):
    job_id = str(uuid.uuid4())
    resp = client.delete(f"/api/v1/jobs/{job_id}")
    assert resp.status_code == 404


@pytest.mark.integration
def test_jobs_delete_existing_job(client, job_factory):
    job_id = job_factory["create_job"]()
    resp = client.delete(f"/api/v1/jobs/{job_id}")
    assert resp.status_code == 204
    get_resp = client.get(f"/api/v1/jobs/{job_id}")
    assert get_resp.status_code == 404


@pytest.mark.integration
def test_jobs_delete_all_no_active_project(client, clear_active_project):
    resp = client.delete("/api/v1/jobs")
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("deleted_count") == 0


@pytest.mark.integration
def test_jobs_truncate(client):
    resp = client.delete("/api/v1/jobs/truncate")
    assert resp.status_code == 200
    data = resp.json()
    assert "deleted_count" in data
