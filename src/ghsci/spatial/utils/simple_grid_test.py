#!/usr/bin/env python3
"""Simple test script to verify grid performance optimizations."""

import sys
import os

# Add the src directory to the path so we can import the grid module
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../../..'))

def test_grid_functions():
    """Test the grid functions directly."""
    # Import the grid module directly
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "grid", 
        os.path.join(os.path.dirname(__file__), "grid.py")
    )
    grid_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(grid_module)
    
    # Run the benchmark function
    print("Running grid performance benchmark...")
    try:
        results = grid_module.benchmark_grid_functions()
        print("\nBenchmark Results:")
        print("==================")
        for key, value in results.items():
            print(f"{key}: {value}")
        print("\nBenchmark completed successfully!")
        return True
    except Exception as e:
        print(f"Error running benchmark: {e}")
        import traceback
        traceback.print_exc()
        return False

if __name__ == "__main__":
    success = test_grid_functions()
    sys.exit(0 if success else 1)