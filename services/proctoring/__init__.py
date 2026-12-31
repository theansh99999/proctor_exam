"""
services/proctoring
-------------------
The proctoring service: event ingest, live monitoring and the proctoring-owned
tables.

It runs embedded in the main application today (mounted at /proctoring) and can
be deployed as its own process without code changes: set PROCTORING_MODE=remote
and PROCTORING_BASE_URL in the main application, and run
`services.proctoring.main:app` wherever the service should live.

The package deliberately holds no imports at module scope so that importing a
submodule never pulls FastAPI, the database or the bus.
"""
