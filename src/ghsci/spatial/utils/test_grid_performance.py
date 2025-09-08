#!/usr/bin/env python3
"""Test script to verify grid performance optimizations."""

import os
import sys

# Add the src directory to the path so we can import the grid module
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../.."))

from ghsci.spatial.utils.grid import benchmark_grid_functions


def main():
    """Run the grid performance benchmark."""
    print("Running grid performance benchmark...")
    try:
        results = benchmark_grid_functions()
        print("\nBenchmark Results:")
        print("==================")
        for key, value in results.items():
            print(f"{key}: {value}")
        print("\nBenchmark completed successfully!")
    except Exception as e:
        print(f"Error running benchmark: {e}")
        import traceback

        traceback.print_exc()


if __name__ == "__main__":
    main()
