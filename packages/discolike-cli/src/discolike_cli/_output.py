from __future__ import annotations

import functools
import json
import sys
import types
import typing
from collections.abc import Callable
from typing import Any
from typing import ParamSpec
from typing import Protocol
from typing import TypeVar

import pydantic
import typer
from rich.console import Console
from rich.table import Table

from discolike._config import NO_CREDENTIAL_MESSAGE
from discolike._exceptions import APIConnectionError
from discolike._exceptions import AuthenticationError
from discolike._exceptions import DiscolikeError
from discolike._exceptions import InsufficientBalanceError
from discolike._exceptions import JobFailedError
from discolike._exceptions import JobTimeoutError
from discolike._exceptions import NotFoundError
from discolike._exceptions import PlanAccessError
from discolike._exceptions import RateLimitError
from discolike._exceptions import ServerError
from discolike._exceptions import ValidationError
from discolike._models import DiscolikeModel

P = ParamSpec("P")
R = TypeVar("R")
RequestT = TypeVar("RequestT", bound=pydantic.BaseModel)
ErrorValue = TypeVar("ErrorValue")
UNION_ORIGINS = (typing.Union, types.UnionType)

EXIT_CODES: dict[type, int] = {
    ValidationError: 2,
    AuthenticationError: 3,
    PlanAccessError: 3,
    InsufficientBalanceError: 3,
    RateLimitError: 4,
    APIConnectionError: 5,
    NotFoundError: 6,
}
DEFAULT_EXIT_CODE = 1

# Stable, snake_case error codes for agents and scripts to branch on. The class
# name in `error` is kept for backwards compatibility; `code` is the contract.
ERROR_CODES: dict[type, str] = {
    ValidationError: "validation_error",
    AuthenticationError: "auth_invalid",
    PlanAccessError: "plan_access",
    InsufficientBalanceError: "insufficient_balance",
    RateLimitError: "rate_limited",
    APIConnectionError: "network_error",
    NotFoundError: "not_found",
    ServerError: "server_error",
    JobFailedError: "job_failed",
    JobTimeoutError: "job_timeout",
}
DEFAULT_ERROR_CODE = "error"
AUTH_REQUIRED_CODE = "auth_required"


def _mapped_error_value(exc: DiscolikeError, *, mapping: dict[type, ErrorValue], default: ErrorValue) -> ErrorValue:
    return next((mapping[cls] for cls in type(exc).__mro__ if cls in mapping), default)


def error_code(exc: DiscolikeError) -> str:
    # The SDK raises the same exception class both when no credential exists and when a stored
    # OAuth credential fails to refresh; only the former is "run `discolike auth login`" territory.
    if isinstance(exc, AuthenticationError) and str(exc) == NO_CREDENTIAL_MESSAGE:
        return AUTH_REQUIRED_CODE
    return _mapped_error_value(exc, mapping=ERROR_CODES, default=DEFAULT_ERROR_CODE)


class _JobStatusLike(Protocol):
    results: Any

    @property
    def progress(self) -> int | None: ...

    def to_dict(self) -> dict[str, Any]: ...


class SupportsWait(Protocol):
    task_id: str
    task_family: str

    def wait(self, *, max_wait: float, on_poll: Callable[[_JobStatusLike], None] | None = None) -> _JobStatusLike: ...


def _normalize(data: Any) -> Any:  # noqa: ANN401 -- accepts arbitrary JSON-serializable CLI output data
    if isinstance(data, DiscolikeModel):
        return data.to_dict()
    if isinstance(data, list):
        return [item.to_dict() if isinstance(item, DiscolikeModel) else item for item in data]
    return data


TABLE_CELL_MAX_CHARS = 80
TABLE_MAX_COLUMNS = 8
_SCALAR_TYPES = (str, int, float, bool, type(None))


def _scalar_columns(rows: list[dict[str, Any]]) -> list[str]:
    columns = [column for column in rows[0] if all(isinstance(row.get(column), _SCALAR_TYPES) for row in rows)]
    return columns[:TABLE_MAX_COLUMNS]


