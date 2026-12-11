from __future__ import annotations

import json
import pathlib
import time
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from typer.testing import CliRunner

from discolike_cli.main import app
from discolike_testkit import Handler

runner = CliRunner()

RUN_ID = "00000000-0000-0000-0000-0000000000bb"
RUN_PATH = f"/v1/contacts/run/{RUN_ID}"
TIMESTAMP = "2026-10-30T12:00:00Z"
STEPS = ("find_contacts", "find_missing", "review", "find_emails")


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "sleep", lambda seconds: None)


def run_payload(*, status: str = "waiting", step: int = 0, generation: int = 1) -> dict[str, Any]:
    return {
        "id": RUN_ID,
        "kind": "contacts",
        "status": status,
        "current_step": STEPS[step],
        "generation": generation,
        "steps": {STEPS[step]: {"status": "done"}},
        "created_at": TIMESTAMP,
        "updated_at": TIMESTAMP,
        "expires_at": TIMESTAMP,
    }


def test_run_create_posts_params_file(install_build_client: Callable[[Handler], None], tmp_path: pathlib.Path) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return httpx2.Response(202, json=run_payload(status="running"))

    install_build_client(handler)
    params_file = tmp_path / "run.json"
    params_file.write_text(
        json.dumps({"companies": {"source": "prompt", "icp_text": "dental clinics"}, "people": {"fit": "Owners"}})
    )
    result = runner.invoke(
        app, ["contacts", "run", "create", "--params-file", str(params_file), "--email-cap-usd", "20"]
    )

    assert result.exit_code == 0, result.output
    assert bodies == [
        {
            "companies": {"source": "prompt", "icp_text": "dental clinics"},
            "people": {"fit": "Owners"},
            "email_cap_usd": "20.0",
        }
    ]
    assert json.loads(result.stdout)["status"] == "running"


def test_run_create_include_linkedin_only_flag(
    install_build_client: Callable[[Handler], None], tmp_path: pathlib.Path
) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return httpx2.Response(202, json=run_payload(status="running"))

    install_build_client(handler)
    params_file = tmp_path / "run.json"
    params_file.write_text(json.dumps({"companies": {"source": "domains", "domains": ["acme.com"]}}))
    result = runner.invoke(
        app, ["contacts", "run", "create", "--params-file", str(params_file), "--include-linkedin-only"]
    )
    assert result.exit_code == 0, result.output
    assert bodies[0]["include_linkedin_only"] is True


def test_run_create_include_public_emails_flag(
    install_build_client: Callable[[Handler], None], tmp_path: pathlib.Path
) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return httpx2.Response(202, json=run_payload(status="running"))

    install_build_client(handler)
    params_file = tmp_path / "run.json"
    params_file.write_text(json.dumps({"companies": {"source": "domains", "domains": ["acme.com"]}}))
    result = runner.invoke(
        app, ["contacts", "run", "create", "--params-file", str(params_file), "--include-public-emails"]
    )
    assert result.exit_code == 0, result.output
    assert bodies[0]["include_public_emails"] is True
    assert "include_linkedin_only" not in bodies[0]


