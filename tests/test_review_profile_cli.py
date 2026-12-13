"""Exercise both Web Relay clients without a daemon, Git operation or browser."""

import json
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-servers" / "web-md-relay"))
import client_lib  # noqa: E402
import mcp_server  # noqa: E402
import relay_cli  # noqa: E402


MODEL = "6.3 Astra Pro"
URL = "https://chatgpt.com/c/test"


@pytest.fixture
def request_mock(monkeypatch):
    request = Mock(return_value={"ok": True, "state": "done", "job_id": "offline"})
    monkeypatch.setattr(client_lib, "api_request", request)
    return request


@pytest.mark.parametrize("command,path,extra", [
    ("bind", "bind", ["review"]),
    ("send", "send", ["-o", "out.md", "-p", "check", "--no-auto-retry-broken-downloads"]),
    ("read-last", "read_last", ["-o", "out.md"]),
    ("probe", "probe", []),
    ("select-model", "select_model", ["--model", MODEL, "--effort", "max"]),
])
def test_cli_scopes_tab_id_to_profile(request_mock, command, path, extra):
    args = [command, *extra, "--tab-id", "7", "--thread-url", URL, "--client-id", "second"]
    assert relay_cli.main(args) == 0
    assert request_mock.call_args.args == ("POST", "/api/" + path)
    payload = request_mock.call_args.kwargs["payload"]
    assert (payload["client_id"], payload["tab_id"], payload["thread_url"]) == ("second", 7, URL)
    if command == "send":
        assert payload["auto_retry_broken_downloads"] is False


@pytest.mark.parametrize("tool,endpoint,extra", [
    ("web_relay_bind_tab", "bind", {"alias": "review"}),
    ("web_relay_send", "send", {"output_md": "/offline/out.md", "prompt": "check"}),
    ("web_relay_read_last", "read_last", {"output_md": "/offline/out.md"}),
    ("web_relay_select_model", "select_model", {"model": MODEL, "effort": "max"}),
])
def test_mcp_schema_and_payload_accept_profile_without_requiring_it(request_mock, tool, endpoint, extra):
    tools = mcp_server.handle_rpc({"id": 1, "method": "tools/list"})["result"]["tools"]
    schema = next(t["inputSchema"] for t in tools if t["name"] == tool)
    assert schema["properties"]["client_id"]["type"] == "string"
    assert "client_id" not in schema.get("required", [])
    for optional in ({}, {"client_id": "second"}):
        args = {"tab_id": 7, "thread_url": URL, **optional, **extra}
        assert args.keys() <= schema["properties"].keys()
        result = mcp_server.handle_tool_call(tool, args)
        assert not result["isError"]
        assert request_mock.call_args.args == ("POST", "/api/" + endpoint)
        payload = request_mock.call_args.kwargs["payload"]
        assert all(payload[key] == value for key, value in args.items())
        assert payload.get("client_id") == optional.get("client_id")


@pytest.mark.parametrize("command,tool,field", [
    (["new-thread", "--site", "chatgpt", "--alias", "review"], "web_relay_new_thread", "bound"),
    (["rollover", "review"], "web_relay_rollover", "rebound"),
])
@pytest.mark.parametrize("human", [False, True])
def test_opened_tab_is_not_a_successful_binding(request_mock, capsys, command, tool, field, human):
    request_mock.return_value = {
        "ok": True, "alias": "review", field: False, "client_id": "second", "tab_id": 7,
        "needs_model_switch": True, "requested_model": MODEL, "actual_model": "6.3 Sol",
        "waiting_human": "Sign in first" if human else None,
    }
    assert relay_cli.main(command + ["--client-id", "second"]) == (2 if human else 1)
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["ok"] is False and data[field] is False
    assert field in captured.err and ("Sign in first" if human else MODEL) in captured.err
    assert request_mock.call_args.kwargs["payload"]["client_id"] == "second"
    result = mcp_server.handle_tool_call(tool, {"alias": "review", "site": "chatgpt", "client_id": "second"})
    assert result["isError"] and result["structuredContent"] == data
    assert data["tab_id"] == 7 and data["client_id"] == "second"
    assert data["error"] in result["content"][0]["text"]


def test_open_without_binding_is_explicit_and_keeps_false_on_wire(request_mock):
    request_mock.return_value = {"ok": True, "bound": False, "tab_id": 7}
    args = ["new-thread", "--site", "chatgpt", "--project", "demo", "--no-auto-bind"]
    assert relay_cli.main(args) == 0
    assert request_mock.call_args.kwargs["payload"]["auto_bind"] is False
    tool = next(t for t in mcp_server.TOOLS if t["name"] == "web_relay_new_thread")
    assert tool["inputSchema"]["properties"]["auto_bind"]["type"] == "boolean"
    result = mcp_server.handle_tool_call(tool["name"], {"site": "chatgpt", "project_name": "demo", "auto_bind": False})
    assert not result["isError"] and result["structuredContent"]["bound"] is False
    assert request_mock.call_args.kwargs["payload"]["auto_bind"] is False


def test_old_successful_thread_calls_still_work_without_profile_flags(request_mock):
    request_mock.return_value = {"ok": True, "bound": True}
    assert relay_cli.main(["new-thread", "--site", "gemini", "--project", "demo"]) == 0
    assert request_mock.call_args.kwargs["payload"] == {"site": "gemini", "project_name": "demo"}
    assert not mcp_server.handle_tool_call("web_relay_new_thread", {"site": "gemini", "project_name": "demo"})["isError"]
    request_mock.return_value = {"ok": True, "rebound": True}
    assert relay_cli.main(["rollover", "demo"]) == 0
    assert not mcp_server.handle_tool_call("web_relay_rollover", {"alias": "demo"})["isError"]


@pytest.mark.parametrize("reply", [
    {"ok": False, "error": "no selector"},
    {"ok": True, "result": {"ok": False, "error": "model unavailable"}},
    {"ok": True, "result": {"model_matches": False}},
])
def test_selector_failures_are_visible_in_both_clients(request_mock, capsys, reply):
    request_mock.return_value = reply
    assert relay_cli.main(["select-model", "-a", "review", "--model", MODEL]) == 1
    captured = capsys.readouterr()
    assert captured.err and not json.loads(captured.out)["ok"]
    result = mcp_server.handle_tool_call("web_relay_select_model", {"alias": "review", "model": MODEL})
    assert result["isError"] and result["structuredContent"]["error"]


def test_poll_exposes_error_with_job_id_and_waiting_human_exit_code(request_mock):
    request_mock.return_value = {"state": "error", "job_id": "offline", "error": "profile unavailable"}
    result = mcp_server.handle_tool_call("web_relay_poll", {"job_id": "offline"})
    assert result["isError"] and result["structuredContent"]["job_id"] == "offline"
    request_mock.return_value = {"state": "waiting_human", "job_id": "offline"}
    assert relay_cli.main(["poll", "offline", "--exit-on-human"]) == 2
