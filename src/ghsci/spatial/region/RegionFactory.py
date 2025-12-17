from __future__ import annotations

from pathlib import Path
from typing import Mapping, Optional, Tuple

from .Region import Region


class RegionFactory:
    @staticmethod
    def from_settings(
        cfg: Mapping[str, object], *, base_dir: Optional[Path] = None
    ) -> Region:
        """
        Build a Region instance from settings mapping (snake_case).

        Expected shape:
        {
          "type": "bounds" | "file" | "place",
          # bounds
          "bounds"?: [minx, miny, maxx, maxy],
          "crs"?: str,
          "file"?: str,
          # place
          "place"?: str,
          # common
          "name"?: str,
          "buffer"?: float,  # Buffer distance in meters (default: 0.0)
        }

        Args:
            cfg: Region mapping (typically from config.yaml / settings schema).
            base_dir: If provided, relative file paths (region.type == \"file\") are resolved
                relative to this directory. This avoids reliance on global active-project state.
        """
        t = str(cfg.get("type"))
        name = cfg.get("name")
        name_str = str(name) if isinstance(name, str) else None

        if t == "bounds":
            bounds_val = cfg.get("bounds")
            if not isinstance(bounds_val, (list, tuple)) or len(bounds_val) != 4:
                raise ValueError(
                    "region.bounds must be a list of 4 numbers [minx,miny,maxx,maxy]"
                )
            try:
                minx, miny, maxx, maxy = [float(x) for x in bounds_val]  # type: ignore[assignment]
            except Exception:
                raise ValueError("region.bounds values must be numeric")
            crs = str(cfg.get("crs") or "EPSG:4326")
            return Region.from_bounds((minx, miny, maxx, maxy), crs, name_str)

        if t == "file":
            path = cfg.get("file")
            if not isinstance(path, str) or not path:
                raise ValueError("region.file must be a non-empty string path")

            path_obj = Path(path)
            if not path_obj.is_absolute() and base_dir is not None:
                path = str((base_dir / path_obj).resolve())

            return Region.from_file(path, name_str)

        if t == "place":
            place = cfg.get("place")
            if not isinstance(place, str) or not place:
                raise ValueError("region.place must be a non-empty string")
            return Region.from_place(place, name_str)

        raise ValueError(f"Unsupported region.type: {t}")
