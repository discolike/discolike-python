from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import httpx2
import pytest
from typer.testing import CliRunner

from discolike_cli.main import app
from discolike_testkit import Handler
from discolike_testkit import plain_output

runner = CliRunner()
ENRICHED_CSV = b"domain,industry\nacme.com,SAAS\n"


def test_validate_icp_with_domain_options_posts_json(install_build_client: Callable[[Handler], None]) -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["path"] = request.url.path
        captured["body"] = json.loads(request.content)
        return httpx2.Response(200, json={"task_id": "vi-1"})

    install_build_client(handler)
    result = runner.invoke(
        app,
        ["validate-icp", "--icp", "VPs of Marketing", "--domain", "acme.com", "--domain", "beta.com"],
    )
    assert result.exit_code == 0, result.output
    assert captured["path"] == "/v1/validate/icp"
    assert captured["body"] == {
        "icp_text": "VPs of Marketing",
        "domains": ["acme.com", "beta.com"],
    }
    payload = json.loads(result.stdout)
    assert payload["task_id"] == "vi-1"


def test_validate_icp_sends_web_search_when_passed(install_build_client: Callable[[Handler], None]) -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["body"] = json.loads(request.content)
        return httpx2.Response(200, json={"task_id": "vi-1b"})

    install_build_client(handler)
    result = runner.invoke(
        app,
        ["validate-icp", "--icp", "VPs of Marketing", "--domain", "acme.com", "--web-search"],
    )
    assert result.exit_code == 0, result.output
    assert captured["body"] == {
        "icp_text": "VPs of Marketing",
        "domains": ["acme.com"],
        "web_search": True,
    }


def test_validate_icp_with_file_reads_domains_and_strips_blanks(
    tmp_path, install_build_client: Callable[[Handler], None]
) -> None:
    domains_file = tmp_path / "domains.txt"
    domains_file.write_text("acme.com\n\n  beta.com  \n")
    captured: dict[str, object] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["body"] = json.loads(request.content)
        return httpx2.Response(200, json={"task_id": "vi-2"})

    install_build_client(handler)
    result = runner.invoke(app, ["validate-icp", "--icp", "VPs", "--file", str(domains_file)])
    assert result.exit_code == 0, result.output
    assert captured["body"] == {"icp_text": "VPs", "domains": ["acme.com", "beta.com"]}


def test_validate_icp_both_domain_and_file_exits_2(tmp_path, install_build_client: Callable[[Handler], None]) -> None:
    domains_file = tmp_path / "domains.txt"
    domains_file.write_text("acme.com\n")

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"task_id": "vi-3"})

    install_build_client(handler)
    result = runner.invoke(app, ["validate-icp", "--icp", "VPs", "--domain", "acme.com", "--file", str(domains_file)])
    assert result.exit_code == 2


def test_validate_icp_neither_domain_nor_file_exits_2(install_build_client: Callable[[Handler], None]) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"task_id": "vi-4"})

    install_build_client(handler)
    result = runner.invoke(app, ["validate-icp", "--icp", "VPs"])
    assert result.exit_code == 2


