from __future__ import annotations

import json
import pathlib
from collections.abc import Callable

import httpx2
import pytest
from typer.testing import CliRunner

from discolike_cli.main import app

Handler = Callable[[httpx2.Request], httpx2.Response]
BATCH_ID = "0b5c2f7e-6a43-4a5e-9a0f-3f1f5d0c8a11"
RESULTS = {
    "id": BATCH_ID,
    "status": "completed",
    "total": 1,
    "completed": 1,
    "results": [{"ref": "a", "status": "valid", "email": "ada@example.com", "catch_all": False, "source": "submitted"}],
}
runner = CliRunner()


def _handler(bodies: list[dict]) -> Handler:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "POST":
            assert request.url.path == "/v1/contacts/emails"
            bodies.append(json.loads(request.content))
            return httpx2.Response(202, json={"id": BATCH_ID, "status": "processing", "total": 1})
        assert request.url.path == f"/v1/contacts/emails/{BATCH_ID}"
        return httpx2.Response(200, json=RESULTS)

    return handler


def test_create_reads_csv_and_leaves_blank_cells_out(
    tmp_path: pathlib.Path, install_build_client: Callable[[Handler], None]
) -> None:
    contacts_file = tmp_path / "contacts.csv"
    contacts_file.write_text(
        "ref,email,first_name,last_name,domain,note\na,ada@example.com,,,,x\nb,,Ada,Lovelace,example.com,y\n"
    )
    bodies: list[dict] = []
    install_build_client(_handler(bodies))
    result = runner.invoke(
        app,
        [
            "contacts",
            "emails",
            "create",
            "--contacts-file",
            str(contacts_file),
            "--email",
            "c@example.com",
            "--find-if-invalid",
        ],
    )
    assert result.exit_code == 0, result.output
    assert bodies == [
        {
            "contacts": [
                {"ref": "a", "email": "ada@example.com"},
                {"ref": "b", "first_name": "Ada", "last_name": "Lovelace", "domain": "example.com"},
                {"email": "c@example.com"},
            ],
            "find_if_invalid": True,
        }
    ]
    assert json.loads(result.stdout) == {
        "id": BATCH_ID,
        "hint": f"fetch with: discolike contacts emails get {BATCH_ID}",
    }


def test_create_with_wait_prints_results(install_build_client: Callable[[Handler], None]) -> None:
    install_build_client(_handler([]))
    result = runner.invoke(app, ["contacts", "emails", "create", "--email", "ada@example.com", "--wait"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == RESULTS
    assert "progress: 1/1 completed" in result.stderr


@pytest.mark.parametrize("extra", [[], ["--wait"]])
def test_get_prints_results(extra: list[str], install_build_client: Callable[[Handler], None]) -> None:
    install_build_client(_handler([]))
    result = runner.invoke(app, ["contacts", "emails", "get", BATCH_ID, *extra])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == RESULTS


@pytest.mark.parametrize("header", [None, "first_name,last_name", "name,site"])
def test_create_without_usable_rows_exits_2(
    header: str | None, tmp_path: pathlib.Path, install_build_client: Callable[[Handler], None]
) -> None:
    bodies: list[dict] = []
    install_build_client(_handler(bodies))
    args = []
    if header is not None:
        contacts_file = tmp_path / "contacts.csv"
        contacts_file.write_text(f"{header}\nAda,Lovelace\n")
        args = ["--contacts-file", str(contacts_file)]
    result = runner.invoke(app, ["contacts", "emails", "create", *args])
    assert result.exit_code == 2
    assert bodies == []
