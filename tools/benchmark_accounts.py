"""Single-client latency pilot for a disposable Neobank API deployment."""

import argparse
import json
import math
import os
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

import requests


def accounts_url(origin: str) -> str:
    parts = urlsplit(origin)
    if not (
        parts.scheme == "https"
        and parts.hostname
        and parts.username is None
        and parts.password is None
        and parts.path in ("", "/")
        and not parts.query
        and not parts.fragment
    ):
        raise ValueError("Use an HTTPS origin for the benchmark deployment")
    return f"{origin.rstrip('/')}/api/v1/accounts"


def sample(session: requests.Session, url: str) -> str:
    try:
        with session.get(url, timeout=(3, 5), allow_redirects=False) as response:
            if response.status_code != 200:
                return f"http_{response.status_code}"
            body = response.json()
            if (
                isinstance(body, dict)
                and body.get("success") is True
                and isinstance(body.get("data"), list)
                and len(body["data"]) == 1
                and isinstance(body["data"][0], dict)
            ):
                return "ok"
            return "unexpected_dataset"
    except requests.exceptions.JSONDecodeError:
        return "invalid_json"
    except requests.RequestException as exc:
        return type(exc).__name__


def trial(session: requests.Session, url: str, count: int) -> dict[str, Any]:
    started = datetime.now(timezone.utc).isoformat()
    start = time.perf_counter()
    latencies: list[float] = []
    outcomes: Counter[str] = Counter()
    for index in range(count):
        before = time.perf_counter()
        outcome = sample(session, url)
        latency = time.perf_counter() - before
        outcomes[outcome] += 1
        if outcome == "ok":
            latencies.append(latency * 1000)
        if index + 1 < count:
            time.sleep(max(0, 1 - latency))
    elapsed = time.perf_counter() - start
    latencies.sort()
    return {
        "started_utc": started,
        "requests": count,
        "duration_s": round(elapsed, 3),
        "successful_requests_per_second": round(len(latencies) / elapsed, 3),
        "outcomes": dict(outcomes),
        "successful_latency_ms": {
            f"p{p}": round(latencies[math.ceil(len(latencies) * p / 100) - 1], 2)
            if latencies
            else None
            for p in (50, 95, 99)
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin", help="HTTPS origin of the benchmark deployment")
    args = parser.parse_args()
    try:
        url = accounts_url(args.origin)
    except ValueError:
        parser.error("Expected an HTTPS origin with no credentials, query or path")
    token = os.getenv("NEOBANK_BENCHMARK_TOKEN")
    if not token:
        parser.error("Set NEOBANK_BENCHMARK_TOKEN for the synthetic user")
    with requests.Session() as session:
        # A dedicated bearer token is the only application credential for this pilot.
        session.trust_env = False
        session.headers["Authorization"] = f"Bearer {token}"
        for phase, count in (("warmup", 10), ("trial_1", 60), ("trial_2", 60), ("trial_3", 60)):
            result = trial(session, url, count)
            print(
                json.dumps({"schema": "neobank.accounts-pilot/v1", "phase": phase, **result}),
                flush=True,
            )
            if result["outcomes"].get("ok") != count:
                return 1
            if phase != "trial_3":
                time.sleep(1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
