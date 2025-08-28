"""
Main entry point for GHSCI API server.
This file provides a clean entry point for running the FastAPI application.
"""

from ghsci.api.server import app

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000, reload=True)



