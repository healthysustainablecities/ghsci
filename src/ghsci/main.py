"""
Main entry point for GHSCI API server.

How to run and precedence of settings:

- If you run via this module:
    python -m src.ghsci.main
  then the uvicorn.run(...) keyword arguments below are used as-is.
  Note: command-line flags to "python" do not override these values.

- If you run via the Uvicorn CLI directly:
    python -m uvicorn src.ghsci.api.server:app --host 0.0.0.0 --port 8000
  then the CLI flags you pass are used and this file is bypassed entirely.

Pick one path. For development convenience, using this module bakes in
lifespan/timeout defaults tuned for fast, graceful shutdown with SSE.
"""

from ghsci.api.server import app

if __name__ == "__main__":
    import uvicorn

    # Defaults tuned for graceful shutdown with SSE and quick keep-alive closure
    # Precedence note:
    # - Using this module (python -m src.ghsci.main) applies these defaults.
    # - Using Uvicorn CLI (python -m uvicorn ...) ignores this file and uses CLI flags.
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=8000,
        reload=True,  # dev only; disable in production
        lifespan="on",
        timeout_keep_alive=2,
        timeout_graceful_shutdown=10,
    )
