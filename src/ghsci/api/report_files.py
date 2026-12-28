"""Resolve a published PDF inside the current project, even after a restore."""

from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname
from uuid import UUID

from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import FileAssetId
from ghsci.storage.interfaces.backend import ProjectBackend
from ghsci.storage.interfaces.report_run import ReportRun


def report_file(
    project: ProjectBackend, run: ReportRun | None, root: Path
) -> Path | None:
    if run is None or run.status != "succeeded" or not run.output_asset_id:
        return None
    try:
        asset = project.file_asset.get(FileAssetId(UUID(run.output_asset_id)))
    except NotFoundError:
        return None
    stored = Path(url2pathname(urlsplit(asset.storage_uri).path))
    # Never open the old absolute URI. Anchor the project/reports/generation
    # suffix at this deployment's artifact root.
    if len(stored.parts) < 4 or stored.parts[-4:-2] != (root.name, "reports"):
        return None
    reports = root.resolve() / "reports"
    path = reports / stored.parent.name / stored.name
    if path.suffix != ".pdf" or path.resolve() != path or not path.is_file():
        return None
    return path
