from __future__ import annotations

from typing import Mapping, Tuple

from .Region import Region


class RegionFactory:
    @staticmethod
    def from_settings(cfg: Mapping[str, object]) -> Region:
        """
        Build a Region instance from settings mapping (snake_case).

        Expected shape:
        {
          "type": "bounds" | "polygon_file" | "place_name",
          # bounds
          "bounds"?: [minx, miny, maxx, maxy],
          "crs"?: str,
          # polygon_file
          "polygon_file"?: str,
          # place_name
          "place_name"?: str,
          # common
          "name"?: str,
        }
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

        if t == "polygon_file":
            path = cfg.get("polygon_file")
            if not isinstance(path, str) or not path:
                raise ValueError("region.polygon_file must be a non-empty string path")
            return Region.from_file(path, name_str)

        if t == "place_name":
            place = cfg.get("place_name")
            if not isinstance(place, str) or not place:
                raise ValueError("region.place_name must be a non-empty string")
            return Region.from_place(place, name_str)

        raise ValueError(f"Unsupported region.type: {t}")
