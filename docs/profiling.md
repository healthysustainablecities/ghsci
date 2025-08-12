# Profiling (pyinstrument 5.x)

Minimal profiling that saves an HTML report and a .pyisession file.

## Install

```bash
pip install pyinstrument>=5
```

## Quick start (global helpers)

```python
from ghsci.utils.profiling import enable_profiling, profile, profile_block, analyze_profile

enable_profiling(output_dir="output", subdir="demo")

@profile(save_to="my_function.html")
def my_function():
    import time
    time.sleep(0.05)

my_function()

with profile_block("data_step", save_to="data_step.html"):
    import time
    time.sleep(0.02)

analyze_profile("output/demo/profiling/my_function.pyisession")
```

- HTML: `output/demo/profiling/my_function.html`
- Session: `output/demo/profiling/my_function.pyisession`

## Instance usage (isolated config)

```python
from ghsci.utils.profiling import Profiler

prof = Profiler(enabled=True, output_dir="output", subdir="experiment")

@prof.profile_function(save_to="step.html")
def step():
    import time
    time.sleep(0.03)

step()

with prof.profile_block("batch", save_to="batch.html"):
    import time
    time.sleep(0.04)
```

## Sessions

```python
from ghsci.utils.profiling import Profiler

prof = Profiler(enabled=True, output_dir="output", subdir="session_demo")

with prof.session("import_pipeline", save_to="pipeline.html"):
    # steps...
    pass
```

## Notes

- Outputs go to `output_dir/(subdir)/profiling/`.
- The module only logs; configure Python logging in your app if needed.
- For concurrent tasks, prefer one Profiler instance per task.
