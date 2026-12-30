"""Offline checks for the fixed-rate workload pilot."""

from unittest.mock import Mock

import pytest
import requests

from tools import benchmark_accounts as bench


@pytest.mark.parametrize(
    "origin",
    [
        "http://lab.invalid",
        "https://token@lab.invalid",
        "https://lab.invalid/x",
        "https://lab.invalid/?secret=1",
    ],
)
def test_rejects_non_origin_or_plaintext_targets(origin):
    with pytest.raises(ValueError):
        bench.accounts_url(origin)


def test_checks_dataset_and_counts_only_successful_latencies(monkeypatch):
    from requests import Response

    session = Mock()
    responses = []
    for status, body in [
        (200, b'{"success":true,"data":[{}]}'),
        (200, b'{"success":true,"data":[]}'),
        (429, b"private"),
        (200, b"private"),
    ]:
        response = Response()
        response.status_code = status
        response._content = body
        response._content_consumed = True
        responses.append(response)
    session.get.side_effect = [*responses, requests.Timeout("private")]
    ticks = iter([0, 0, 0.05, 1, 1.1, 2, 2.1, 3, 3.1, 4, 4.1, 4.1])
    monkeypatch.setattr(bench.time, "perf_counter", lambda: next(ticks))
    monkeypatch.setattr(bench.time, "sleep", lambda delay: None)
    url = bench.accounts_url("https://lab.invalid/")
    result = bench.trial(session, url, 5)
    session.get.assert_called_with(
        "https://lab.invalid/api/v1/accounts", timeout=(3, 5), allow_redirects=False
    )
    assert result["outcomes"] == {
        "ok": 1,
        "unexpected_dataset": 1,
        "http_429": 1,
        "invalid_json": 1,
        "Timeout": 1,
    }
    assert result["successful_latency_ms"] == {"p50": 50, "p95": 50, "p99": 50}
    assert result["requests"] == 5
    assert "private" not in str(result)


@pytest.mark.parametrize("ok", [True, False])
def test_runs_fixed_phases_and_exits_on_failed_warmup(ok, monkeypatch, capsys):
    calls = []

    def phase(session, url, count):
        assert session.headers["Authorization"] == "Bearer private-example"
        assert not session.trust_env
        assert url == "https://lab.invalid/api/v1/accounts"
        calls.append(count)
        return {"outcomes": {"ok" if ok else "http_401": count}}

    monkeypatch.setenv("NEOBANK_BENCHMARK_TOKEN", "private-example")
    monkeypatch.setattr(bench.sys, "argv", ["pilot", "https://lab.invalid"])
    monkeypatch.setattr(bench, "trial", phase)
    monkeypatch.setattr(bench.time, "sleep", lambda delay: None)
    assert bench.main() == (0 if ok else 1)
    assert calls == ([10, 60, 60, 60] if ok else [10])
    output = capsys.readouterr().out
    assert "private-example" not in output
    assert output.count("neobank.accounts-pilot/v1") == len(calls)
