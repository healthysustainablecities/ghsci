import sys

from pathlib import Path

import geopandas as gpd

import quackosm as qosm

from ghsci.settings import *

def main():
    print("Data lives in:", Path(settings.project_root/settings.data_dir).resolve())
    

    # load the PBF file specified in settings
    pbf_path = Path(settings.project_root/settings.data_dir/settings.OSM_dir/settings.osm_extract_file)
    if not pbf_path.exists():
        raise FileNotFoundError(f"{pbf_path} not found in data_dir")
    
    parquet_path = qosm.convert_pbf_to_parquet(pbf_path, working_directory=Path(settings.project_root/settings.working_dir).resolve())

    print("Parquet files created in:", parquet_path)
    # read the GeoParquet dataset
    gdf = gpd.read_parquet(parquet_path)

    # print the number of features
    print("Number of features:", len(gdf))



if __name__ == "__main__":
    main()



