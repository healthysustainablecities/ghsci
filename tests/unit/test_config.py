import pytest
from pathlib import Path
import os
import pydantic
from ghsci.settings.config import Config
from pydantic import Field

class DummyCoreConfig:
    # Used to monkeypatch CoreConfig.PROJECT_ROOT for isolated tests
    PROJECT_ROOT = Path("/tmp/project-root")

def test_config_path_resolution(monkeypatch, tmp_path):
    # Patch CoreConfig.PROJECT_ROOT to a temp dir
    from ghsci.settings import core_config
    monkeypatch.setattr(core_config, "PROJECT_ROOT", tmp_path)
    # Relative paths in config
    config = Config(
        data_dir=Path("data"),
        output_dir=Path("output"),
        osm_dir=Path("osm"),
        osm_extract_file=Path("extract.pbf"),
    )
    # model_post_init should make data_dir and output_dir absolute
    assert config.data_dir.is_absolute()
    assert config.output_dir.is_absolute()
    # osm_dir should be resolved relative to data_dir
    assert config.osm_dir == config.data_dir / "osm"
    # osm_extract_path property
    assert config.osm_extract_path == config.osm_dir / config.osm_extract_file

def test_config_ensure_directories(tmp_path, monkeypatch):
    # Patch CoreConfig.PROJECT_ROOT to a temp dir
    from ghsci.settings import core_config
    monkeypatch.setattr(core_config, "PROJECT_ROOT", tmp_path)
    config = Config(
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "output",
        osm_dir=tmp_path / "osm",
        osm_extract_file=Path("extract.pbf"),
    )
    # Remove dirs if they exist
    for d in [config.data_dir, config.output_dir, config.osm_dir]:
        if d.exists():
            os.rmdir(d)
    config.ensure_directories()
    assert config.data_dir.exists()
    assert config.output_dir.exists()
    assert config.osm_dir.exists()

def test_config_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "env_data"))
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path / "env_output"))
    monkeypatch.setenv("OSM_DIR", str(tmp_path / "env_osm"))
    monkeypatch.setenv("OSM_EXTRACT_FILE", "env_extract.pbf")

    config = Config()  # No arguments, so env vars are used

    assert str(config.data_dir) == str(tmp_path / "env_data")
    assert str(config.output_dir) == str(tmp_path / "env_output")
    assert str(config.osm_dir) == str(tmp_path / "env_osm")
    assert str(config.osm_extract_file) == "env_extract.pbf"

