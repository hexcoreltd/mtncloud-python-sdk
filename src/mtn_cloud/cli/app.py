"""Typer application for the mtncloud CLI."""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import typer
from pydantic import ValidationError as PydanticValidationError

from mtn_cloud import ClientSettings, MtnCloudClient, __version__
from mtn_cloud.cli import inventory as inventory_module
from mtn_cloud.cli import output
from mtn_cloud.cli.errors import EXIT_OK, AmbiguousNameError, MissingCredentialsError
from mtn_cloud.cli.network_doctor import register_network_doctor
from mtn_cloud.cli.output import OutputFormat
from mtn_cloud.cli.planning import register_plan
from mtn_cloud.cli.registry import (
    BACKUP_JOB_COLUMNS,
    BACKUP_JOB_FIELDS,
    BACKUP_RESULT_COLUMNS,
    BACKUP_RESULT_FIELDS,
    REGISTRY,
    Column,
    ResourceSpec,
)
from mtn_cloud.cli.scope import is_id, resolve_scope, scope_filters
from mtn_cloud.modern_exceptions import AmbiguousLookupError, MtnCloudError

ClientFactory = Callable[[ClientSettings], MtnCloudClient]

_FIELD_OPTIONS = {"base_url": "--base-url", "timeout": "--timeout"}


@dataclass
class CliState:
    """Mutable record of the parsed global options, readable by ``main`` after a failure."""

    fmt: OutputFormat | None = None
    debug: bool = False


@dataclass
class CliContext:
    fmt: OutputFormat
    settings: ClientSettings
    client_factory: ClientFactory
    now: Callable[[], datetime]

    def client(self) -> MtnCloudClient:
        """Build the client, failing before any request when no token is configured."""
        if self.settings.token_value() is None:
            raise MissingCredentialsError()
        return self.client_factory(self.settings)


def _build_settings(base_url: str | None, timeout: float | None) -> ClientSettings:
    overrides: dict[str, Any] = {}
    if base_url is not None:
        overrides["base_url"] = base_url
    if timeout is not None:
        overrides["timeout"] = timeout
    try:
        return ClientSettings(**overrides)
    except PydanticValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
        )
        first = str(exc.errors()[0]["loc"][0]) if exc.errors() else ""
        if first in overrides:
            raise typer.BadParameter(
                f"invalid setting {details}", param_hint=_FIELD_OPTIONS.get(first)
            ) from None
        source = f"MTN_CLOUD_{first.upper()}" if first else "settings"
        raise typer.BadParameter(details, param_hint=source) from None


def _validate_format(requested: str | None) -> OutputFormat:
    if requested is not None and requested not in ("json", "table"):
        raise typer.BadParameter("must be 'json' or 'table'", param_hint="--output")
    return output.resolve_format(requested)


def _select_specs(only: str | None) -> list[ResourceSpec]:
    if only is None:
        return [spec for spec in REGISTRY.values() if spec.inventory_default]
    names = [part.strip() for part in only.split(",") if part.strip()]
    unknown = [n for n in names if n not in REGISTRY]
    if unknown or not names:
        raise typer.BadParameter(
            f"unknown resource {', '.join(unknown) or only!r}; choose from {', '.join(REGISTRY)}",
            param_hint="--only",
        )
    return [spec for name, spec in REGISTRY.items() if name in names]


def _validate_scopes(specs: list[ResourceSpec], group: str | None, zone: str | None) -> None:
    for name, value in (("group", group), ("zone", zone)):
        unsupported = [spec.name for spec in specs if not getattr(spec, f"supports_{name}")]
        if value is not None and unsupported:
            raise typer.BadParameter(
                f"{', '.join(unsupported)} do not support {name} scope",
                param_hint=f"--{name}",
            )


