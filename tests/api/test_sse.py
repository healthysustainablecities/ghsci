import pytest


@pytest.mark.asyncio
@pytest.mark.integration
async def test_sse_shutdown_returns_503(async_client, app):
    app.state.is_shutting_down = True
    try:
        resp = await async_client.get("/api/v1/sse/jobs/stream")
        assert resp.status_code == 503
    finally:
        app.state.is_shutting_down = False
