"""Pure argv classification. No account probes or Codex processes."""

import sys
from pathlib import Path

import pytest

RELAY_DIR = Path(__file__).resolve().parents[1] / "mcp-servers" / "web-md-relay"
if str(RELAY_DIR) not in sys.path:
    sys.path.insert(0, str(RELAY_DIR))

from codex_account_router import parse_codex_argv  # noqa: E402


@pytest.mark.parametrize(
    "argv, expected",
    [
        (["app-server"], "app_server"),
        (["app-server", "--analytics-default-enabled"], "app_server"),
        (["app-server", "--stdio"], "app_server"),
        (["app-server", "--listen", "stdio://"], "app_server"),
        (["app-server", "--listen=stdio://"], "app_server"),
        (["app-server", "-c", 'name="daemon"', "--stdio"], "app_server"),
        (["app-server", "--listen", "unix://"], "service"),
        (["app-server", "--listen=ws://127.0.0.1:9000"], "service"),
        (["app-server", "--listen", "off"], "service"),
        (["app-server", "daemon", "start"], "service"),
        (["app-server", "daemon", "run"], "service"),
        (["remote-control"], "service"),
        (["remote-control", "--no-daemon"], "service"),
        (["remote-control", "--json", "start"], "service"),
        (["mcp-server"], "mcp_server"),
        (["-c", 'model="example"', "mcp-server"], "mcp_server"),
        (["debug", "app-server", "send-message-v2", "hello"], "exec_new"),
        (["debug", "app-server", "send-message", "--", "--help"], "exec_new"),
        (["cloud", "exec", "--env", "a", "help"], "exec_new"),
        (["exec", "app-server"], "exec_new"),
        (["review", "--", "--help"], "exec_new"),
        (["explain this project"], "interactive"),
        (["-C", "/tmp", "你好"], "interactive"),
        (["--", "prompt"], "interactive"),
        (["boguscmd", "arg1"], "unknown_subcmd"),
    ],
)
def test_inference_entrypoint(argv, expected):
    assert parse_codex_argv(argv).kind == expected


@pytest.mark.parametrize(
    "argv",
    [
        ["app-server", "--help"],
        ["app-server", "help", "daemon"],
        ["app-server", "generate-ts", "--out", "path"],
        ["app-server", "generate-json-schema", "--out", "path"],
        ["app-server", "daemon", "status"],
        ["app-server", "daemon", "stop"],
        ["app-server", "daemon", "start", "--help"],
        ["remote-control", "stop"],
        ["remote-control", "pair", "--json"],
        ["debug", "app-server", "send-message-v2", "-h"],
        ["debug", "prompt-input", "send-message"],
        ["cloud", "list"],
        ["cloud", "exec", "--help"],
        ["mcp", "list"],
        ["mcp-server", "-h"],
        ["review", "--help"],
        ["login", "status"],
    ],
)
def test_management_does_not_trigger_account_selection(argv):
    assert parse_codex_argv(argv).kind == "passthrough"


def test_desktop_launch_keeps_global_configuration():
    parsed = parse_codex_argv([
        "-C", "/tmp/project", "-c", 'model_reasoning_effort="high"',
        "app-server", "--analytics-default-enabled",
    ])
    assert (parsed.kind, parsed.subcommand) == ("app_server", "app-server")
    assert parsed.effective_cwd == "/tmp/project"
    assert (parsed.reasoning_effort, parsed.job_size) == ("high", "heavy")