def build_app(
    *, client_factory: ClientFactory, now: Callable[[], datetime], state: CliState | None = None
) -> typer.Typer:
    state = state if state is not None else CliState()
    app = typer.Typer(
        name="mtncloud",
        help="Read-only command line interface for MTN Cloud.",
        pretty_exceptions_enable=False,
        no_args_is_help=True,
        add_completion=False,
    )

    @app.callback()
    def root(
        ctx: typer.Context,
        output_format: str | None = typer.Option(  # noqa: UP007
            None, "-o", "--output", help="Output format: json or table."
        ),
        base_url: str | None = typer.Option(  # noqa: UP007
            None, "--base-url", help="Override the MTN Cloud base URL."
        ),
        timeout: float | None = typer.Option(  # noqa: UP007
            None, "--timeout", help="Request timeout in seconds."
        ),
        debug: bool = typer.Option(False, "--debug", help="Print a traceback on errors."),
    ) -> None:
        fmt = _validate_format(output_format)
        state.fmt = fmt
        state.debug = debug
        ctx.obj = CliContext(
            fmt=fmt,
            settings=_build_settings(base_url, timeout),
            client_factory=client_factory,
            now=now,
        )

    @app.command()
    def version(
        ctx: typer.Context,
        output_format: str | None = typer.Option(  # noqa: UP007
            None, "-o", "--output", help="Output format: json or table."
        ),
    ) -> int:
        """Print the SDK version."""
        cli: CliContext = ctx.obj
        if output_format is not None:
            cli.fmt = _validate_format(output_format)
            state.fmt = cli.fmt
        if cli.fmt == "json":
            output.emit_json({"schema": "mtncloud.version/v1", "version": __version__})
        else:
            typer.echo(f"mtncloud {__version__}")
        return EXIT_OK

    @app.command()
    def inventory(
        ctx: typer.Context,
        only: str | None = typer.Option(  # noqa: UP007
            None, "--only", help="Comma-separated resources to include."
        ),
        group: str | None = typer.Option(None, "--group", help="Group name or ID."),  # noqa: UP007
        zone: str | None = typer.Option(None, "--zone", help="Zone name or ID."),  # noqa: UP007
        output_format: str | None = typer.Option(  # noqa: UP007
            None, "-o", "--output", help="Output format: json or table."
        ),
    ) -> int:
        """Snapshot selected resource sections; exit 3 if some sections fail."""
        cli: CliContext = ctx.obj
        if output_format is not None:
            cli.fmt = _validate_format(output_format)
            state.fmt = cli.fmt
        specs = _select_specs(only)
        _validate_scopes(specs, group, zone)
        client = cli.client()
        try:
            scope = resolve_scope(client, group=group, zone=zone)
        except MtnCloudError as exc:
            redactor = next((spec for spec in specs if spec.redact_errors), None)
            if redactor is not None:
                raise redactor.error_for_output(exc) from exc
            raise
        sections = inventory_module.collect_sections(client, scope, specs)
        document, code = inventory_module.build_inventory(
            client,
            scope,
            specs,
            base_url=str(cli.settings.base_url),
            now=cli.now,
            sections=sections,
        )
        failures = [r for _, r in sections if isinstance(r, MtnCloudError)]
        if sections and len(failures) == len(sections):
            # Every section failed: the command failed, so stdout stays empty.
            output.emit_error(failures[0], cli.fmt)
            return code
        if cli.fmt == "json":
            output.emit_json(document)
        else:
            for spec, result in sections:
                if isinstance(result, MtnCloudError):
                    output.emit_error(result, "table")
                else:
                    sys.stdout.write(f"{spec.name}\n")
                    output.emit_table(spec.columns, result)
        return code

    for spec in REGISTRY.values():
        app.add_typer(_resource_app(spec, state), name=spec.name)

    register_plan(app, state)
    return app


