"""Read-only evidence for diagnosing an instance's network path."""

from __future__ import annotations

from copy import copy
from typing import TYPE_CHECKING, Any

import typer

from mtn_cloud import MtnCloudClient
from mtn_cloud.cli import output
from mtn_cloud.cli.errors import AmbiguousNameError
from mtn_cloud.cli.registry import Column
from mtn_cloud.cli.scope import is_id
from mtn_cloud.models.instance import InstanceNetwork
from mtn_cloud.models.security_group import SecurityGroup
from mtn_cloud.modern_exceptions import AmbiguousLookupError, MtnCloudError

if TYPE_CHECKING:
    from mtn_cloud.cli.app import CliContext, CliState


def _positive_id(value: object) -> int | None:
    if isinstance(value, str) and is_id(value):
        value = int(value)
    return value if type(value) is int and value > 0 else None


def _network_id(value: object) -> int | None:
    return _positive_id(value.removeprefix("network-") if isinstance(value, str) else value)


def _interface_network(interface: InstanceNetwork) -> int | None:
    nested = _network_id((interface.network or {}).get("id"))
    direct = _network_id(interface.network_id)
    if nested is not None and direct is not None and nested != direct:
        raise MtnCloudError("Conflicting network references in instance detail")
    return nested or direct


def _reported_ingress(group: SecurityGroup) -> str:
    if "rules" not in group.model_fields_set:
        return "unknown"
    if any(rule.direction == "ingress" for rule in group.rules):
        return "present"
    if any(rule.direction is None for rule in group.rules):
        return "unknown"
    return "absent"


def _report(
    client: MtnCloudClient,
    target: str,
    router_id: int | None,
    candidate_external_network_id: int | None,
    security_group_id: int | None,
) -> dict[str, Any]:
    instance_id = int(target) if is_id(target) else client.instances.get_by_name(target).id
    instance = client.instances.get(instance_id)
    if instance.id != instance_id:
        raise MtnCloudError("Unexpected instance identity")

    network_ids = [_interface_network(interface) for interface in instance.interfaces]
    networks = []
    attached_ids = {n for n in network_ids if n is not None}
    for network_id in sorted(attached_ids):
        subnets = client.networks.list_subnets(network_id)
        networks.append(
            {
                "network_id": network_id,
                "parent_confirmed_subnet_ids": sorted(
                    {s.id for s in subnets if s.network_id == network_id}
                ),
                "unconfirmed_parent_subnet_ids": sorted(
                    {s.id for s in subnets if s.network_id is None}
                ),
            }
        )

    group_id = _positive_id((instance.group or {}).get("id"))
    zone_id = _positive_id((instance.cloud or {}).get("id"))
    candidate_router_ids = None
    if router_id is None and attached_ids:
        routers = client.routers.list_all(group_id=group_id, zone_id=zone_id)
        candidate_router_ids = sorted(
            router.id
            for router in routers
            if any(
                iface.network and iface.network.id in attached_ids for iface in router.interfaces
            )
        )

    gateway_id = None
    router_network_ids = None
    gateway_comparison = "unknown"
    warnings = []
    if router_id is not None:
        router = client.routers.get(router_id)
        if router.id != router_id:
            raise MtnCloudError("Unexpected router identity")
        if "interfaces" in router.model_fields_set:
            router_network_ids = [
                interface.network.id if interface.network else None
                for interface in router.interfaces
            ]
        gateway_id = router.external_network.id if router.external_network else None
        if gateway_id is not None and candidate_external_network_id is not None:
            gateway_comparison = (
                "match" if gateway_id == candidate_external_network_id else "mismatch"
            )
            if gateway_comparison == "mismatch":
                warnings.append("candidate_external_network_differs_from_router_gateway")

    ingress = "unknown"
    if security_group_id is not None:
        group = client.security_groups.get(security_group_id)
        if group.id != security_group_id:
            raise MtnCloudError("Unexpected security group identity")
        ingress = _reported_ingress(group)
        if ingress == "absent":
            warnings.append("selected_security_group_reports_no_ingress")

    return {
        "schema": "mtncloud.network-doctor/v1",
        "instance_id": instance.id,
        "instance_group_id": group_id,
        "instance_zone_id": zone_id,
        "external_ip_reported": True if instance.external_ip else None,
        "interface_network_ids": network_ids if "interfaces" in instance.model_fields_set else None,
        "networks": networks,
        "router_ids_reporting_shared_network": candidate_router_ids,
        "selected_router_id": router_id,
        "router_interface_network_ids": router_network_ids,
        "shared_network_ids": sorted(attached_ids.intersection(router_network_ids))
        if router_network_ids is not None and "interfaces" in instance.model_fields_set
        else None,
        "router_external_network_id": gateway_id,
        "candidate_external_network_id": candidate_external_network_id,
        "gateway_comparison": gateway_comparison,
        "selected_security_group_id": security_group_id,
        "reported_ingress": ingress,
        "effective_ingress": "unknown",
        "floating_ip_association": "unknown",
        "reachability": "untested",
        "warnings": warnings,
    }


def register_network_doctor(app: typer.Typer, state: CliState) -> None:
    @app.command("doctor")
    def doctor(
        ctx: typer.Context,
        instance: str = typer.Argument(..., help="Instance ID or unique exact name."),
        router_id: int | None = typer.Option(None, "--router-id", min=1, help="Router to inspect."),
        candidate_external_network_id: int | None = typer.Option(
            None,
            "--candidate-external-network-id",
            min=1,
            help="External network ID independently established for the candidate floating IP.",
        ),
        security_group_id: int | None = typer.Option(
            None, "--security-group-id", min=1, help="Inspect rules reported for this group."
        ),
        output_format: str | None = typer.Option(
            None, "-o", "--output", help="Output format: json or table."
        ),
    ) -> None:
        """Inspect reported network topology using GET requests."""
        from mtn_cloud.cli.app import _validate_format

        cli: CliContext = ctx.obj
        if output_format is not None:
            cli.fmt = _validate_format(output_format)
            state.fmt = cli.fmt
        instance = instance.strip()
        if not instance or (is_id(instance.removeprefix("-")) and int(instance) <= 0):
            raise typer.BadParameter(
                "Expected an instance name or positive ID", param_hint="INSTANCE"
            )
        if candidate_external_network_id is not None and router_id is None:
            raise typer.BadParameter(
                "Supply --router-id to compare external networks",
                param_hint="--candidate-external-network-id",
            )
        with cli.client() as client:
            try:
                report = _report(
                    client, instance, router_id, candidate_external_network_id, security_group_id
                )
            except AmbiguousLookupError as exc:
                raise AmbiguousNameError("Several instances match. Supply an instance ID.") from exc
            except MtnCloudError as exc:
                safe = copy(exc)
                safe.message = "Network discovery failed. Check access and resource selection."
                safe.args = (safe.message,)
                safe.response = None
                raise safe from exc

        if cli.fmt == "json":
            output.emit_json(report)
        else:
            columns = (Column("Field", lambda row: row[0]), Column("Evidence", lambda row: row[1]))
            output.emit_table(
                columns,
                [
                    (key, "unknown" if value is None else value)
                    for key, value in report.items()
                    if key != "schema"
                ],
            )