def test_validate_icp_with_wait_polls_to_completion(install_build_client: Callable[[Handler], None]) -> None:
    statuses = iter(
        [
            httpx2.Response(200, json={"status": "processing", "progress": 20}),
            httpx2.Response(200, json={"status": "completed", "progress": 100, "results": [{"domain": "acme.com"}]}),
        ]
    )

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/v1/validate/icp":
            return httpx2.Response(200, json={"task_id": "vi-5"})
        assert request.url.path == "/v1/discogen/status/vi-5"
        return next(statuses)

    install_build_client(handler)
    result = runner.invoke(
        app,
        ["validate-icp", "--icp", "VPs", "--domain", "acme.com", "--wait", "--timeout", "5"],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == [{"domain": "acme.com"}]
    assert "progress: 20%" in result.stderr


def test_append_json_response_emits_list(tmp_path, install_build_client: Callable[[Handler], None]) -> None:
    input_file = tmp_path / "domains.csv"
    input_file.write_text("domain\nacme.com\n")

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/v1/append"
        return httpx2.Response(200, json=[{"domain": "acme.com"}])

    install_build_client(handler)
    result = runner.invoke(app, ["append", str(input_file), "--dataset", "bizdata"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == [{"domain": "acme.com"}]


@pytest.mark.parametrize("overwrite", [False, True])
def test_append_csv_response_writes_output_file(
    tmp_path: Path, install_build_client: Callable[[Handler], None], overwrite: bool
) -> None:
    input_file = tmp_path / "domains.csv"
    input_file.write_text("domain\nacme.com\n")
    output_file = tmp_path / "enriched.csv"
    if overwrite:
        output_file.write_bytes(b"previous output\n")

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=ENRICHED_CSV, headers={"Content-Type": "text/csv"})

    install_build_client(handler)
    args = ["append", str(input_file), "--dataset", "bizdata", "--csv", "--output", str(output_file)]
    if overwrite:
        args.append("--overwrite")
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert output_file.read_bytes() == ENRICHED_CSV
    payload = json.loads(result.stdout)
    assert payload["written"] == str(output_file)
    assert payload["bytes"] == len(ENRICHED_CSV)


def test_append_csv_response_without_output_exits_2(
    tmp_path: Path, install_build_client: Callable[[Handler], None], build_client_calls: list[dict[str, object]]
) -> None:
    input_file = tmp_path / "domains.csv"
    input_file.write_text("domain\nacme.com\n")

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=b"domain\nacme.com\n", headers={"Content-Type": "text/csv"})

    install_build_client(handler)
    result = runner.invoke(app, ["append", str(input_file), "--dataset", "bizdata", "--csv"])
    assert result.exit_code == 2
    assert "output is required for CSV responses" in plain_output(result.stderr)
    assert build_client_calls == []


def test_append_csv_refuses_existing_output_before_submission(
    tmp_path: Path, install_build_client: Callable[[Handler], None], build_client_calls: list[dict[str, object]]
) -> None:
    input_file = tmp_path / "domains.csv"
    input_file.write_text("domain\nacme.com\n")
    output_file = tmp_path / "enriched.csv"
    output_file.write_text("keep this\n")
    install_build_client(lambda request: httpx2.Response(200, content=ENRICHED_CSV))
    result = runner.invoke(
        app, ["append", str(input_file), "--dataset", "bizdata", "--csv", "--output", str(output_file)]
    )
    assert result.exit_code == 2
    assert "exists. Pass" in plain_output(result.stderr)
    assert output_file.read_text() == "keep this\n"
    assert build_client_calls == []


@pytest.mark.parametrize("alias", ["same-path", "symlink", "hardlink"])
def test_append_csv_refuses_output_alias_of_input_even_with_overwrite(
    tmp_path: Path,
    install_build_client: Callable[[Handler], None],
    build_client_calls: list[dict[str, object]],
    alias: str,
) -> None:
    input_file = tmp_path / "domains.csv"
    input_file.write_text("domain\nacme.com\n")
    output_file = input_file if alias == "same-path" else tmp_path / "alias.csv"
    if alias == "symlink":
        output_file.symlink_to(input_file)
    if alias == "hardlink":
        output_file.hardlink_to(input_file)
    install_build_client(lambda request: httpx2.Response(200, content=ENRICHED_CSV))
    result = runner.invoke(
        app,
        ["append", str(input_file), "--dataset", "bizdata", "--csv", "--output", str(output_file), "--overwrite"],
    )
    assert result.exit_code == 2
    assert "must differ from the input file" in plain_output(result.stderr)
    assert input_file.read_text() == "domain\nacme.com\n"
    assert build_client_calls == []


def test_append_without_dataset_exits_2(tmp_path, install_build_client: Callable[[Handler], None]) -> None:
    input_file = tmp_path / "domains.csv"
    input_file.write_text("domain\nacme.com\n")
    install_build_client(lambda request: httpx2.Response(200, json=[]))
    result = runner.invoke(app, ["append", str(input_file)])
    assert result.exit_code == 2
    assert "dataset" in json.loads(result.stderr)["message"]


def test_segment_max_segments_out_of_range_exits_2(install_build_client: Callable[[Handler], None]) -> None:
    install_build_client(lambda request: httpx2.Response(200, json={"task_id": "seg-9"}))
    result = runner.invoke(app, ["segment", "--domain", "acme.com", "--max-segments", "99"])
    assert result.exit_code == 2
    assert "max_segments" in json.loads(result.stderr)["message"]


def test_segment_with_domain_options_prints_task_hint(install_build_client: Callable[[Handler], None]) -> None:
    captured: dict[str, httpx2.Request] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["request"] = request
        return httpx2.Response(200, json={"task_id": "seg-1"})

    install_build_client(handler)
    result = runner.invoke(app, ["segment", "--domain", "acme.com", "--domain", "beta.com", "--max-segments", "3"])
    assert result.exit_code == 0, result.output
    request = captured["request"]
    assert request.url.path == "/v1/segment"
    assert request.url.params.get("domains") == "acme.com,beta.com"
    assert request.url.params.get("max_segments") == "3"
    payload = json.loads(result.stdout)
    assert payload["task_id"] == "seg-1"
    assert payload["task_family"] == "segment"


def test_segment_with_file_posts_upload(tmp_path, install_build_client: Callable[[Handler], None]) -> None:
    domains_file = tmp_path / "domains.csv"
    domains_file.write_text("domain\nacme.com\n")
    captured: dict[str, httpx2.Request] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["request"] = request
        return httpx2.Response(200, json={"task_id": "seg-2"})

    install_build_client(handler)
    result = runner.invoke(app, ["segment", "--file", str(domains_file)])
    assert result.exit_code == 0, result.output
    request = captured["request"]
    assert request.url.path == "/v1/segment"
    assert request.method == "POST"
    assert b"acme.com" in request.content


def test_segment_both_domain_and_file_exits_2(tmp_path, install_build_client: Callable[[Handler], None]) -> None:
    domains_file = tmp_path / "domains.csv"
    domains_file.write_text("domain\nacme.com\n")

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"task_id": "seg-3"})

    install_build_client(handler)
    result = runner.invoke(app, ["segment", "--domain", "acme.com", "--file", str(domains_file), "--query-id", "q1"])
    assert result.exit_code == 2


