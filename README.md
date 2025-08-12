# Global Healthy and Sustainable City Indicators (GHSCI)

An open-source tool for measuring, monitoring and reporting on policy and spatial urban indicators for healthy, sustainable cities worldwide using open or custom data.  Designed to support participation in the [Global Observatory of Healthy and Sustainable Cities](https://healthysustainablecities.org)' [1000 city challenge](https://www.healthysustainablecities.org/1000cities).  

This software can be configured to support comparisons within- and between-cities and across time, benchmarking, analysis and monitoring of local policies, tracking progress, and inform interventions towards achieving healthy, equitable and sustainable cities.  It also support generating resources including maps, figures and reports in multiple languages, so these can be made accessible for use by local communities and stakeholders as a source of evidence to advocate for change.

This repository is for a rebuild of the software commencing in 2025, according to plans outlined here:
https://github.com/healthysustainablecities/ghsci-software-planning

Miro board sketch pad is here: https://miro.com/app/board/uXjVIkLYfCg=/?share_link_id=42390876726


## Getting started

This is an in-development version of the GHSCI software.  It is not yet ready for use, but you can follow the steps below to get started with the codebase.

### Prerequisites
- [UV](https://github.com/astral-sh/uv?tab=readme-ov-file#installation) (Python package manager) installed

1. Clone the repository
2. Run `uv sync` to install dependencies, and build ghsci package
3. Activate the environment by running `.venv\Scripts\activate`
4. Run the application .... (?? See notebooks for examples; higher-level functionality to be implemented at a later date)
5. To run tests, use `uv run pytest` or `uv run pytest --tb=short -v` for more concise output.
- Note: some tests may fail due to scripts being in development; individual tests may be ignored, for example: `uv run pytest --ignore=tests/unit/utils/test_sample_points.py`
