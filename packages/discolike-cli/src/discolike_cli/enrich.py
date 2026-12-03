from __future__ import annotations

import pathlib

import typer

from discolike.requests import AppendParams
from discolike.requests import SegmentFileParams
from discolike.requests import SegmentParams
from discolike.requests import ValidateIcpRequest
from discolike_cli._inputs import read_domains_file
from discolike_cli._output import build_request
from discolike_cli._output import emit
from discolike_cli._output import handle_errors
from discolike_cli._output import run_job
from discolike_cli.discover import _merge_params

DEFAULT_WAIT_TIMEOUT_SECONDS = 900.0

FORMAT_HELP = "Output format: json or table (table auto-selected on a TTY; falls back to JSON for non-tabular data)."
WAIT_HELP = "Block until the job finishes, streaming progress to stderr."
TIMEOUT_HELP = "Max seconds to wait with --wait."
QUERY_ID_HELP = "Saved query ID whose domains are included alongside the file/--domain ones (repeatable)."
SEGMENT_QUERY_ID_HELP = "Saved query ID to segment, optionally alongside --domain or --file (repeatable)."
OUTPUT_EXISTS_MESSAGE = "--output already exists. Pass --overwrite to replace it."
OUTPUT_REQUIRED_MESSAGE = "--output is required for CSV responses."
INTEGRATION_ID_HELP = (
    "Integration ID to use for the validation, or 'native-icp' to score with DiscoLike's own "
    "ICP-fit model at no LLM cost (no LLM key and no web search on that run)."
)


@handle_errors
def validate_icp_command(
    ctx: typer.Context,
    icp: str = typer.Option(..., "--icp", help="ICP definition text to validate the domains against."),
    domain: list[str] | None = typer.Option(None, "--domain", help="Domain to validate (repeatable)."),
    file: pathlib.Path | None = typer.Option(
        None,
        "--domains-file",
        "--file",
        help="CSV with a 'domain' column, or one domain per line (instead of --domain).",
    ),
    context_mode: str | None = typer.Option(None, "--context-mode", help="Context mode; see docs.discolike.com."),
    integration_id: str | None = typer.Option(None, "--integration-id", help=INTEGRATION_ID_HELP),
    web_search: bool | None = typer.Option(
        None, "--web-search/--no-web-search", help="Toggle web search during validation."
    ),
    search_provider_id: str | None = typer.Option(
        None, "--search-provider-id", help="Search provider ID to use for web search."
    ),
    wait: bool = typer.Option(False, "--wait", help=WAIT_HELP),
    timeout: float = typer.Option(DEFAULT_WAIT_TIMEOUT_SECONDS, "--timeout", help=TIMEOUT_HELP),
    fmt: str | None = typer.Option(None, "--format", help=FORMAT_HELP),
) -> None:
    """Validate a list of domains against an ICP definition (async job)."""
    from discolike_cli.main import get_client

    if (not domain) == (file is None):
        raise typer.BadParameter("Provide exactly one of --domain or --domains-file")

    domains = read_domains_file(file) if file is not None else domain

    request = build_request(
        ValidateIcpRequest,
        _merge_params(
            None,
            icp_text=icp,
            domains=domains,
            context_mode=context_mode,
            integration_id=integration_id,
            web_search=web_search,
            search_provider_id=search_provider_id,
        ),
    )
    run_job(get_client(ctx).validate_icp(request), wait=wait, timeout=timeout, fmt=fmt)


@handle_errors
def append_command(
    ctx: typer.Context,
    file: pathlib.Path = typer.Argument(..., help="CSV of domains to enrich."),
    dataset: list[str] | None = typer.Option(None, "--dataset", help="Dataset to append (repeatable)."),
    domain_column: str | None = typer.Option(None, "--domain-column", help="Column in the CSV that holds domains."),
    query_id: list[str] | None = typer.Option(None, "--query-id", help=QUERY_ID_HELP),
    csv: bool | None = typer.Option(
        None, "--csv/--no-csv", help="Request the enriched rows as CSV (written via --output)."
    ),
    output: pathlib.Path | None = typer.Option(None, "--output", help="File to write a CSV response to."),
    overwrite: bool = typer.Option(False, "--overwrite", help="Replace an existing --output file."),
    fmt: str | None = typer.Option(None, "--format", help=FORMAT_HELP),
) -> None:
    """Enrich a CSV of domains with DiscoLike datasets."""
    from discolike_cli.main import get_client

    request = build_request(
        AppendParams, _merge_params(None, dataset=dataset, domain_column=domain_column, query_id=query_id, csv=csv)
    )
    if request.csv and output is None:
        raise typer.BadParameter(OUTPUT_REQUIRED_MESSAGE)
    if output is not None:
        output_exists = output.exists()
        if output.resolve() == file.resolve() or (output_exists and file.exists() and output.samefile(file)):
            raise typer.BadParameter("--output must differ from the input file.")
        if (output_exists or output.is_symlink()) and not overwrite:
            raise typer.BadParameter(OUTPUT_EXISTS_MESSAGE)

    result = get_client(ctx).append(request, file=file)
    if isinstance(result, bytes):
        if output is None:
            raise typer.BadParameter(OUTPUT_REQUIRED_MESSAGE)
        try:
            with output.open(mode="wb" if overwrite else "xb") as handle:
                handle.write(result)
        except FileExistsError as exc:
            raise typer.BadParameter(OUTPUT_EXISTS_MESSAGE) from exc
        emit({"written": str(output), "bytes": len(result)})
        return
    emit(result, fmt=fmt)


@handle_errors
def segment_command(
    ctx: typer.Context,
    domain: list[str] | None = typer.Option(None, "--domain", help="Domain to segment (repeatable)."),
    file: pathlib.Path | None = typer.Option(None, "--file", help="CSV of domains to segment (instead of --domain)."),
    domain_column: str | None = typer.Option(None, "--domain-column", help="Column in --file that holds domains."),
    query_id: list[str] | None = typer.Option(None, "--query-id", help=SEGMENT_QUERY_ID_HELP),
    max_segments: int | None = typer.Option(None, "--max-segments", help="Maximum number of segments to produce."),
    wait: bool = typer.Option(False, "--wait", help=WAIT_HELP),
    timeout: float = typer.Option(DEFAULT_WAIT_TIMEOUT_SECONDS, "--timeout", help=TIMEOUT_HELP),
    fmt: str | None = typer.Option(None, "--format", help=FORMAT_HELP),
) -> None:
    """Auto-segment a list of domains (async job)."""
    from discolike_cli.main import get_client

    if domain and file is not None:
        raise typer.BadParameter("--domain and --file are mutually exclusive")
    if not domain and file is None and not query_id:
        raise typer.BadParameter("Provide at least one of --domain, --file or --query-id")

    client = get_client(ctx)
    if file is not None:
        request = build_request(
            SegmentFileParams,
            _merge_params(None, domain_column=domain_column, query_id=query_id, max_segments=max_segments),
        )
        job = client.segment_file(request, file=file)
    else:
        request = build_request(
            SegmentParams,
            _merge_params(
                None, domains=",".join(domain) if domain else None, query_id=query_id, max_segments=max_segments
            ),
        )
        job = client.segment(request)
    run_job(job, wait=wait, timeout=timeout, fmt=fmt)
