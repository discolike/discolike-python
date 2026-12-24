from __future__ import annotations

import json
from typing import Any

import httpx2
import pydantic
import pytest

import discolike.resources.contacts_emails as emails_module
from discolike import JobTimeoutError
from discolike.requests import ContactEmailsRequest
from discolike_testkit import AsyncClientFactory
from discolike_testkit import ClientFactory

BATCH_ID = "0b5c2f7e-6a43-4a5e-9a0f-3f1f5d0c8a11"
PENDING = {"ref": "a", "status": "pending", "email": None, "catch_all": None, "source": None}
VALID = {"ref": "a", "status": "valid", "email": "ada@example.com", "catch_all": False, "source": "submitted"}
MISS = {"ref": None, "status": "not_found", "email": None, "catch_all": None, "source": None}
REQUEST = ContactEmailsRequest.model_validate(
    {
        "contacts": [
            {"ref": "a", "email": "ada@example.com"},
            {"first_name": "Ada", "last_name": "Lovelace", "domain": "example.com"},
        ],
        "find_if_invalid": True,
    }
)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(emails_module.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(emails_module.asyncio, "sleep", fake_sleep)


def _body(*rows: dict[str, Any]) -> dict[str, Any]:
    completed = sum(row["status"] != "pending" for row in rows)
    return {
        "id": BATCH_ID,
        "status": "completed" if completed == len(rows) else "processing",
        "total": len(rows),
        "completed": completed,
        "results": list(rows),
    }


class _Server:
    def __init__(self, *polls: dict[str, Any]) -> None:
        self.polls = list(polls)
        self.submitted: dict[str, Any] = {}

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if request.method == "POST":
            assert request.url.path == "/v1/contacts/emails"
            self.submitted = json.loads(request.content)
            return httpx2.Response(202, json={"id": BATCH_ID, "status": "processing", "total": 2})
        assert request.url.path == f"/v1/contacts/emails/{BATCH_ID}"
        return httpx2.Response(200, json=self.polls.pop(0) if len(self.polls) > 1 else self.polls[0])


def test_create_then_wait_returns_rows_in_order(make_client: ClientFactory) -> None:
    server = _Server(_body(PENDING, MISS), _body(VALID, MISS))
    seen: list[int] = []
    with make_client(server) as client:
        batch = client.contacts_emails.create(REQUEST)
        done = client.contacts_emails.wait(batch.id, on_poll=lambda poll: seen.append(poll.completed))
    assert server.submitted == {
        "contacts": [
            {"ref": "a", "email": "ada@example.com"},
            {"first_name": "Ada", "last_name": "Lovelace", "domain": "example.com"},
        ],
        "find_if_invalid": True,
    }
    assert batch.total == 2
    assert seen == [1, 2]
    assert [(row.ref, row.status, row.email, row.source) for row in done.results] == [
        ("a", "valid", "ada@example.com", "submitted"),
        (None, "not_found", None, None),
    ]


async def test_async_create_then_wait(make_async_client: AsyncClientFactory) -> None:
    async with make_async_client(_Server(_body(PENDING, MISS), _body(VALID, MISS))) as client:
        batch = await client.contacts_emails.create(REQUEST)
        done = await client.contacts_emails.wait(batch.id)
    assert (done.status, done.completed) == ("completed", 2)


def test_wait_times_out_without_losing_the_batch(make_client: ClientFactory) -> None:
    with (
        make_client(_Server(_body(PENDING, MISS))) as client,
        pytest.raises(JobTimeoutError, match=BATCH_ID),
    ):
        client.contacts_emails.wait(BATCH_ID, max_wait=0)


async def test_async_wait_times_out(make_async_client: AsyncClientFactory) -> None:
    async with make_async_client(_Server(_body(PENDING, MISS))) as client:
        with pytest.raises(JobTimeoutError, match=BATCH_ID):
            await client.contacts_emails.wait(BATCH_ID, max_wait=0)


def test_statuses_added_later_still_parse(make_client: ClientFactory) -> None:
    with make_client(_Server(_body(MISS | {"status": "new_status", "source": "new_source"}))) as client:
        [row] = client.contacts_emails.get(BATCH_ID).results
    assert (row.status, row.source) == ("new_status", "new_source")


@pytest.mark.parametrize("count", [0, 501])
def test_batch_size_is_checked_before_sending(count: int) -> None:
    with pytest.raises(pydantic.ValidationError):
        ContactEmailsRequest.model_validate({"contacts": [{"email": "ada@example.com"}] * count})
