"""Backup cleanup contracts with synthetic responses and no live mutations."""

from typing import Any
from unittest.mock import Mock

import pytest
from requests.exceptions import ConnectionError, Timeout

from mtn_cloud import ClientSettings, MtnCloudClient
from mtn_cloud.modern_exceptions import (
    AuthenticationError,
    ConflictError,
    ForbiddenError,
    MtnCloudError,
    NotFoundError,
    RateLimitError,
    ServerError,
    TransportError,
    ValidationError,
)
from mtn_cloud.transport import HttpResponse


@pytest.fixture
def transport() -> Mock:
    return Mock()


@pytest.fixture
def sleeper() -> Mock:
    return Mock()


@pytest.fixture
def client(transport: Mock, sleeper: Mock) -> MtnCloudClient:
    return MtnCloudClient(
        settings=ClientSettings(_env_file=None, token="unit-test", max_retries=3),
        transport=transport,
        sleeper=sleeper,
    )


@pytest.fixture(params=["result", "job"])
def kind(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def result_response() -> HttpResponse:
    return HttpResponse(200, {}, {"result": {"id": 77, "backup": {"id": 7}}})


def queue_response(transport: Mock, kind: str, response: Any) -> None:
    transport.request.side_effect = (
        [result_response(), response] if kind == "result" else [response]
    )


def delete(client: MtnCloudClient, kind: str) -> bool:
    if kind == "result":
        return client.backups.delete_result(77, backup_id=7)
    return client.backups.delete_job(9)


def delete_path(kind: str) -> str:
    return "/backups/results/77" if kind == "result" else "/backups/jobs/9"


@pytest.mark.parametrize(
    "parent", [{"backupId": 7}, {"backup": {"id": 7}}, {"backupId": 7, "backup": {"id": 7}}]
)
def test_delete_result_checks_source_before_single_write(
    client: MtnCloudClient, transport: Mock, parent: dict[str, Any]
) -> None:
    transport.request.side_effect = [
        HttpResponse(200, {}, {"result": {"id": 77, **parent}}),
        HttpResponse(200, {}, {"success": True}),
    ]

    assert client.backups.delete_result(77, backup_id=7) is True

    assert [call.args for call in transport.request.call_args_list] == [
        ("GET", "/backups/results/77"),
        ("DELETE", "/backups/results/77"),
    ]
    # Neither endpoint documents query options or a request body. The backup
    # identity is checked locally, never invented as a DELETE query parameter.
    for call in transport.request.call_args_list:
        assert call.kwargs["params"] is None
        assert call.kwargs["json"] is None


@pytest.mark.parametrize(
    "parent",
    [
        {},
        {"backup": None},
        {"backupId": None},
        {"backupId": 8},
        {"backup": {"id": 8}},
        {"backup": {}},
        {"backupId": 7, "backup": {"id": 8}},
        {"backupId": 8, "backup": {"id": 7}},
        {"backupId": True},
        {"backupId": "7"},
        {"backup": {"id": 0}},
    ],
)
def test_delete_result_refuses_missing_malformed_or_mismatched_source(
    client: MtnCloudClient, transport: Mock, parent: dict[str, Any]
) -> None:
    transport.request.return_value = HttpResponse(200, {}, {"result": {"id": 77, **parent}})

    with pytest.raises(MtnCloudError) as raised:
        client.backups.delete_result(77, backup_id=7)

    assert raised.value.method == "GET"
    assert raised.value.path == "/backups/results/77"
    transport.request.assert_called_once()
    assert transport.request.call_args.args == ("GET", "/backups/results/77")


@pytest.mark.parametrize(
    "body",
    [
        None,
        {},
        {"result": None},
        {"result": {"id": 78, "backupId": 7}},
        {"result": {"id": "77", "backupId": 7}},
        {"result": {"id": True, "backupId": 7}},
        {"success": False, "result": {"id": 77, "backupId": 7}},
    ],
)
def test_delete_result_refuses_invalid_detail_without_write(
    client: MtnCloudClient, transport: Mock, body: Any
) -> None:
    transport.request.return_value = HttpResponse(200, {}, body)
    with pytest.raises(MtnCloudError):
        client.backups.delete_result(77, backup_id=7)
    transport.request.assert_called_once()
    assert transport.request.call_args.args[0] == "GET"


@pytest.mark.parametrize("field", ["result_id", "backup_id", "job_id"])
@pytest.mark.parametrize("value", [0, -1, True, False, "7", 7.0, None])
def test_cleanup_ids_are_positive_integers_before_any_request(
    client: MtnCloudClient, transport: Mock, field: str, value: Any
) -> None:
    with pytest.raises(ValueError, match=field):
        if field == "job_id":
            client.backups.delete_job(value)
        elif field == "result_id":
            client.backups.delete_result(value, backup_id=7)
        else:
            client.backups.delete_result(77, backup_id=value)
    transport.request.assert_not_called()


def test_delete_result_requires_explicit_keyword_source(
    client: MtnCloudClient, transport: Mock
) -> None:
    with pytest.raises(TypeError):
        client.backups.delete_result(77)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        client.backups.delete_result(77, 7)  # type: ignore[misc]
    transport.request.assert_not_called()


def test_delete_job_targets_only_job_without_inferred_cascade(
    client: MtnCloudClient, transport: Mock
) -> None:
    transport.request.return_value = HttpResponse(200, {}, {"success": True})

    assert client.backups.delete_job(9) is True

    transport.request.assert_called_once()
    assert transport.request.call_args.args == ("DELETE", "/backups/jobs/9")
    assert transport.request.call_args.kwargs["params"] is None
    assert transport.request.call_args.kwargs["json"] is None


@pytest.mark.parametrize(
    "body",
    [None, {}, [], "true", True, {"success": None}, {"success": 1}, {"success": "true"}],
)
def test_cleanup_rejects_malformed_acknowledgement_without_retry(
    client: MtnCloudClient, transport: Mock, sleeper: Mock, kind: str, body: Any
) -> None:
    queue_response(transport, kind, HttpResponse(200, {}, body))
    with pytest.raises(MtnCloudError, match="expected explicit success") as raised:
        delete(client, kind)
    assert raised.value.method == "DELETE"
    assert raised.value.path == delete_path(kind)
    assert [call.args[0] for call in transport.request.call_args_list].count("DELETE") == 1
    sleeper.assert_not_called()


def test_cleanup_rejects_failed_acknowledgement_without_exposing_provider_values(
    client: MtnCloudClient, transport: Mock, sleeper: Mock, kind: str
) -> None:
    queue_response(
        transport,
        kind,
        HttpResponse(200, {}, {"success": False, "errors": {"detail": "unit-secret"}}),
    )
    with pytest.raises(MtnCloudError, match="rejected") as raised:
        delete(client, kind)
    assert "unit-secret" not in str(raised.value)
    assert raised.value.method == "DELETE"
    assert raised.value.path == delete_path(kind)
    assert [call.args[0] for call in transport.request.call_args_list].count("DELETE") == 1
    sleeper.assert_not_called()


@pytest.mark.parametrize(
    "status,error",
    [
        (400, ValidationError),
        (401, AuthenticationError),
        (403, ForbiddenError),
        (404, NotFoundError),
        (409, ConflictError),
        (429, RateLimitError),
        (500, ServerError),
        (503, ServerError),
    ],
)
def test_cleanup_http_errors_keep_request_context_without_retry(
    client: MtnCloudClient,
    transport: Mock,
    sleeper: Mock,
    kind: str,
    status: int,
    error: type[MtnCloudError],
) -> None:
    body = {"message": "cleanup refused"}
    queue_response(transport, kind, HttpResponse(status, {}, body, request_id="req-cleanup"))
    with pytest.raises(error) as raised:
        delete(client, kind)

    assert raised.value.status_code == status
    assert raised.value.request_id == "req-cleanup"
    assert raised.value.response == body
    assert raised.value.method == "DELETE"
    assert raised.value.path == delete_path(kind)
    assert raised.value.attempts == 1
    assert [call.args[0] for call in transport.request.call_args_list].count("DELETE") == 1
    sleeper.assert_not_called()


@pytest.mark.parametrize("error", [Timeout, ConnectionError])
def test_cleanup_transport_failures_are_not_retried(
    client: MtnCloudClient,
    transport: Mock,
    sleeper: Mock,
    kind: str,
    error: type[Exception],
) -> None:
    queue_response(transport, kind, error("unit-secret"))
    with pytest.raises(TransportError) as raised:
        delete(client, kind)
    assert "unit-secret" not in str(raised.value)
    assert isinstance(raised.value.__cause__, error)
    assert raised.value.method == "DELETE"
    assert raised.value.path == delete_path(kind)
    assert raised.value.attempts == 1
    assert [call.args[0] for call in transport.request.call_args_list].count("DELETE") == 1
    sleeper.assert_not_called()


@pytest.mark.parametrize("status,error", [(403, ForbiddenError), (404, NotFoundError)])
def test_delete_result_preflight_error_preserves_request_id_and_prevents_write(
    client: MtnCloudClient, transport: Mock, status: int, error: type[MtnCloudError]
) -> None:
    transport.request.return_value = HttpResponse(
        status, {}, {"message": "cannot inspect result"}, request_id="req-preflight"
    )
    with pytest.raises(error) as raised:
        client.backups.delete_result(77, backup_id=7)
    assert raised.value.request_id == "req-preflight"
    assert raised.value.method == "GET"
    assert raised.value.path == "/backups/results/77"
    transport.request.assert_called_once()


def test_delete_result_preflight_can_retry_reads_without_repeating_mutation(
    client: MtnCloudClient, transport: Mock, sleeper: Mock
) -> None:
    transport.request.side_effect = [
        HttpResponse(503, {}, {}),
        result_response(),
        HttpResponse(200, {}, {"success": True}),
    ]
    assert client.backups.delete_result(77, backup_id=7) is True
    assert [call.args for call in transport.request.call_args_list] == [
        ("GET", "/backups/results/77"),
        ("GET", "/backups/results/77"),
        ("DELETE", "/backups/results/77"),
    ]
    sleeper.assert_called_once()