def _resource_app(spec: ResourceSpec, state: CliState) -> typer.Typer:
    """Build the shared ``list`` and ``describe`` sub-app for one registry entry."""
    sub = typer.Typer(
        help=f"List and describe {spec.name}.",
        pretty_exceptions_enable=False,
        add_completion=False,
    )

    @sub.callback(invoke_without_command=True)
    def resource_root(ctx: typer.Context) -> None:
        if ctx.invoked_subcommand is None:
            typer.echo(ctx.get_help())
            raise typer.Exit(EXIT_OK)

    def apply_format(cli: CliContext, requested: str | None) -> None:
        if requested is not None:
            cli.fmt = _validate_format(requested)
            state.fmt = cli.fmt

    @sub.command("list")
    def list_(
        ctx: typer.Context,
        group: str | None = typer.Option(  # noqa: UP007
            None, "--group", help="Group name or ID.", hidden=not spec.supports_group
        ),
        zone: str | None = typer.Option(  # noqa: UP007
            None, "--zone", help="Zone name or ID.", hidden=not spec.supports_zone
        ),
        name: str | None = typer.Option(  # noqa: UP007
            None,
            "--name",
            help="Search metadata (API phrase filter)."
            if spec.name_filter == "phrase"
            else "Filter by name.",
        ),
        output_format: str | None = typer.Option(  # noqa: UP007
            None, "-o", "--output", help="Output format: json or table."
        ),
    ) -> int:
        """List resources."""
        cli: CliContext = ctx.obj
        apply_format(cli, output_format)
        _validate_scopes([spec], group, zone)
        client = cli.client()
        try:
            scope = resolve_scope(client, group=group, zone=zone)
            filters: dict[str, Any] = dict(scope_filters(scope))
            if name is not None:
                filters[spec.name_filter] = name
            models = spec.service(client).list_all(**filters)
        except MtnCloudError as exc:
            if spec.redact_errors:
                raise spec.error_for_output(exc) from exc
            raise
        if cli.fmt == "json":
            items = [spec.dump_item(m) for m in models]
            output.emit_json(output.list_document(spec.name, items))
        else:
            output.emit_table(spec.columns, models)
        return EXIT_OK

    @sub.command("describe")
    def describe(
        ctx: typer.Context,
        target: str = typer.Argument(..., metavar="ID_OR_NAME", help="Numeric ID or exact name."),
        group: str | None = typer.Option(  # noqa: UP007
            None, "--group", help="Group name or ID.", hidden=not spec.supports_group
        ),
        zone: str | None = typer.Option(  # noqa: UP007
            None, "--zone", help="Zone name or ID.", hidden=not spec.supports_zone
        ),
        output_format: str | None = typer.Option(  # noqa: UP007
            None, "-o", "--output", help="Output format: json or table."
        ),
    ) -> int:
        """Describe one resource by numeric ID or exact name."""
        cli: CliContext = ctx.obj
        apply_format(cli, output_format)
        _validate_scopes([spec], group, zone)
        client = cli.client()
        service = spec.service(client)
        try:
            if is_id(target):
                model = service.get(int(target))
            else:
                scope = resolve_scope(client, group=group, zone=zone)
                model = service.get_by_name(target, **scope_filters(scope))
        except AmbiguousLookupError as exc:
            raise AmbiguousNameError(str(exc)) from exc
        except MtnCloudError as exc:
            if spec.redact_errors:
                raise spec.error_for_output(exc) from exc
            raise
        if cli.fmt == "json":
            output.emit_json(output.describe_document(spec.name, spec.dump_item(model)))
        else:
            output.emit_table(spec.columns, [model])
        return EXIT_OK

    if spec.name == "networks":
        register_network_doctor(sub, state)
    if spec.name == "backups":
        _add_backup_commands(sub, spec, state)
    return sub


def _add_backup_commands(app: typer.Typer, spec: ResourceSpec, state: CliState) -> None:
    def context(ctx: typer.Context, requested: str | None) -> CliContext:
        cli: CliContext = ctx.obj
        if requested is not None:
            cli.fmt = _validate_format(requested)
            state.fmt = cli.fmt
        return cli

    def emit(
        cli: CliContext,
        resource: str,
        models: list[Any],
        fields: set[str],
        columns: tuple[Column, ...],
        backup_id: int | None = None,
    ) -> None:
        if cli.fmt == "json":
            items = [
                model.model_dump(mode="json", include=fields, exclude_unset=True)
                for model in models
            ]
            document = output.list_document(resource, items)
            if backup_id is not None:
                document["backup_id"] = backup_id
            output.emit_json(document)
        else:
            output.emit_table(columns, models)

    @app.command("jobs")
    def jobs(
        ctx: typer.Context,
        output_format: str | None = typer.Option(  # noqa: UP007
            None, "-o", "--output", help="Output format: json or table."
        ),
    ) -> int:
        """List all backup job definitions."""
        cli = context(ctx, output_format)
        try:
            models = cli.client().backups.list_all_jobs()
        except MtnCloudError as exc:
            raise spec.error_for_output(exc) from exc
        emit(cli, "backup-jobs", models, BACKUP_JOB_FIELDS, BACKUP_JOB_COLUMNS)
        return EXIT_OK

    @app.command("results")
    def results(
        ctx: typer.Context,
        backup_id: int = typer.Argument(..., min=1, help="Positive backup configuration ID."),
        output_format: str | None = typer.Option(  # noqa: UP007
            None, "-o", "--output", help="Output format: json or table."
        ),
    ) -> int:
        """List execution history without triggering a backup."""
        cli = context(ctx, output_format)
        try:
            models = cli.client().backups.list_all_results(backup_id)
        except MtnCloudError as exc:
            raise spec.error_for_output(exc) from exc
        emit(cli, "backup-results", models, BACKUP_RESULT_FIELDS, BACKUP_RESULT_COLUMNS, backup_id)
        return EXIT_OK
