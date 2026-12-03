from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any
from typing import Literal

import pydantic

from discolike._exceptions import JobFailedError
from discolike._exceptions import JobTimeoutError
from discolike._models import DiscolikeModel
from discolike._transport import AsyncTransport
from discolike._transport import Transport

TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})
FAMILY_DISCOGEN = "discogen"
FAMILY_BULKMATCH = "bulkmatch"
FAMILY_CONTACTMATCH = "contactmatch"
FAMILY_SEGMENT = "segment"
DEFAULT_WAIT_TIMEOUT_SECONDS = 900.0
DEFAULT_POLL_INTERVAL_SECONDS = 5.0

# The engine that ran decides the result columns: an LLM validation returns Fit / Confidence /
# Reasoning, the native ICP-fit model ICP Fit / ICP Score / Reasoning, whose Reasoning is always
# null. Read it, never assume.
ColumnName = str | list[str] | None


class JobStatus(DiscolikeModel):
    status: str
    progress: int | None = None
    results: Any = None
    result: Any = None
    warnings: list[str] = pydantic.Field(default_factory=list)
    # DiscoGen-family only: spend on the caller's own provider keys, best-effort.
    # cost_metadata holds one entry per "provider/model" (calls, search_calls,
    # prompt_tokens, completion_tokens, est_cost_usd) and a "search_provider"
    # entry (provider, search_model, queries_executed, queries_succeeded,
    # est_cost_usd) when a BYOS search provider ran. search_calls counts the
    # model's built-in search only; on a BYOS run read search_provider instead.
    estimated_cost: float | None = None
    cost_metadata: dict[str, Any] | None = None
    title_validation: Literal["llm", "none"] | str | None = None


class Job:
    def __init__(self, transport: Transport, *, task_family: str, task_id: str, column_name: ColumnName = None) -> None:
        self._transport = transport
        self.task_family = task_family
        self.task_id = task_id
        self.column_name = column_name

    def status(self) -> JobStatus:
        response = self._transport.request("GET", f"/{self.task_family}/status/{self.task_id}")
        return JobStatus.model_validate(response.json())

    def cancel(self) -> None:
        self._transport.request("DELETE", f"/{self.task_family}/cancel/{self.task_id}")

    def wait(
        self,
        *,
        max_wait: float = DEFAULT_WAIT_TIMEOUT_SECONDS,
        poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
        on_poll: Callable[[JobStatus], None] | None = None,
    ) -> JobStatus:
        deadline = time.monotonic() + max_wait
        while True:
            current = self.status()
            if on_poll is not None:
                on_poll(current)
            if current.status == "failed":
                raise JobFailedError(str(current.result or "task failed"), payload=current.to_dict())
            if current.status in TERMINAL_STATUSES:
                return current
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise JobTimeoutError(
                    f"Task {self.task_id} did not finish within {max_wait:.0f}s — it is still running "
                    f"server-side; call wait() again to resume or check status() later"
                )
            time.sleep(min(poll_interval, remaining))


class AsyncJob:
    def __init__(
        self, transport: AsyncTransport, *, task_family: str, task_id: str, column_name: ColumnName = None
    ) -> None:
        self._transport = transport
        self.task_family = task_family
        self.task_id = task_id
        self.column_name = column_name

    async def status(self) -> JobStatus:
        response = await self._transport.request("GET", f"/{self.task_family}/status/{self.task_id}")
        return JobStatus.model_validate(response.json())

    async def cancel(self) -> None:
        await self._transport.request("DELETE", f"/{self.task_family}/cancel/{self.task_id}")

    async def wait(
        self,
        *,
        max_wait: float = DEFAULT_WAIT_TIMEOUT_SECONDS,
        poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
        on_poll: Callable[[JobStatus], None] | None = None,
    ) -> JobStatus:
        deadline = time.monotonic() + max_wait
        while True:
            current = await self.status()
            if on_poll is not None:
                on_poll(current)
            if current.status == "failed":
                raise JobFailedError(str(current.result or "task failed"), payload=current.to_dict())
            if current.status in TERMINAL_STATUSES:
                return current
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise JobTimeoutError(
                    f"Task {self.task_id} did not finish within {max_wait:.0f}s — it is still running "
                    f"server-side; call wait() again to resume or check status() later"
                )
            await asyncio.sleep(min(poll_interval, remaining))
