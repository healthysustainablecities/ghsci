"""Shared, test-internal support helpers (not part of the public test surface).

`stub_chain` provides a minimal loader chain + registry isolation + backend
seeding so orchestration-plumbing tests (runs, tasks, SSE, idempotency, resume)
exercise the real orchestrator without running the real (OSM) loader chain. This
keeps those tests fast and **agnostic to which sources are mandatory** — adding a
mandatory source never touches them.
"""
