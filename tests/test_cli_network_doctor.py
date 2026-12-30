"""Exercise network diagnostics through the CLI and a GET-only transport."""

import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from mtn_cloud import MtnCloudClient
from mtn_cloud.cli import main
from mtn_cloud.transport import HttpResponse


@pytest.fixture
def responses() -> dict[str, HttpResponse]:
    def ok(key: str, value: Any) -> HttpResponse:
        return HttpResponse(200, {}, {key: value})

    return {
        "/instances": ok("instances", [{"id": 1, "name": "api"}]),
        "/instances/1": ok(
            "instance",
            {
                "id": 1,
                "name": "api",
                "status": "provisioning",
                "externalIp": "192.0.2.1",
                "config": {"password": "private-example"},
                "interfaces": [{"network": {"id": 4}}, {"networkId": "network-4"}, {}],
            },
        ),
        "/networks/4/subnets": ok(
            "subnets",
            [
                {"id": 5, "network": {"id": 4}},
                {"id": 6},
                {"id": 7, "network": {"id": 77}},
            ],
        ),
        "/networks/routers": ok(
            "networkRouters",
            [
                {"id": 2, "interfaces": [{"network": {"id": 4}}]},
                {"id": 8, "interfaces": [{"network": {"id": 4}}]},
                {"id": 9, "interfaces": [{"network": {"id": 77}}]},
                {"id": 10},
            ],
        ),
        "/networks/routers/2": ok(
            "networkRouter",
            {
                "id": 2,
                "externalNetwork": {"id": 8},
                "interfaces": [{"network": {"id": 4}}],
            },
        ),
        "/security-groups/3": ok(
            "securityGroup",
            {
                "id": 3,
                "rules": [{"id": 10, "direction": "egress", "source": "private-example"}],
            },
        ),
    }