def test_run_continue_fetches_generation_when_omitted(install_build_client: Callable[[Handler], None]) -> None:
    seen: list[tuple[str, str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content) if request.content else None
        seen.append((request.method, request.url.path, body))
        return httpx2.Response(200, json=run_payload(generation=4))

    install_build_client(handler)
    result = runner.invoke(app, ["contacts", "run", "continue", RUN_ID, "--redo"])

    assert result.exit_code == 0, result.output
    assert seen == [
        ("GET", RUN_PATH, None),
        ("POST", f"{RUN_PATH}/continue", {"generation": 4, "redo": True}),
    ]


def test_run_wait_polls_automatically(install_build_client: Callable[[Handler], None]) -> None:
    statuses = iter(["ready", "running", "done"])

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "GET"
        return httpx2.Response(200, json=run_payload(status=next(statuses)))

    install_build_client(handler)
    result = runner.invoke(app, ["contacts", "run", "wait", RUN_ID])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["status"] == "done"


def test_run_events(install_build_client: Callable[[Handler], None]) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == RUN_PATH + "/events"
        assert dict(request.url.params) == {"after": "4", "limit": "10"}
        return httpx2.Response(200, json={"events": [], "next_cursor": 5})

    install_build_client(handler)
    result = runner.invoke(app, ["contacts", "run", "events", RUN_ID, "--after", "4", "--limit", "10"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["next_cursor"] == 5


def test_run_events_tail(install_build_client: Callable[[Handler], None]) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert dict(request.url.params) == {"tail": "true", "limit": "20"}
        return httpx2.Response(200, json={"events": [], "next_cursor": 9})

    install_build_client(handler)
    result = runner.invoke(app, ["contacts", "run", "events", RUN_ID, "--tail", "--limit", "20"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["next_cursor"] == 9


@pytest.mark.parametrize("flag", ["--follow", "--email-cap-usd"])
def test_removed_wait_flags(flag: str) -> None:
    assert runner.invoke(app, ["contacts", "run", "wait", RUN_ID, flag]).exit_code == 2


def test_run_cancel_and_get(install_build_client: Callable[[Handler], None]) -> None:
    seen: list[tuple[str, str, str]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append((request.method, request.url.path, request.url.query.decode()))
        return httpx2.Response(200, json=run_payload(status="cancelled"))

    install_build_client(handler)
    assert runner.invoke(app, ["contacts", "run", "cancel", RUN_ID]).exit_code == 0
    assert runner.invoke(app, ["contacts", "run", "get", RUN_ID, "--rows-limit", "10"]).exit_code == 0
    assert seen == [("POST", f"{RUN_PATH}/cancel", ""), ("GET", RUN_PATH, "rows_limit=10")]


def test_run_list_sends_before(install_build_client: Callable[[Handler], None]) -> None:
    queries: list[httpx2.QueryParams] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        queries.append(request.url.params)
        return httpx2.Response(200, json=[run_payload()])

    install_build_client(handler)
    result = runner.invoke(app, ["contacts", "run", "list", "--before", "2026-10-30T00:00:00+00:00", "--limit", "5"])
    assert result.exit_code == 0, result.output
    assert queries[0]["before"] == "2026-10-30T00:00:00Z"
    assert queries[0]["limit"] == "5"


def test_old_contacts_commands_print_deprecation(install_build_client: Callable[[Handler], None]) -> None:
    install_build_client(lambda request: httpx2.Response(200, json=[]))
    result = runner.invoke(app, ["contacts", "search", "--name", "Jane"])
    assert result.exit_code == 0, result.output
    assert "`discolike contacts search` is deprecated" in result.stderr
    assert "use `discolike contacts run`" in result.stderr


def test_contacts_discover_prints_no_deprecation(install_build_client: Callable[[Handler], None]) -> None:
    install_build_client(lambda request: httpx2.Response(200, json={"results": {}}))
    result = runner.invoke(app, ["contacts", "discover", "--domain", "acme.com"])
    assert result.exit_code == 0, result.output
    assert "deprecated" not in result.stderr


def test_email_find_sends_suggested_email(install_build_client: Callable[[Handler], None]) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return httpx2.Response(202, json={"job_id": "j-1", "status": "queued"})

    install_build_client(handler)
    result = runner.invoke(app, ["email", "find", "Grace", "Hopper", "navy.mil", "--suggested-email", "grace@navy.mil"])
    assert result.exit_code == 0, result.output
    assert bodies == [
        {"first_name": "Grace", "last_name": "Hopper", "domain": "navy.mil", "suggested_email": "grace@navy.mil"}
    ]


def test_run_insufficient_balance(install_build_client: Callable[[Handler], None], tmp_path: pathlib.Path) -> None:
    install_build_client(
        lambda _: httpx2.Response(
            403,
            json={
                "detail": {
                    "code": "INSUFFICIENT_BALANCE",
                    "message": "Top up to continue",
                    "remaining_usd": 1,
                    "max_affordable_records": 2,
                }
            },
        )
    )
    params = tmp_path / "run.json"
    params.write_text(json.dumps({"companies": {"source": "domains", "domains": ["acme.com"]}}))
    result = runner.invoke(app, ["contacts", "run", "create", "--params-file", str(params)])
    assert result.exit_code == 3
    error = json.loads(result.stderr)
    assert error["code"] == "insufficient_balance"
    assert error["max_affordable_records"] == 2


def test_run_create_param_sets_mode_and_include_unvalidated(
    install_build_client: Callable[[Handler], None], tmp_path: pathlib.Path
) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return httpx2.Response(202, json=run_payload(status="running"))

    install_build_client(handler)
    params_file = tmp_path / "run.json"
    params_file.write_text(json.dumps({"companies": {"source": "domains", "domains": ["acme.com"]}}))
    result = runner.invoke(
        app,
        [
            "contacts",
            "run",
            "create",
            "--params-file",
            str(params_file),
            "--param",
            "mode=contacts",
            "--param",
            "include_unvalidated=true",
        ],
    )
    assert result.exit_code == 0, result.output
    assert bodies[0]["mode"] == "contacts"
    assert bodies[0]["include_unvalidated"] is True
