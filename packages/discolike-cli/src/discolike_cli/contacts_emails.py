from __future__ import annotations

import csv
import pathlib
import sys

import typer

from discolike.requests import ContactEmailsRequest
from discolike.resources.contacts_emails import ContactEmailsResponse
from discolike_cli._output import build_request
from discolike_cli._output import emit
from discolike_cli._output import handle_errors

DEFAULT_WAIT_TIMEOUT_SECONDS = 900.0
CSV_COLUMNS = ("ref", "email", "first_name", "last_name", "domain")

FORMAT_HELP = "Output format: json or table (table auto-selected on a TTY; falls back to JSON for non-tabular data)."
WAIT_HELP = "Block until every row has a final answer, streaming progress to stderr."
TIMEOUT_HELP = "Max seconds to wait with --wait."
CONTACTS_FILE_HELP = (
    "Path to a CSV file with any of the columns ref,email,first_name,last_name,domain (max 500 rows). "
    "A row needs an email to validate, or first_name, last_name and domain to find one."
)
FIND_IF_INVALID_HELP = "When a row has all four fields and its email is invalid, find the right one at its domain."

app = typer.Typer(
    help=(
        "Validate email addresses, or find them from a name and domain. A valid or found email bills 5 records, "
        "an invalid or not found one bills 1, unknown is free."
    )
)


def _progress_to_stderr(results: ContactEmailsResponse) -> None:
    sys.stderr.write(f"progress: {results.completed}/{results.total} completed\n")


def _read_contacts_file(contacts_file: pathlib.Path) -> list[dict[str, str]]:
    with contacts_file.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        columns = [column for column in CSV_COLUMNS if column in (reader.fieldnames or [])]
        if "email" not in columns and not {"first_name", "last_name", "domain"} <= set(columns):
            raise typer.BadParameter("--contacts-file needs an email column, or first_name, last_name and domain")
        return [{column: value for column in columns if (value := (row[column] or "").strip())} for row in reader]


@app.command("create")
@handle_errors
def create_command(
    ctx: typer.Context,
    contacts_file: pathlib.Path | None = typer.Option(None, "--contacts-file", help=CONTACTS_FILE_HELP),
    email: list[str] | None = typer.Option(None, "--email", help="Address to validate (repeatable)."),
    find_if_invalid: bool = typer.Option(False, "--find-if-invalid/--no-find-if-invalid", help=FIND_IF_INVALID_HELP),
    wait: bool = typer.Option(False, "--wait/--no-wait", help=WAIT_HELP),
    timeout: float = typer.Option(DEFAULT_WAIT_TIMEOUT_SECONDS, "--timeout", help=TIMEOUT_HELP),
    fmt: str | None = typer.Option(None, "--format", help=FORMAT_HELP),
) -> None:
    """Submit rows to validate or find, from a CSV file and/or inline addresses."""
    from discolike_cli.main import get_client

    contacts = _read_contacts_file(contacts_file) if contacts_file is not None else []
    contacts.extend({"email": address} for address in email or [])
    if not contacts:
        raise typer.BadParameter("provide --contacts-file and/or at least one --email")
    request = build_request(ContactEmailsRequest, {"contacts": contacts, "find_if_invalid": find_if_invalid})
    resource = get_client(ctx).contacts_emails
    batch = resource.create(request)
    if not wait:
        emit({"id": str(batch.id), "hint": f"fetch with: discolike contacts emails get {batch.id}"})
        return
    emit(resource.wait(batch.id, max_wait=timeout, on_poll=_progress_to_stderr), fmt=fmt)


@app.command("get")
@handle_errors
def get_command(
    ctx: typer.Context,
    batch_id: str = typer.Argument(..., help="ID returned by `discolike contacts emails create`."),
    wait: bool = typer.Option(False, "--wait/--no-wait", help=WAIT_HELP),
    timeout: float = typer.Option(DEFAULT_WAIT_TIMEOUT_SECONDS, "--timeout", help=TIMEOUT_HELP),
    fmt: str | None = typer.Option(None, "--format", help=FORMAT_HELP),
) -> None:
    """Show results so far, in the order submitted, or block with --wait."""
    from discolike_cli.main import get_client

    resource = get_client(ctx).contacts_emails
    if wait:
        emit(resource.wait(batch_id, max_wait=timeout, on_poll=_progress_to_stderr), fmt=fmt)
        return
    emit(resource.get(batch_id), fmt=fmt)
