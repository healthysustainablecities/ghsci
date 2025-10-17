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
- Node.js 18 or higher (for frontend)
- npm or yarn package manager
- pip (Python package manager)

### Installation

1. **Clone the repository**
   ```bash
   git clone https://github.com/healthysustainablecities/ghsci.git
   cd ghsci
   ```

2. **Create and activate a virtual environment**
   ```bash
   python -m venv venv
   source venv/bin/activate  # On Windows: .venv\Scripts\activate
   ```

3. **Install the package in development mode**
   ```bash
   pip install -e .
   ```

### Running the FastAPI Application

1. **Start the FastAPI server**
   ```bash
   python -m uvicorn src.ghsci.api.server:app \
     --host 0.0.0.0 --port 8000 --reload \
     --lifespan on --timeout-keep-alive 2 --timeout-graceful-shutdown 10
   ```
   - Press CTRL+C once to begin graceful shutdown (up to ~10s); press CTRL+C again to force quit.
   - Uvicorn uses `--timeout-graceful-shutdown` to cap the wait for open connections; combined with our lifespan cleanup and a short `--timeout-keep-alive`, shutdown should complete quickly even with SSE.

2. **Access the API**
   - API Documentation: http://localhost:8000/docs
   - Root endpoint: http://localhost:8000/
   - Health check: http://localhost:8000/api/v1/health

### Frontend Setup and Development

The GHSCI frontend is a React application built with TypeScript, Vite, and Material-UI. It provides an interactive web interface for the GHSCI API.

#### Frontend Prerequisites
- **Node.js 18+**: Download from [nodejs.org](https://nodejs.org/)
- **npm**: Usually comes with Node.js, or install yarn: `npm install -g yarn`

#### Frontend Installation

1. **Navigate to the frontend directory**
   ```bash
   cd frontend
   ```

2. **Install dependencies**
   ```bash
   npm install
   # or with yarn:
   # yarn install
   ```

3. **Generate API client code** (this connects to your FastAPI backend)
   ```bash
   npm run generate:api
   # or with yarn:
   # yarn generate:api
   ```

#### Running the Frontend

1. **Start the development server**
   ```bash
   npm run dev
   # or with yarn:
   # yarn dev
   ```

2. **Access the frontend**
   - Frontend: http://localhost:3000
   - The app will automatically open in your browser