@pytest.fixture
def transport(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, responses: dict[str, HttpResponse]
) -> Mock:
    monkeypatch.chdir(tmp_path)
    for key in list(os.environ):
        if key.startswith("MTN_CLOUD_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("MTN_CLOUD_TOKEN", "unit-test")

    def request(method: str, path: str, **kwargs: Any) -> HttpResponse:
        assert method == "GET" and kwargs["json"] is None
        return responses[path]

    return Mock(request=Mock(side_effect=request))


def run(transport: Mock, *args: str) -> int:
    return main(
        ["networks", "doctor", *args],
        client_factory=lambda settings: MtnCloudClient(settings=settings, transport=transport),
    )


@pytest.mark.parametrize(("candidate", "comparison"), [("7", "mismatch"), ("8", "match")])
def test_reports_observed_topology_and_operator_selection(transport, capsys, candidate, comparison):
    assert (
        run(
            transport,
            "api",
            "--router-id",
            "2",
            "--candidate-external-network-id",
            candidate,
            "--security-group-id",
            "3",
        )
        == 0
    )
    captured = capsys.readouterr()
    assert (
        captured.err == ""
        and "private-example" not in captured.out
        and "192.0.2.1" not in captured.out
    )
    doc = json.loads(captured.out)
    assert doc["schema"] == "mtncloud.network-doctor/v1"
    assert doc["external_ip_reported"] is True
    assert doc["interface_network_ids"] == [4, 4, None]
    assert doc["networks"] == [
        {"network_id": 4, "parent_confirmed_subnet_ids": [5], "unconfirmed_parent_subnet_ids": [6]}
    ]
    assert doc["router_interface_network_ids"] == doc["shared_network_ids"] == [4]
    assert doc["gateway_comparison"] == comparison
    assert doc["reported_ingress"] == "absent"
    assert ("candidate_external_network_differs_from_router_gateway" in doc["warnings"]) == (
        comparison == "mismatch"
    )
    assert "selected_security_group_reports_no_ingress" in doc["warnings"]
    assert doc["effective_ingress"] == doc["floating_ip_association"] == "unknown"
    assert doc["reachability"] == "untested"
    assert transport.request.call_count == 5


@pytest.mark.parametrize(
    ("group_fields", "ingress"),
    [
        ({}, "unknown"),
        ({"rules": []}, "absent"),
        ({"rules": [{"id": 5}]}, "unknown"),
        ({"rules": [{"id": 5, "direction": "ingress", "enabled": False}]}, "present"),
    ],
)
def test_sparse_detail_and_reported_rules(transport, responses, capsys, group_fields, ingress):
    responses["/instances/1"] = HttpResponse(200, {}, {"instance": {"id": 1}})
    responses["/security-groups/3"] = HttpResponse(
        200, {}, {"securityGroup": {"id": 3, **group_fields}}
    )
    responses["/networks/routers/2"] = HttpResponse(200, {}, {"networkRouter": {"id": 2}})
    assert (
        run(
            transport,
            "1",
            "--security-group-id",
            "3",
            "--router-id",
            "2",
            "--candidate-external-network-id",
            "7",
        )
        == 0
    )
    doc = json.loads(capsys.readouterr().out)
    assert doc["interface_network_ids"] is doc["router_interface_network_ids"] is None
    assert doc["external_ip_reported"] is doc["router_external_network_id"] is None
    assert doc["gateway_comparison"] == "unknown"
    assert doc["reported_ingress"] == ingress


@pytest.mark.parametrize(
    ("path", "response", "code"),
    [
        (
            "/instances",
            HttpResponse(
                200, {}, {"instances": [{"id": 1, "name": "api"}, {"id": 2, "name": "api"}]}
            ),
            5,
        ),
        ("/instances/1", HttpResponse(404, {}, {"msg": "private-example"}), 4),
        ("/networks/4/subnets", HttpResponse(200, {}, {"success": False, "subnets": []}), 7),
        (
            "/security-groups/3",
            HttpResponse(403, {}, {"msg": "private-example"}, request_id="req-safe"),
            6,
        ),
        ("/security-groups/3", HttpResponse(200, {}, {"securityGroup": {"id": 4}}), 7),
        ("/instances/1", HttpResponse(200, {}, {"instance": {"id": 2}}), 7),
        ("/networks/routers/2", HttpResponse(200, {}, {"networkRouter": {"id": 1}}), 7),
    ],
)
def test_errors_leave_stdout_empty_and_retain_metadata(
    transport, responses, capsys, path, response, code
):
    responses[path] = response
    assert run(transport, "api", "--router-id", "2", "--security-group-id", "3") == code
    captured = capsys.readouterr()
    assert captured.out == "" and "private-example" not in captured.err
    error = json.loads(captured.err)["error"]
    if code == 6:
        assert (error["type"], error["request_id"], error["path"]) == (
            "ForbiddenError",
            "req-safe",
            path,
        )


@pytest.mark.parametrize(
    "args",
    [["0"], ["   "], ["1", "--candidate-external-network-id", "7"], ["1", "--router-id", "-1"]],
)
def test_invalid_selections_fail_before_discovery(transport, args):
    assert run(transport, *args) == 2
    transport.request.assert_not_called()


def test_table_output(transport, capsys):
    assert run(transport, "1", "-o", "table") == 0
    captured = capsys.readouterr()
    assert "reachability" in captured.out and "untested" in captured.out
    assert "private-example" not in captured.out


def test_discovers_candidates_sharing_instance_network_without_guessing_gateway(
    transport, responses, capsys
):
    responses["/instances/1"].body["instance"].update(site={"id": 13}, cloud={"id": 14})
    assert run(transport, "1") == 0
    doc = json.loads(capsys.readouterr().out)
    assert (doc["instance_group_id"], doc["instance_zone_id"]) == (13, 14)
    assert doc["router_ids_reporting_shared_network"] == [2, 8]
    assert doc["selected_router_id"] is doc["router_external_network_id"] is None
    assert doc["gateway_comparison"] == "unknown"
    params = transport.request.call_args.kwargs["params"]
    assert params["siteId"] == 13 and params["zoneId"] == 14
