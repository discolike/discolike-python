from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Literal
from uuid import UUID

from pydantic import Field

from discolike._exceptions import JobTimeoutError
from discolike._jobs import DEFAULT_POLL_INTERVAL_SECONDS
from discolike._jobs import DEFAULT_WAIT_TIMEOUT_SECONDS
from discolike._models import DiscolikeModel
from discolike.requests import ContactEmailsRequest
from discolike.resources._base import AsyncAPIResource
from discolike.resources._base import SyncAPIResource
from discolike.resources._base import api_route

EMAILS_PATH = "/contacts/emails"
COMPLETED_STATUS = "completed"

ContactEmailsStatus = Literal["processing", "completed"] | str
ContactEmailStatus = Literal["pending", "valid", "invalid", "not_found", "unknown"] | str
ContactEmailSource = Literal["submitted", "found"] | str


class ContactEmailsSubmitted(DiscolikeModel):
    id: UUID
    status: ContactEmailsStatus = "processing"
    total: int


class ContactEmailResult(DiscolikeModel):
    ref: str | None = None
    status: ContactEmailStatus
    email: str | None = None
    catch_all: bool | None = None
    source: ContactEmailSource | None = None


class ContactEmailsResponse(DiscolikeModel):
    id: UUID
    status: ContactEmailsStatus
    total: int
    completed: int
    results: list[ContactEmailResult] = Field(default_factory=list)


def _timeout_error(batch_id: str | UUID, max_wait: float) -> JobTimeoutError:
    return JobTimeoutError(
        f"Contact emails {batch_id} did not finish within {max_wait:.0f}s; they continue on the server, "
        "so call wait() again to resume"
    )


class ContactsEmailsResource(SyncAPIResource):
    @api_route("POST", EMAILS_PATH)
    def create(self, request: ContactEmailsRequest) -> ContactEmailsSubmitted:
        """Submit 1-500 rows to validate or find.

        A valid or found email bills 5 records, an invalid or not found one bills 1, and unknown is free.
        """
        response = self._transport.request("POST", EMAILS_PATH, json_body=request.to_wire())
        return ContactEmailsSubmitted.model_validate(response.json())

    @api_route("GET", EMAILS_PATH + "/{id}")
    def get(self, batch_id: str | UUID) -> ContactEmailsResponse:
        """Results so far, in the order submitted; unfinished rows are `pending`."""
        response = self._transport.request("GET", f"{EMAILS_PATH}/{batch_id}")
        return ContactEmailsResponse.model_validate(response.json())

    def wait(
        self,
        batch_id: str | UUID,
        *,
        max_wait: float = DEFAULT_WAIT_TIMEOUT_SECONDS,
        poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
        on_poll: Callable[[ContactEmailsResponse], None] | None = None,
    ) -> ContactEmailsResponse:
        """Poll until every row has a final answer. Timeout stops local polling only."""
        deadline = time.monotonic() + max_wait
        while True:
            current = self.get(batch_id)
            if on_poll is not None:
                on_poll(current)
            if current.status == COMPLETED_STATUS:
                return current
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _timeout_error(batch_id, max_wait)
            time.sleep(min(poll_interval, remaining))


class AsyncContactsEmailsResource(AsyncAPIResource):
    @api_route("POST", EMAILS_PATH)
    async def create(self, request: ContactEmailsRequest) -> ContactEmailsSubmitted:
        """Submit 1-500 rows to validate or find.

        A valid or found email bills 5 records, an invalid or not found one bills 1, and unknown is free.
        """
        response = await self._transport.request("POST", EMAILS_PATH, json_body=request.to_wire())
        return ContactEmailsSubmitted.model_validate(response.json())

    @api_route("GET", EMAILS_PATH + "/{id}")
    async def get(self, batch_id: str | UUID) -> ContactEmailsResponse:
        """Results so far, in the order submitted; unfinished rows are `pending`."""
        response = await self._transport.request("GET", f"{EMAILS_PATH}/{batch_id}")
        return ContactEmailsResponse.model_validate(response.json())

    async def wait(
        self,
        batch_id: str | UUID,
        *,
        max_wait: float = DEFAULT_WAIT_TIMEOUT_SECONDS,
        poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
        on_poll: Callable[[ContactEmailsResponse], None] | None = None,
    ) -> ContactEmailsResponse:
        """Poll until every row has a final answer. Timeout stops local polling only."""
        deadline = time.monotonic() + max_wait
        while True:
            current = await self.get(batch_id)
            if on_poll is not None:
                on_poll(current)
            if current.status == COMPLETED_STATUS:
                return current
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _timeout_error(batch_id, max_wait)
            await asyncio.sleep(min(poll_interval, remaining))
