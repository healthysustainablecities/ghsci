# Global Healthy and Sustainable City Indicators (GHSCI)

An open-source tool for measuring, monitoring and reporting on policy and spatial urban indicators for healthy, sustainable cities worldwide using open or custom data.  Designed to support participation in the [Global Observatory of Healthy and Sustainable Cities](https://healthysustainablecities.org)' [1000 city challenge](https://www.healthysustainablecities.org/1000cities).  

This software can be configured to support comparisons within- and between-cities and across time, benchmarking, analysis and monitoring of local policies, tracking progress, and inform interventions towards achieving healthy, equitable and sustainable cities.  It also support generating resources including maps, figures and reports in multiple languages, so these can be made accessible for use by local communities and stakeholders as a source of evidence to advocate for change.

This repository is for a rebuild of the software commencing in 2025, according to plans outlined here:
https://github.com/healthysustainablecities/ghsci-software-planning

Miro board sketch pad is here: https://miro.com/app/board/uXjVIkLYfCg=/?share_link_id=42390876726


## Getting started

This is an in-development version of the GHSCI software.  It is not yet ready for use, but you can follow the steps below to get started with the codebase.

### Prerequisites
- Python 3.12 or higher
- pip (Python package manager)

### Installation

1. **Clone the repository**
   ```bash
   git clone https://github.com/your-username/ghsci.git
   cd ghsci
   ```

2. **Create and activate a virtual environment**
   ```bash
   python -m venv venv
   source venv/bin/activate  # On Windows: venv\Scripts\activate
   ```

3. **Install the package in development mode**
   ```bash
   pip install -e .
   ```

### Running the FastAPI Application

1. **Ensure all required directories exist** (they should be created automatically, but if you encounter errors):
   ```bash
   python setup_directories.py
   ```

2. **Start the FastAPI server**
   ```bash
   uvicorn ghsci.api.server:app --host 0.0.0.0 --port 8000 --reload
   ```

3. **Access the API**
   - API Documentation: http://localhost:8000/docs
   - Root endpoint: http://localhost:8000/
   - Health check: http://localhost:8000/api/v1/health

### Alternative Installation with UV

If you prefer using UV:

1. **Install UV** (if not already installed)
   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   ```

2. **Install dependencies and build package**
   ```bash
   uv sync
   ```

3. **Activate environment and run**
   ```bash
   source .venv/bin/activate
   uvicorn ghsci.api.server:app --host 0.0.0.0 --port 8000 --reload
   ```

### Testing

To run tests:
```bash
pytest
# or for more verbose output:
pytest --tb=short -v
```

### Project Structure

The required directories are automatically created and tracked in git:
- `output/` - Analysis results and outputs
- `data/` - Input data (OSM, population, etc.)
- `db/` - Database files
- `working/` - Temporary working files
- `cache/` - Cached data for performance
- `logs/` - Application logs

### API Endpoints

- **Health**: `/api/v1/health`
- **Indicators**: `/api/v1/indicators`
- **Jobs**: `/api/v1/jobs`
- **Results**: `/api/v1/results`
- **Settings**: `/api/v1/settings`
- **Projects**: `/api/v1/projects`
- **Tiles**: `/api/v1/tiles`
- **Vectors**: `/api/v1/vectors`
