# Proctoring service

The proctoring part of ExamProctor, packaged so it can be scaled and deployed on
its own without touching the rest of the application.

## What it owns

| Piece | Where |
| --- | --- |
| Ingest, live monitoring, teacher sockets | `services/proctoring/app.py` |
| Live event fan-out across instances | `services/proctoring/bus.py` |
| Teacher socket handshake and delivery | `services/proctoring/hub.py` |
| Its own tables (`proctoring_sessions`, `proctoring_events`) | `services/proctoring/models.py`, `store.py` |
| How the main app reaches it | `services/proctoring/client.py` |

## Contract

```
POST /events            ingest one proctoring event        (candidate auth)
WS   /ws/{teacher_id}   live monitor stream                 (teacher auth)
GET  /live/{exam_id}    live monitoring snapshot            (examiner auth)
GET  /health            liveness and bus state
```

The main application uses only these. It never reads `proctoring_events` or
`proctoring_sessions` directly.

## Modes

`PROCTORING_MODE=embedded` (default): the service is mounted inside the main app
at `PROCTORING_MOUNT_PATH` (`/proctoring`). One process, no extra deployment,
identical behaviour to before the split.

`PROCTORING_MODE=remote`: the main app stops mounting the service and calls
`PROCTORING_BASE_URL` over HTTP instead, forwarding the caller's bearer token.
Run the service with:

```
uvicorn services.proctoring.main:app --host 0.0.0.0 --port 10001
```

or build the image from the repository root:

```
docker build -f services/proctoring/Dockerfile -t examproctor-proctoring .
docker run -p 10001:10001 --env-file .env examproctor-proctoring
```

## Why it can run more than once

Live events used to be delivered from an in-process dict of WebSockets, so with
two instances a teacher only saw the students on their own instance. Every event
now goes on the bus:

- `PROCTORING_BUS_BACKEND=memory` (also forced during tests): in-process, same
  behaviour as before.
- `auto` (default): Redis pub/sub when `REDIS_URL` is set and reachable.
- `redis`: Redis pub/sub, falling back to in-process when the broker is down.

With Redis, each instance delivers to its own sockets and Redis carries the
event between them, which is what makes horizontal scaling correct.

## Migration state

`proctoring_events` and `proctoring_sessions` are created by
`migrations/migrate_phase12_proctoring_service.py` (additive, reversible).

The core ingest pipeline still writes `cheat_flags` and `exam_sessions`, and the
service mirrors each ingest into its own tables. The live view refreshes
candidate snapshots from the core candidate engine on each read, so every
candidate appears even before their first event. Historical events stay in
`cheat_flags` until the cutover, when they are backfilled once and the mirroring
direction reverses. Nothing is deleted at any point.
