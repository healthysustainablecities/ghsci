# Task performance telemetry overhead — 2026-08-07

## Scope

Stage 1 adds a task-local `ContextVar` lookup to the uninstrumented DuckDB
statement path. Timers and metric aggregation run only while a loader or
indicator task is bound to a recorder.

## Idle-path microbenchmark

Environment: local project virtual environment, Python 3.13, DuckDB 1.5.5,
Apple desktop, 7 August 2026.

The benchmark compared one million unbound recorder lookups with ten thousand
in-memory `SELECT 1` statements:

| Measurement | Result |
|---|---:|
| Unbound task-recorder lookup | 32.0 ns |
| Minimal DuckDB statement | 54.0 µs |
| Estimated added idle-path cost | 0.059% |

This is deliberately a worst-case denominator: production spatial statements
are far longer than an in-memory scalar select. Active recording adds a fixed
pair of monotonic-clock reads and one in-memory aggregation per statement, plus
timers at a small number of loader/indicator phase boundaries. It performs no
additional database or filesystem I/O.

## Correctness gates

- Deterministic-clock unit test for phase, database, counter, and wall metrics.
- Task-context isolation test: statements before and after the binding are not
  attributed to the task.
- IPC round-trip test with strict rejection of unknown fields.
- SQLite workflow repository contract test for typed metric persistence.
- Strict mypy and ruff gates.

This benchmark characterizes telemetry overhead only. It is not a Turin
pipeline benchmark; the next representative Turin run will populate the new
durable measurements and replace estimates in the Stage 0 review with direct
phase and lock-wait evidence.
