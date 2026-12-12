from __future__ import annotations

import json
from collections.abc import Callable

import httpx2
import pytest
from typer.testing import CliRunner

from discolike_cli.main import app
from discolike_testkit import Handler

runner = CliRunner()


@pytest.mark.parametrize(
    ("args", "expected_path"),
    [
        (["company", "data", "acme.com"], "/v1/bizdata"),
        (["company", "score", "acme.com"], "/v1/score"),
        (["company", "growth", "acme.com"], "/v1/growth"),
    ],
)
def test_company_subcommands_route_to_expected_path(
    args: list[str], expected_path: str, install_build_client: Callable[[Handler], None]
) -> None:
    captured: dict[str, httpx2.Request] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["request"] = request
        return httpx2.Response(200, json={"domain": "acme.com", "ok": True})

    install_build_client(handler)
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    request = captured["request"]
    assert request.url.path == expected_path
    assert request.url.params.get("domain") == "acme.com"
    assert json.loads(result.stdout)["ok"] is True


@pytest.mark.parametrize(
    "parameters",
    [
        {"base_score": 401.6, "expiration_penalty": 1.0},
        {
            "years_active": 16,
            "active": True,
            "organization_validated": False,
            "redirects_off_domain": True,
        },
    ],
)
def test_company_score_emits_server_components(
    parameters: dict[str, bool | float | int], install_build_client: Callable[[Handler], None]
) -> None:
    payload = {"domain": "acme.com", "score": 412, "first_event": "2001-05-01", "parameters": parameters}
    install_build_client(lambda request: httpx2.Response(200, json=payload))

    result = runner.invoke(app, ["company", "score", "acme.com", "--format", "json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == payload


@pytest.mark.parametrize(
    ("args", "expected_path"),
    [
        (["company", "redirects", "acme.com"], "/v1/redirects"),
        (["company", "vendors", "acme.com"], "/v1/vendors"),
        (["company", "subsidiaries", "acme.com"], "/v1/subsidiaries"),
    ],
)
def test_company_list_subcommands_route_to_expected_path(
    args: list[str], expected_path: str, install_build_client: Callable[[Handler], None]
) -> None:
    captured: dict[str, httpx2.Request] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["request"] = request
        return httpx2.Response(200, json=[{"linked_domain": "acme.io", "ok": True}])

    install_build_client(handler)
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    request = captured["request"]
    assert request.url.path == expected_path
    assert request.url.params.get("domain") == "acme.com"
    rows = json.loads(result.stdout)
    assert rows[0]["linked_domain"] == "acme.io"


@pytest.mark.parametrize(
    ("subcommand", "mode"),
    [("redirects", "linked"), ("vendors", "vendor"), ("subsidiaries", "child")],
)
def test_company_match_option_forwarded(
    subcommand: str, mode: str, install_build_client: Callable[[Handler], None]
) -> None:
    captured: dict[str, httpx2.Request] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["request"] = request
        return httpx2.Response(200, json=[])

    install_build_client(handler)
    result = runner.invoke(app, ["company", subcommand, "acme.com", "--match", mode])
    assert result.exit_code == 0, result.output
    assert captured["request"].url.params.get("match") == mode


def test_company_match_option_rejects_unknown_mode(install_build_client: Callable[[Handler], None]) -> None:
    install_build_client(lambda request: httpx2.Response(200, json=[]))
    result = runner.invoke(app, ["company", "redirects", "acme.com", "--match", "loose"])
    assert result.exit_code == 2
    assert json.loads(result.stderr)["error"] == "ValidationError"


def test_company_public_links_hits_publiclink_endpoint(install_build_client: Callable[[Handler], None]) -> None:
    captured: dict[str, httpx2.Request] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["request"] = request
        return httpx2.Response(200, json=[{"linked_domain": "acme.io"}])

    install_build_client(handler)
    result = runner.invoke(app, ["company", "public-links", "acme.com", "--source", "social"])
    assert result.exit_code == 0, result.output
    request = captured["request"]
    assert request.url.path == "/v1/publiclink"
    assert request.url.params.get("domain") == "acme.com"
    assert request.url.params.get("source") == "social"


def test_company_public_links_requires_source(install_build_client: Callable[[Handler], None]) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"ok": True})

    install_build_client(handler)
    result = runner.invoke(app, ["company", "public-links", "acme.com"])
    assert result.exit_code == 2


def test_company_data_format_table_falls_back_to_json_for_dict(install_build_client: Callable[[Handler], None]) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"name": "Acme", "domain": "acme.com"})

    install_build_client(handler)
    result = runner.invoke(app, ["company", "data", "acme.com", "--format", "table"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    assert payload["name"] == "Acme"
    assert payload["domain"] == "acme.com"


def test_extract_hits_extract_endpoint_with_url(install_build_client: Callable[[Handler], None]) -> None:
    captured: dict[str, httpx2.Request] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["request"] = request
        return httpx2.Response(200, json={"text": "hello"})

    install_build_client(handler)
    result = runner.invoke(app, ["extract", "https://acme.com/about"])
    assert result.exit_code == 0, result.output
    request = captured["request"]
    assert request.url.path == "/v1/extract"
    assert request.url.params.get("url") == "https://acme.com/about"
    assert json.loads(result.stdout) == {"text": "hello"}


def test_extract_domain_option_replaces_url(install_build_client: Callable[[Handler], None]) -> None:
    captured: dict[str, httpx2.Request] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["request"] = request
        return httpx2.Response(200, json={"text": "hello"})

    install_build_client(handler)
    result = runner.invoke(app, ["extract", "--domain", "acme.com"])
    assert result.exit_code == 0, result.output
    params = captured["request"].url.params
    assert params.get("domain") == "acme.com"
    assert "url" not in params


def test_extract_requires_exactly_one_of_url_or_domain(install_build_client: Callable[[Handler], None]) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={})

    install_build_client(handler)
    assert runner.invoke(app, ["extract"]).exit_code == 2
    assert runner.invoke(app, ["extract", "https://acme.com", "--domain", "acme.com"]).exit_code == 2
