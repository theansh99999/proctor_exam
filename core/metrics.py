"""
core/metrics.py
---------------
Request metrics without adding a dependency.

The audit's complaint was concrete: you could not answer "which endpoint got
slower after the deploy", "how many 500s in the last hour", or "what was the
exception", and on Render free there is no shell to grep.

This module keeps a bounded in-process registry of

- request counts by (method, route template, status class)
- a latency histogram per route (fixed buckets, so memory cannot grow)
- in-flight requests
- database errors and slow queries

and renders it in the Prometheus text format at /metrics. It is deliberately
per process: the numbers are for one instance, which is what the deployment is.
A multi-instance deployment should scrape every instance (Prometheus does that
by design) or move to the OTel collector.
"""
import threading
import time
from collections import defaultdict

_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)

_lock = threading.Lock()
_requests = defaultdict(int)              # (method, route, status) -> count
_duration_buckets = defaultdict(lambda: [0] * (len(_BUCKETS) + 1))  # route -> bucket counts
_duration_sum = defaultdict(float)
_duration_count = defaultdict(int)
_in_flight = 0
_db_errors = 0
_slow_queries = 0
_slow_query_log = []


def _route_label(request) -> str:
    """Use the matched route template, not the raw path: /exam/42 and /exam/43 are one series."""
    route = request.scope.get("route")
    path = getattr(route, "path", None) or request.url.path
    return path


def observe_request(method: str, route: str, status_code: int, duration_seconds: float) -> None:
    global _in_flight
    with _lock:
        _requests[(method, route, f"{status_code // 100}xx")] += 1
        buckets = _duration_buckets[route]
        for index, bound in enumerate(_BUCKETS):
            if duration_seconds <= bound:
                buckets[index] += 1
                break
        else:
            buckets[-1] += 1
        _duration_sum[route] += duration_seconds
        _duration_count[route] += 1


def inc_in_flight(delta: int) -> None:
    global _in_flight
    with _lock:
        _in_flight = max(0, _in_flight + delta)


def record_db_error() -> None:
    global _db_errors
    with _lock:
        _db_errors += 1


def record_slow_query(statement: str, duration_ms: float) -> None:
    global _slow_queries
    with _lock:
        _slow_queries += 1
        _slow_query_log.append((round(duration_ms, 1), " ".join(statement.split())[:300]))
        del _slow_query_log[:-50]  # keep the last 50


def snapshot() -> dict:
    with _lock:
        return {
            "requests": dict(_requests),
            "duration_buckets": {k: list(v) for k, v in _duration_buckets.items()},
            "duration_sum": dict(_duration_sum),
            "duration_count": dict(_duration_count),
            "in_flight": _in_flight,
            "db_errors": _db_errors,
            "slow_queries": _slow_queries,
            "slow_query_log": list(_slow_query_log),
        }


def reset() -> None:
    """Tests only."""
    with _lock:
        _requests.clear()
        _duration_buckets.clear()
        _duration_sum.clear()
        _duration_count.clear()
        _slow_query_log.clear()
        globals()["_in_flight"] = 0
        globals()["_db_errors"] = 0
        globals()["_slow_queries"] = 0


def render_prometheus() -> str:
    data = snapshot()
    lines = [
        "# HELP examproctor_requests_total HTTP requests by route and status class.",
        "# TYPE examproctor_requests_total counter",
    ]
    for (method, route, status_class), count in sorted(data["requests"].items()):
        lines.append(
            f'examproctor_requests_total{{method="{method}",route="{route}",status="{status_class}"}} {count}'
        )

    lines += [
        "# HELP examproctor_request_duration_seconds Request latency by route.",
        "# TYPE examproctor_request_duration_seconds histogram",
    ]
    for route, buckets in sorted(data["duration_buckets"].items()):
        cumulative = 0
        for index, bound in enumerate(_BUCKETS):
            cumulative += buckets[index]
            lines.append(
                f'examproctor_request_duration_seconds_bucket{{route="{route}",le="{bound}"}} {cumulative}'
            )
        cumulative += buckets[-1]
        lines.append(f'examproctor_request_duration_seconds_bucket{{route="{route}",le="+Inf"}} {cumulative}')
        lines.append(f'examproctor_request_duration_seconds_sum{{route="{route}"}} {data["duration_sum"][route]:.6f}')
        lines.append(f'examproctor_request_duration_seconds_count{{route="{route}"}} {data["duration_count"][route]}')

    lines += [
        "# HELP examproctor_requests_in_flight Requests currently being served.",
        "# TYPE examproctor_requests_in_flight gauge",
        f"examproctor_requests_in_flight {data['in_flight']}",
        "# HELP examproctor_db_errors_total Database errors seen by the session layer.",
        "# TYPE examproctor_db_errors_total counter",
        f"examproctor_db_errors_total {data['db_errors']}",
        "# HELP examproctor_slow_queries_total Statements slower than the threshold.",
        "# TYPE examproctor_slow_queries_total counter",
        f"examproctor_slow_queries_total {data['slow_queries']}",
    ]
    return "\n".join(lines) + "\n"
