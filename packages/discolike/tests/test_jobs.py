import httpx2
import pytest

import discolike._jobs as jobs_module
from discolike import DiscolikeError
from discolike import JobFailedError
from discolike import JobTimeoutError
from discolike._jobs import FAMILY_DISCOGEN
from discolike._jobs import AsyncJob
from discolike._jobs import Job
from discolike._transport import AsyncTransport
from discolike._transport import Transport
from discolike_testkit import api_key_auth

BASE = "https://api.test/v1"


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(jobs_module.time, "sleep", lambda seconds: None)

    async def fake_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(jobs_module.asyncio, "sleep", fake_sleep)


def make_job(handler) -> Job:
    http = httpx2.Client(transport=httpx2.MockTransport(handler), base_url=BASE)
    transport = Transport(api_key_auth("k"), base_url=BASE, timeout=5.0, max_retries=0, http_client=http)
    return Job(transport, task_family=FAMILY_DISCOGEN, task_id="t-1")


def _status_sequence(payloads):
    state = {"i": 0}

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/v1/discogen/status/t-1"
        payload = payloads[min(state["i"], len(payloads) - 1)]
        state["i"] += 1
        return httpx2.Response(200, json=payload)

    return handler


def test_wait_polls_to_completion() -> None:
    handler = _status_sequence(
        [
            {"status": "in_progress", "progress": 10},
            {"status": "in_progress", "progress": 60},
            {"status": "completed", "progress": 100, "results": [{"domain": "a.com"}]},
        ]
    )
    final = make_job(handler).wait(max_wait=60.0, poll_interval=1.0)
    assert final.status == "completed"
    assert final.results == [{"domain": "a.com"}]


def test_status_exposes_cost_metadata_and_warnings() -> None:
    payload = {
        "status": "completed",
        "progress": 100,
        "results": {"a.com": "Yes"},
        "estimated_cost": 0.0283,
        "warnings": ["Search provider out of credits"],
        "cost_metadata": {
            "openai/gpt-4o-mini": {"calls": 10, "search_calls": 0, "est_cost_usd": 0.0083},
            "search_provider": {
                "provider": "serper",
                "search_model": "serper/search",
                "queries_executed": 20,
                "queries_succeeded": 20,
                "est_cost_usd": 0.02,
            },
        },
    }
    final = make_job(_status_sequence([payload])).status()
    assert final.estimated_cost == 0.0283
    assert final.warnings == ["Search provider out of credits"]
    assert final.cost_metadata is not None
    assert final.cost_metadata["search_provider"]["queries_executed"] == 20
    assert final.cost_metadata["openai/gpt-4o-mini"]["search_calls"] == 0


def test_status_without_cost_fields_defaults_to_none() -> None:
    final = make_job(_status_sequence([{"status": "in_progress", "progress": 10}])).status()
    assert final.estimated_cost is None
    assert final.cost_metadata is None
    assert final.warnings == []


def test_status_exposes_title_validation() -> None:
    native = make_job(_status_sequence([{"status": "completed", "progress": 100, "title_validation": "none"}])).status()
    assert native.title_validation == "none"

    byok = make_job(_status_sequence([{"status": "completed", "progress": 100, "title_validation": "llm"}])).status()
    assert byok.title_validation == "llm"


def test_status_without_title_validation_defaults_to_none() -> None:
    final = make_job(_status_sequence([{"status": "in_progress", "progress": 10}])).status()
    assert final.title_validation is None


def test_wait_failed_raises() -> None:
    handler = _status_sequence([{"status": "failed", "progress": 100, "result": "LLM exploded"}])
    with pytest.raises(JobFailedError, match="LLM exploded"):
        make_job(handler).wait(max_wait=60.0)


def test_wait_timeout(monkeypatch) -> None:
    clock = {"now": 0.0}

    def mock_monotonic():
        clock["now"] += 100
        return clock["now"]

    monkeypatch.setattr(jobs_module.time, "monotonic", mock_monotonic)
    handler = _status_sequence([{"status": "in_progress", "progress": 1}])
    with pytest.raises(JobTimeoutError, match="t-1"):
        make_job(handler).wait(max_wait=50.0)


def test_cancel_issues_delete() -> None:
    seen = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        return httpx2.Response(200, json={"status": "cancelling"})

    make_job(handler).cancel()
    assert (seen["method"], seen["path"]) == ("DELETE", "/v1/discogen/cancel/t-1")


async def test_async_job_wait() -> None:
    handler = _status_sequence(
        [{"status": "in_progress", "progress": 5}, {"status": "completed", "progress": 100, "results": []}]
    )
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler), base_url=BASE)
    transport = AsyncTransport(api_key_auth("k"), base_url=BASE, timeout=5.0, max_retries=0, http_client=http)
    final = await AsyncJob(transport, task_family=FAMILY_DISCOGEN, task_id="t-1").wait(max_wait=60.0)
    assert final.status == "completed"


def test_cancel_rejects_redirect() -> None:
    with pytest.raises(DiscolikeError) as caught:
        make_job(lambda request: httpx2.Response(307, headers={"Location": "/new"})).cancel()
    assert caught.value.status_code == 307


def test_cost_metadata_accepts_json_values() -> None:
    metadata = {"total": 0.15, "models": ["test"], "detail": None}
    job = make_job(_status_sequence([{"status": "completed", "cost_metadata": metadata}]))
    assert job.status().cost_metadata == metadata


def test_wait_caps_sleep_and_stops_at_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 0.0
    polls = []
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    monkeypatch.setattr(jobs_module.time, "monotonic", lambda: now)
    monkeypatch.setattr(jobs_module.time, "sleep", sleep)
    job = make_job(_status_sequence([{"status": "in_progress"}]))
    with pytest.raises(JobTimeoutError):
        job.wait(max_wait=1, poll_interval=60, on_poll=polls.append)
    assert sleeps == [1]
    assert len(polls) == 2