def _qualifies_for_table(data: Any) -> bool:  # noqa: ANN401 -- runtime-narrowed via isinstance, not a fixed shape
    return (
        isinstance(data, list)
        and len(data) > 0
        and all(isinstance(item, dict) for item in data)
        and len(_scalar_columns(data)) > 0
    )


def _cell(value: Any) -> str:  # noqa: ANN401 -- scalar JSON value, narrowed by _scalar_columns
    text = "" if value is None else str(value)
    if len(text) > TABLE_CELL_MAX_CHARS:
        return text[: TABLE_CELL_MAX_CHARS - 1] + "…"
    return text


def _render_table(rows: list[dict[str, Any]]) -> None:
    table = Table()
    columns = _scalar_columns(rows)
    for column in columns:
        table.add_column(column, overflow="ellipsis", no_wrap=True)
    for row in rows:
        table.add_row(*(_cell(row.get(column)) for column in columns))
    Console().print(table)


def emit(data: Any, *, fmt: str | None = None) -> None:  # noqa: ANN401 -- accepts arbitrary JSON-serializable CLI output data
    normalized = _normalize(data)
    want_table = fmt == "table" or (fmt is None and sys.stdout.isatty())
    if want_table and _qualifies_for_table(normalized):
        _render_table(normalized)
        return
    print(json.dumps(normalized, indent=2, default=str))


def fail(exc: DiscolikeError) -> typer.Exit:
    exit_code = _mapped_error_value(exc, mapping=EXIT_CODES, default=DEFAULT_EXIT_CODE)
    payload: dict[str, Any] = {
        "error": type(exc).__name__,
        "code": error_code(exc),
        "message": str(exc),
        "status_code": exc.status_code,
        "exit_code": exit_code,
    }
    if isinstance(exc, RateLimitError) and exc.retry_after is not None:
        payload["retry_after"] = exc.retry_after
    if isinstance(exc, InsufficientBalanceError):
        payload["max_affordable_records"] = exc.max_affordable_records
        payload["remaining_usd"] = exc.remaining_usd
    print(json.dumps(payload), file=sys.stderr)
    return typer.Exit(code=exit_code)


def _accepts_list(model: type[pydantic.BaseModel], name: str) -> bool:
    field = model.model_fields.get(name)
    if field is None:
        return False
    annotation = field.annotation
    members = typing.get_args(annotation) if typing.get_origin(annotation) in UNION_ORIGINS else (annotation,)
    return any(typing.get_origin(member) is list for member in members)


def build_request(model: type[RequestT], kwargs: dict[str, Any]) -> RequestT:
    # --param KEY=VALUE yields a bare string; the API reads one value for a list param as a one-element list.
    return model.model_validate(
        {
            key: [value] if isinstance(value, str) and _accepts_list(model, key) else value
            for key, value in kwargs.items()
        }
    )


def _validation_message(exc: pydantic.ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}" for error in exc.errors())


def handle_errors(fn: Callable[P, R]) -> Callable[P, R]:
    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return fn(*args, **kwargs)
        except pydantic.ValidationError as exc:
            raise fail(ValidationError(_validation_message(exc))) from exc
        except DiscolikeError as exc:
            raise fail(exc) from exc

    return wrapper


def run_job(job: SupportsWait, *, wait: bool, timeout: float, fmt: str | None = None) -> None:
    if not wait:
        emit(
            {
                "task_id": job.task_id,
                "task_family": job.task_family,
                "hint": f"poll with: discolike discogen status {job.task_id} --family {job.task_family}",
            }
        )
        return

    def _on_poll(status: _JobStatusLike) -> None:
        sys.stderr.write(f"progress: {status.progress}%\n")

    final = job.wait(max_wait=timeout, on_poll=_on_poll)
    emit(final.results if final.results is not None else final.to_dict(), fmt=fmt)
