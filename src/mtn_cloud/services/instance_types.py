"""Modern service for MTN Cloud instance types and layouts."""

from typing import Any

from pydantic import ValidationError as ModelValidationError

from mtn_cloud.models.instance_type import InstanceType, InstanceTypeLayout
from mtn_cloud.modern_exceptions import (
    AmbiguousLookupError,
    LookupNotFoundError,
    MtnCloudError,
    NotFoundError,
)
from mtn_cloud.services.base import Page, Service


class InstanceTypesService(Service[InstanceType]):
    """Discover operating-system and application templates."""

    path = "/instance-types"
    item_key = "instanceType"
    list_key = "instanceTypes"
    model = InstanceType

    def list_page(
        self,
        *,
        limit: int | None = None,
        offset: int = 0,
        name: str | None = None,
        code: str | None = None,
        category: str | None = None,
        featured: bool | None = None,
    ) -> Page[InstanceType]:
        params: dict[str, Any] = {
            "max": limit,
            "offset": offset,
            "name": name,
            "code": code,
            "category": category,
            "featured": featured,
        }
        return self._list_page(
            params={key: value for key, value in params.items() if value is not None}
        )

    def list(self, **kwargs: Any) -> list[InstanceType]:
        return self.list_page(**kwargs).items

    def get(self, instance_type_id: int) -> InstanceType:
        return self._get(instance_type_id)

    def get_by_code(self, code: str) -> InstanceType:
        matches = [item for item in self.list_all(code=code) if item.code == code]
        if not matches:
            raise NotFoundError(f"Instance type with code '{code}' not found")
        if len(matches) > 1:
            raise AmbiguousLookupError(f"Instance type code '{code}' is ambiguous")
        return matches[0]

    def get_by_name(self, name: str) -> InstanceType:
        return self._get_by_name("Instance type", name)

    def get_layout(self, layout_id: int, *, instance_type_id: int) -> InstanceTypeLayout:
        """Read one layout from its instance type's verified detail endpoint.

        MTN returns provision-type capabilities here; the upstream library
        layout-detail endpoint returned 404 during live checks. Both the outer
        instance type and the layout's parent reference must explicitly match.
        """
        for name, value in (("layout_id", layout_id), ("instance_type_id", instance_type_id)):
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        path = f"/instance-types/{instance_type_id}"
        body = self._core.request("GET", path)
        if (
            not isinstance(body, dict)
            or body.get("success") is False
            or not isinstance(body.get("instanceType"), dict)
        ):
            raise MtnCloudError("Invalid layout detail response", method="GET", path=path)
        parent = body["instanceType"]
        if type(parent.get("id")) is not int or parent["id"] != instance_type_id:
            raise MtnCloudError(
                "Instance type detail returned a different or invalid ID", method="GET", path=path
            )
        layouts = parent.get("instanceTypeLayouts")
        if not isinstance(layouts, list) or any(
            not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0
            for item in layouts
        ):
            raise MtnCloudError("Invalid layout collection data", method="GET", path=path)
        matches = [item for item in layouts if item["id"] == layout_id]
        if not matches:
            raise LookupNotFoundError(
                "Layout not found in the requested instance type", method="GET", path=path
            )
        if len(matches) > 1:
            raise AmbiguousLookupError("Layout ID is ambiguous in the requested instance type")
        try:
            layout = InstanceTypeLayout.model_validate(matches[0])
        except ModelValidationError as exc:
            raise MtnCloudError("Invalid layout detail data", method="GET", path=path) from exc
        if layout.instance_type is None or layout.instance_type.id != instance_type_id:
            raise MtnCloudError(
                "Layout does not explicitly reference the requested instance type",
                method="GET",
                path=path,
            )
        return layout
