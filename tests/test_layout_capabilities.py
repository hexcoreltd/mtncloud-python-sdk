"""Layout detail regressions matching MTN's instance-type detail envelope."""

from typing import Any
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from mtn_cloud import ClientSettings, MtnCloudClient
from mtn_cloud.models import InstanceTypeLayout, LayoutProvisionType
from mtn_cloud.modern_exceptions import (
    AmbiguousLookupError,
    ForbiddenError,
    LookupNotFoundError,
    MtnCloudError,
)
from mtn_cloud.transport import HttpResponse


@pytest.fixture
def transport() -> Mock:
    return Mock()


@pytest.fixture
def client(transport: Mock) -> MtnCloudClient:
    return MtnCloudClient(
        settings=ClientSettings(_env_file=None, token="unit-test", max_retries=0),
        transport=transport,
    )


def envelope(layouts: Any) -> dict[str, Any]:
    return {"instanceType": {"id": 104, "instanceTypeLayouts": layouts}}


def test_layout_details_use_verified_instance_type_endpoint(
    client: MtnCloudClient, transport: Mock
) -> None:
    transport.request.return_value = HttpResponse(
        200,
        {},
        envelope(
            [
                {
                    "id": 327,
                    "name": "Example",
                    "instanceType": {"id": 104},
                    "provisionType": {
                        "code": "provider",
                        "hasSnapshots": True,
                        "hasMemorySnapshots": False,
                    },
                    "creatable": True,
                }
            ]
        ),
    )
    layout = client.instance_types.get_layout(327, instance_type_id=104)
    assert layout.provision_type is not None
    assert layout.provision_type.has_snapshots is True
    assert layout.provision_type.has_memory_snapshots is False
    assert layout.instance_type is not None and layout.instance_type.id == 104
    assert layout.creatable is True
    transport.request.assert_called_once()
    assert transport.request.call_args.args == ("GET", "/instance-types/104")


def test_missing_capabilities_are_unknown_even_with_default_provider() -> None:
    layout = InstanceTypeLayout(id=327, name="Example")
    assert layout.provision_type is None
    assert LayoutProvisionType(code="openstack").has_snapshots is None


@pytest.mark.parametrize("field", ["hasSnapshots", "hasMemorySnapshots"])
@pytest.mark.parametrize("value", ["true", "false", 1, 0, [], {}])
def test_capabilities_require_explicit_booleans(field: str, value: Any) -> None:
    with pytest.raises(ValidationError):
        LayoutProvisionType.model_validate({field: value})


@pytest.mark.parametrize("value", [0, -1, True, "327", 1.5, None])
def test_invalid_layout_id_never_sends_request(
    client: MtnCloudClient, transport: Mock, value: Any
) -> None:
    with pytest.raises(ValueError):
        client.instance_types.get_layout(value, instance_type_id=104)
    transport.request.assert_not_called()


@pytest.mark.parametrize("value", [0, -1, True, "104", 1.5, None])
def test_invalid_parent_id_never_sends_request(
    client: MtnCloudClient, transport: Mock, value: Any
) -> None:
    with pytest.raises(ValueError):
        client.instance_types.get_layout(327, instance_type_id=value)
    transport.request.assert_not_called()


@pytest.mark.parametrize(
    "body",
    [
        None,
        {},
        {"success": False},
        {"instanceType": []},
        {"instanceType": {"id": True, "instanceTypeLayouts": []}},
        {"instanceType": {"id": "104", "instanceTypeLayouts": []}},
        {"instanceType": {"id": 105, "instanceTypeLayouts": []}},
        {"instanceType": {"id": 104}},
        envelope(None),
        envelope([None]),
        envelope([{"id": True}]),
        envelope([{"id": "327"}]),
        envelope([{"id": 0}]),
        envelope([{"id": 327}]),
        envelope([{"id": 327, "name": "bad", "provisionType": {"hasSnapshots": "true"}}]),
    ],
)
def test_invalid_detail_is_wrapped_with_operation_context(
    client: MtnCloudClient, transport: Mock, body: Any
) -> None:
    transport.request.return_value = HttpResponse(200, {}, body)
    with pytest.raises(MtnCloudError) as raised:
        client.instance_types.get_layout(327, instance_type_id=104)
    assert raised.value.method == "GET"
    assert raised.value.path == "/instance-types/104"


@pytest.mark.parametrize("parent", [None, {"id": 105}, {"id": True}, {"id": "104"}])
def test_explicit_parent_binding_fails_closed(
    client: MtnCloudClient, transport: Mock, parent: Any
) -> None:
    transport.request.return_value = HttpResponse(
        200, {}, envelope([{"id": 327, "name": "Example", "instanceType": parent}])
    )
    with pytest.raises(MtnCloudError):
        client.instance_types.get_layout(327, instance_type_id=104)


@pytest.mark.parametrize("layouts", [[], [{"id": 328, "name": "other"}]])
def test_missing_layout_raises_lookup_error(
    client: MtnCloudClient, transport: Mock, layouts: Any
) -> None:
    transport.request.return_value = HttpResponse(200, {}, envelope(layouts))
    with pytest.raises(LookupNotFoundError):
        client.instance_types.get_layout(327, instance_type_id=104)


def test_duplicate_layout_ids_raise_ambiguity(client: MtnCloudClient, transport: Mock) -> None:
    transport.request.return_value = HttpResponse(200, {}, envelope([{"id": 327}, {"id": 327}]))
    with pytest.raises(AmbiguousLookupError):
        client.instance_types.get_layout(327, instance_type_id=104)


def test_permission_errors_keep_request_id(client: MtnCloudClient, transport: Mock) -> None:
    transport.request.return_value = HttpResponse(403, {}, {}, request_id="layout-denied")
    with pytest.raises(ForbiddenError) as raised:
        client.instance_types.get_layout(327, instance_type_id=104)
    assert raised.value.request_id == "layout-denied"