def test_segment_neither_domain_nor_file_exits_2(install_build_client: Callable[[Handler], None]) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"task_id": "seg-4"})

    install_build_client(handler)
    result = runner.invoke(app, ["segment"])
    assert result.exit_code == 2


def test_segment_accepts_saved_queries_as_sole_source(install_build_client: Callable[[Handler], None]) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "GET"
        assert request.url.path == "/v1/segment"
        assert request.url.params.get_list("query_id") == ["q1", "q2"]
        assert "domains" not in request.url.params
        return httpx2.Response(200, json={"task_id": "seg-query"})

    install_build_client(handler)
    result = runner.invoke(app, ["segment", "--query-id", "q1", "--query-id", "q2"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["task_id"] == "seg-query"


def test_append_forwards_query_id(tmp_path, install_build_client: Callable[[Handler], None]) -> None:
    domains_file = tmp_path / "domains.csv"
    domains_file.write_text("domain\nacme.com\n")
    captured: dict[str, httpx2.Request] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["request"] = request
        return httpx2.Response(200, json=[{"domain": "acme.com"}])

    install_build_client(handler)
    result = runner.invoke(
        app, ["append", str(domains_file), "--dataset", "bizdata", "--query-id", "q1", "--query-id", "q2"]
    )
    assert result.exit_code == 0, result.output
    assert captured["request"].url.params.get_list("query_id") == ["q1", "q2"]


def test_segment_forwards_query_id_for_domains_and_file(
    tmp_path, install_build_client: Callable[[Handler], None]
) -> None:
    domains_file = tmp_path / "domains.csv"
    domains_file.write_text("domain\nacme.com\n")
    captured: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured.append(request)
        return httpx2.Response(200, json={"task_id": "sg-1"})

    install_build_client(handler)
    result = runner.invoke(app, ["segment", "--domain", "acme.com", "--query-id", "q1"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(app, ["segment", "--file", str(domains_file), "--query-id", "q2"])
    assert result.exit_code == 0, result.output
    assert captured[0].url.params.get_list("query_id") == ["q1"]
    assert captured[1].url.params.get_list("query_id") == ["q2"]


def test_validate_icp_sends_native_icp_sentinel(install_build_client: Callable[[Handler], None]) -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["body"] = json.loads(request.content)
        return httpx2.Response(200, json={"task_id": "vi-native"})

    install_build_client(handler)
    result = runner.invoke(
        app,
        ["validate-icp", "--icp", "Cybersecurity for SMBs", "--domain", "acme.com", "--integration-id", "native-icp"],
    )
    assert result.exit_code == 0, result.output
    assert captured["body"] == {
        "icp_text": "Cybersecurity for SMBs",
        "domains": ["acme.com"],
        "integration_id": "native-icp",
    }
