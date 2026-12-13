"""Offline regression checks for the ChatGPT web review model contract."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-servers" / "web-md-relay"))

import daemon  # noqa: E402
import workflow_init  # noqa: E402


OLD = "6.2 Astra Pro"
MODEL = "6.3 Astra Pro"
THREAD = "https://chatgpt.com/c/existing-review"
ALIAS = "project-code-gpt"


@pytest.fixture
def hub(tmp_path, monkeypatch):
    state = tmp_path / "state"
    for key in ("JOBS_DIR", "BINDINGS_FILE", "PROFILE_COOLDOWNS_FILE", "LOG_FILE", "PID_FILE"):
        monkeypatch.setattr(daemon, key, state / getattr(daemon, key).name)
    monkeypatch.setattr(daemon, "STATE_DIR", state)
    daemon.ensure_state_dir()
    return daemon.RelayHub(token="offline")


async def bind(hub, *, guarded=True, model=OLD):
    """Simulate an existing thread and a profile without opening any sockets."""
    hello = {"profile_id": "test", "version": "1.3.22"}
    if guarded:
        hello["astra_pro_guard"] = True
    ws = SimpleNamespace(closed=False, send_json=AsyncMock())
    await hub.register_extension(ws, hello)
    hub._upsert_binding(
        ALIAS, site="chatgpt", tab_id=9, thread_url=THREAD, model_label=model, client_id="test"
    )
    sent = []

    async def receive(message):
        if message["type"] == "run_job":
            sent.append(message)
            await hub.handle_ext_message({
                "type": "job_event", "job_id": message["job_id"], "event": "completed",
                "site": "chatgpt", "tab_id": 9, "thread_url": THREAD, "model_label": MODEL,
                "thinking_sec": 300, "markdown": "Review finished.",
            })

    ws.send_json.side_effect = receive
    return sent


async def submit(hub, output, **options):
    job = await hub.submit_job({
        "alias": ALIAS, "prompt": "review", "output_md": str(output), **options,
    })
    return await hub.wait_job(job.job_id, wait_seconds=1)


@pytest.mark.parametrize("options", [{}, {"expected_model": OLD, "select_effort": "low"}])
def test_legacy_review_upgrades_on_same_thread_and_enforces_wire_model(hub, tmp_path, options):
    async def scenario():
        sent = await bind(hub)
        hub.rpc_extension = AsyncMock(return_value={"ok": True, "result": {"afterModel": MODEL}})
        first = await submit(hub, tmp_path / "one.md", **options)
        assert first.state == "done" and first.in_place_model_upgraded
        assert hub.bindings[ALIAS]["model_label"] == MODEL
        assert hub.bindings[ALIAS]["thread_url"] == THREAD
        second = await submit(hub, tmp_path / "two.md")
        assert second.state == "done" and not second.in_place_model_upgraded
        hub.rpc_extension.assert_awaited_once()
        action, params = hub.rpc_extension.await_args.args
        assert action == "select_model"
        assert (params["model"], params["effort"], params["tab_id"]) == (MODEL, "max", 9)
        assert len(sent) == 2
        for message in sent:
            assert message["target"]["thread_url"] == THREAD
            assert (message["expected_model"], message["select_effort"]) == (MODEL, "max")

    asyncio.run(scenario())


@pytest.mark.parametrize("label", [OLD, MODEL])
def test_version_number_without_extension_capability_cannot_send(hub, tmp_path, label):
    async def scenario():
        sent = await bind(hub, guarded=False, model=label)
        hub.rpc_extension = AsyncMock()
        job = await submit(hub, tmp_path / "unverified.md")
        assert job.state == "error" and "astra_pro_guard" in job.error
        hub.rpc_extension.assert_not_awaited()
        assert sent == []

    asyncio.run(scenario())


@pytest.mark.parametrize("observed", [OLD, None, "6.3 Sol Pro"])
def test_selector_success_cannot_substitute_for_verified_label(hub, tmp_path, observed):
    async def scenario():
        sent = await bind(hub)
        hub.rpc_extension = AsyncMock(return_value={
            "ok": True, "model_matches": True, "result": {"ok": True, "afterModel": observed},
        })
        job = await submit(hub, tmp_path / "wrong-model.md", expected_model=OLD)
        assert job.state == "error" and MODEL in job.error
        assert not sent
        assert hub.bindings[ALIAS]["model_label"] == OLD

    asyncio.run(scenario())


@pytest.mark.parametrize("rollover", [False, True])
def test_force_bind_cannot_replace_existing_thread_with_old_model(hub, rollover):
    async def scenario():
        await bind(hub)
        hub.rpc_extension = AsyncMock(return_value={
            "ok": True, "model_matches": True, "model_label": OLD, "site": "chatgpt",
            "url": "https://chatgpt.com/c/other", "tab_id": 10,
        })
        if rollover:
            result = await hub.rollover_alias(ALIAS, force_bind=True)
            assert result["rebound"] is False
        else:
            result = await hub.create_and_bind_thread(
                site="chatgpt", alias=ALIAS, model=OLD, effort="low", force_bind=True
            )
            assert result["bound"] is False
        assert result["needs_model_switch"] is True
        assert hub.bindings[ALIAS]["thread_url"] == THREAD
        action, params = hub.rpc_extension.await_args.args
        assert action == "open_new_thread"
        assert (params["expected_model"], params["select_model"], params["select_effort"]) == (
            MODEL, MODEL, "max",
        )

    asyncio.run(scenario())


@pytest.mark.parametrize("slug, drift", [
    ("gpt-6.2-astra-pro", True), ("gpt-6-2-astra-pro", True), ("gpt-6.3-sol-pro", True),
    ("gpt-6-pro", True), ("gpt-6.3-astra-pro", False), ("gpt-6-3-astra-pro", False),
])
def test_turn_slug_checked_even_with_matching_toolbar(slug, drift):
    suspect, severity, _ = daemon.assess_model_downgrade(
        site="chatgpt", expected_model=MODEL, actual_model_label=MODEL, turn_model_slug=slug,
        downgrade_notice=None, elapsed_sec=400, thinking_sec=300,
    )
    assert suspect is drift
    assert severity == ("confirmed" if drift else None)


@pytest.mark.parametrize("command", ["init", "record-thread"])
def test_workflow_migrates_only_chatgpt_web_model(tmp_path, monkeypatch, command):
    monkeypatch.setattr(workflow_init, "lookup_codex_project", lambda root: None)
    workflow = tmp_path / "workflow"
    workflow.mkdir()
    workflow_init.save_cfg(workflow, {
        "web_expected_model": OLD, "codex_model": "gpt-6.2-sol",
        "model_routing": {"web_reviewers": {
            "diagnosis_and_strategy": {"expected_model": OLD, "effort": "low"},
            "paper_review": {"expected_model": "Neon"},
        }},
    })
    assert workflow_init.main([command, str(tmp_path)]) == 0
    cfg = workflow_init.load_cfg(workflow)
    reviewers = cfg["model_routing"]["web_reviewers"]
    assert cfg["web_expected_model"] == reviewers["diagnosis_and_strategy"]["expected_model"] == MODEL
    assert reviewers["diagnosis_and_strategy"]["effort"] == "max"
    assert reviewers["paper_review"]["expected_model"] == "Neon"
    assert cfg["codex_model"] == "gpt-6.2-sol"


@pytest.fixture
def local_review(tmp_path, monkeypatch):
    """Run the real Git transport locally. Only the URL lookup is simulated."""
    import subprocess
    import review_publish

    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    repo = tmp_path / "project checkout"
    remote = tmp_path / "origin.git"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "--quiet", "-b", "codex/review")
    git("init", "--quiet", "--bare", str(remote))
    git("remote", "add", "origin", str(remote))
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "test")
    git("commit", "--quiet", "--allow-empty", "-m", "first")
    (repo / "private.txt").write_text("unrelated untracked file")
    events = []
    original = review_publish._git

    def simulate_origin(root, *args):
        assert root == repo
        if args[0] == "remote":
            if "--push" in args:
                return "git@github.com:team/research.git"
            return "https://ignore:secret@github.com/team/research.git"
        events.append(args[0])
        return original(root, *args)

    monkeypatch.setattr(review_publish, "_git", simulate_origin)
    return repo, remote, git, events


def test_old_mcp_and_explicit_followup_push_before_wire(hub, local_review):
    import json

    repo, _, git, events = local_review
    batch = repo / "workflow/03_diagnosis/batch_028"
    batch.mkdir(parents=True)
    (repo / "workflow/loop_state_code.json").write_text(json.dumps({
        "codex_plan": {"round": 28}, "active_batch": "03_diagnosis/batch_028",
        "steps": {"web_audit": {"alias": ALIAS, "enabled": False}, "handoff_and_push": {"auto_push": True}}
    }))

    async def scenario():
        sent = await bind(hub, model="6 Pro")
        hub.rpc_extension = AsyncMock(return_value={"ok": True, "model_label": MODEL})
        receive = hub.ext_ws.send_json.side_effect

        async def check_order(message):
            if message["type"] == "run_job":
                events.append("send")
                assert git("ls-remote", "origin", "refs/heads/codex/review").split()[0] == git("rev-parse", "HEAD")
            await receive(message)

        hub.ext_ws.send_json.side_effect = check_order
        for i, prompt in enumerate(["继续", "See https://github.com/other/source", "追问"]):
            if i == 1:
                git("commit", "--quiet", "--allow-empty", "-m", "second")
            options = {"codex_review": True, "repo_dir": str(repo)} if i else {}
            out = batch / f"review{i}.md" if not i else repo / f"review{i}.md"
            job = await submit(hub, out, prompt=prompt, include_repo_context=False, **options)
            assert job.state == "done", job.error
            sha = git("rev-parse", "HEAD")
            receipt = job.to_public()["repo_context"]
            assert job.repo_context_injected and receipt["push_verified"] and receipt["commit"] == sha
            assert receipt["branch"] == "codex/review"
            assert json.loads(Path(str(out) + ".meta.json").read_text())["repo_context"] == receipt
            assert sent[i]["expected_model"] == MODEL
            body = sent[i]["prompt"]
            assert body.startswith("[Repository Context: Repo: https://github.com/team/research |")
            assert body.endswith(prompt) and "secret" not in body
            assert f"https://github.com/team/research/commit/{sha}" in body
        assert [e for e in events if e in ("push", "ls-remote", "send")] == ["push", "ls-remote", "send"] * 3
        assert "private.txt" not in git("ls-tree", "-r", "--name-only", "HEAD")

    asyncio.run(scenario())


@pytest.mark.parametrize("case", ["rejected", "stale", "changed", "ambiguous", "detached"])
def test_publication_failure_prevents_any_web_send(hub, local_review, case, monkeypatch):
    import review_publish

    repo, remote, git, events = local_review
    if case == "rejected":
        hook = remote / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
    if case == "detached":
        git("checkout", "--detach", "--quiet")
    original = review_publish._git

    def simulate_failure(root, *args):
        if args[0] == "remote" and case == "ambiguous":
            return "https://github.com/a/b.git\nhttps://github.com/c/d.git"
        result = original(root, *args)
        if args[0] == "ls-remote":
            if case == "stale":
                return "0" * 40 + "\trefs/heads/codex/review"
            if case == "changed":
                git("commit", "--quiet", "--allow-empty", "-m", "concurrent")
        return result

    monkeypatch.setattr(review_publish, "_git", simulate_failure)

    async def scenario():
        sent = await bind(hub, model=MODEL)
        job = await submit(hub, repo / "out.md", codex_review=True, repo_dir=str(repo))
        assert job.state == "error" and not job.repo_context_injected and "secret" not in job.error
        assert not sent
        if case in {"detached", "ambiguous"}:
            assert "push" not in events

    asyncio.run(scenario())


def test_explicit_review_requires_project_and_respects_no_push(tmp_path):
    import json
    import review_publish

    with pytest.raises(ValueError, match="repo_dir"):
        review_publish.review_root(requested=True, codex_client=True, project=None, files=[], alias=ALIAS)
    wf = tmp_path / "workflow"
    wf.mkdir()
    (wf / "loop_state_code.json").write_text(json.dumps({
        "steps": {"web_audit": {"alias": ALIAS}, "handoff_and_push": {"auto_push": False}}
    }))
    with pytest.raises(ValueError, match="auto_push"):
        review_publish.review_root(requested=True, codex_client=True, project=tmp_path, files=[], alias=ALIAS)
    with pytest.raises(ValueError, match="auto_push"):
        review_publish.review_root(requested=True, codex_client=True, project=tmp_path,
                                   files=[tmp_path / "other.md"], alias="new-unbound-lane")
    assert review_publish.review_root(requested=False, codex_client=False, project=tmp_path,
                                     files=[], alias=ALIAS) is None


def test_cli_and_mcp_tag_codex_review(tmp_path, monkeypatch):
    import client_lib
    import mcp_server
    import relay_cli

    calls = []

    def fake_request(method, path, **kwargs):
        calls.append(kwargs["payload"])
        return {"job_id": "local", "state": "queued"}

    monkeypatch.setattr(client_lib, "api_request", fake_request)
    monkeypatch.setattr(mcp_server, "_codex_client", False)
    monkeypatch.setenv("CODEX_THREAD_ID", "local")
    assert relay_cli.main(["send", "--codex-review", "--repo-dir", str(tmp_path),
                           "-o", str(tmp_path / "out.md"), "-p", "review", "-a", ALIAS]) == 0
    monkeypatch.delenv("CODEX_THREAD_ID")
    monkeypatch.delenv("CODEX_SESSION_ID", raising=False)
    mcp_server.handle_rpc({"method": "initialize", "params": {"clientInfo": {"name": "codex-mcp-client"}}})
    mcp_server.handle_tool_call("web_relay_send", {
        "codex_review": True, "repo_dir": str(tmp_path), "alias": ALIAS, "output_md": str(tmp_path / "out.md")
    })
    assert len(calls) == 2
    for payload in calls:
        assert payload["codex_review"] and payload["codex_client"] and payload["repo_dir"] == str(tmp_path)


def test_run_cycle_and_stdio_mcp_against_local_relay(hub, local_review):
    """Both front ends must cross the same push barrier even on an unchanged HEAD."""
    import json
    import os

    repo, _, git, events = local_review
    relay = Path(daemon.__file__).parent
    wf = repo / "workflow"
    (wf / "batch_001").mkdir(parents=True)
    (wf / "loop_state_code.json").write_text(json.dumps({
        "loop_type": "code", "active_batch": "batch_001", "current_round": 1, "codex_plan": {"round": 1},
        "steps": {"web_audit": {"alias": ALIAS, "enabled": True, "expected_model": OLD},
                  "handoff_and_push": {"auto_push": True}},
    }))

    async def scenario():
        sent = await bind(hub, model=MODEL)
        hub.ext_ws.close = AsyncMock()
        server = daemon.RelayServer(hub, host="127.0.0.1", port=0)
        await server.start()
        env = dict(os.environ, HOME=str(repo.parent), WEB_MD_RELAY_HOST="127.0.0.1",
                   WEB_MD_RELAY_PORT=str(server.port), WEB_MD_RELAY_TOKEN="offline",
                   WEB_MD_RELAY_NO_AUTOSTART="1", PYTHONDONTWRITEBYTECODE="1")

        async def run(*cmd, data=b""):
            proc = await asyncio.create_subprocess_exec(
                sys.executable, *cmd, cwd=repo.parent, env=env, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            out, err = await asyncio.wait_for(proc.communicate(data), timeout=15)
            assert proc.returncode == 0, (out, err)
            return json.loads(out)

        try:
            cycle = await run(relay / "loop_controller.py", "run-cycle", repo, "--loop-type", "code",
                              "--skip-codex", "--web-prompt", "first")
            assert cycle["repo_context"]["push_verified"]
            request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "web_relay_send", "arguments": {
                    "codex_review": True, "repo_dir": str(repo), "alias": ALIAS,
                    "prompt": "second", "output_md": str(repo / "second.md"), "include_repo_context": False,
                }
            }}
            rpc = await run(relay / "mcp_server.py", data=(json.dumps(request) + "\n").encode())
            assert not rpc["result"]["isError"], rpc
            job = await hub.wait_job(rpc["result"]["structuredContent"]["job_id"], wait_seconds=3)
            assert job.state == "done" and job.repo_context == cycle["repo_context"]
            assert events.count("push") == events.count("ls-remote") == len(sent) == 2
            for wire, question in zip(sent, ("first", "second")):
                assert wire["prompt"].endswith(question)
                assert git("rev-parse", "HEAD") in wire["prompt"]
                assert (wire["expected_model"], wire["select_effort"]) == (MODEL, "max")
        finally:
            await server.stop()

    asyncio.run(scenario())


def test_reserved_review_pins_branch_and_deduplicates_before_send(hub, local_review):
    repo, _, git, events = local_review

    async def scenario():
        sent = await bind(hub, model=MODEL)
        packet = {"codex_review": True, "repo_dir": str(repo), "review_id": "a" * 16,
                  "expected_branch": "codex/review", "expected_repo": "https://github.com/team/research",
                  "expected_commit": git("rev-parse", "HEAD")}
        first = await submit(hub, repo / "scope.md", **packet)
        assert first.state == "done" and first.job_id == packet["review_id"]
        with pytest.raises(ValueError, match="already reserved"):
            await submit(hub, repo / "second.md", **packet)
        assert len(sent) == 1 and events.count("push") == 1
        for i, (key, value) in enumerate([("expected_commit", "0" * 40),
                                          ("expected_branch", "wrong"),
                                          ("expected_repo", "https://github.com/team/different")]):
            packet.update(review_id=str(i) * 16)
            failed = await submit(hub, repo / f"stale{i}.md", **{**packet, key: value})
            assert failed.state == "error" and "changed in queue" in failed.error
        assert len(sent) == 1 and events.count("push") == 1

    asyncio.run(scenario())


def test_fast_reply_is_local_preserves_capable_profile_and_prior_quota(hub, tmp_path):
    import json
    import time

    async def scenario():
        await bind(hub, model=MODEL)
        cap = hub.ext_clients["test"]
        cap.tabs = [{"site": "chatgpt", "tab_id": 9, "url": THREAD}]
        await hub.register_extension(SimpleNamespace(closed=False, send_json=AsyncMock()),
                                     {"profile_id": "limited", "astra_pro_guard": True})
        hub.ext_clients["limited"].tabs = [{"site": "chatgpt", "tab_id": 9, "url": "https://chatgpt.com/"}]
        hub._record_profile_model("limited", "chatgpt", requested_model=MODEL, actual_model="6 Pro", model_matches=False)
        job = daemon.RelayJob(job_id="fedcba9876543210", kind="send", state="generating",
            created_at=time.time()-167, updated_at=time.time(), target={"alias": ALIAS, "site": "chatgpt", "tab_id": 9},
            prompt="review candidate " * 30, mode="auto", attachment_paths=[], output_md=str(tmp_path / "fast.md"),
            timeout_sec=1800, stable_sec=6, site="chatgpt", tab_id=9, expected_model=MODEL, select_effort="max")
        hub.jobs[job.job_id] = job
        await hub._on_job_event({"type": "job_event", "event": "completed", "job_id": job.job_id, "site": "chatgpt",
                                 "tab_id": 9, "model_label": MODEL, "markdown": "Verify this reply."}, client=cap)
        assert job.model_downgrade_suspected and job.model_downgrade_severity == "suspected_fast_reply"
        assert not job.failover_recommended and not hub.get_profile_cooldown("test", "chatgpt")
        assert hub._pick_client(site="chatgpt", preferred_model=MODEL) is cap
        assert hub.find_alternate_profiles("chatgpt", preferred_model=MODEL)[0] == "test"
        hub.mark_profile_cooldown("test", "chatgpt", severity="confirmed", reason="manual")
        hub.mark_profile_cooldown("test", "chatgpt", severity="suspected_fast_reply")
        assert hub.get_profile_cooldown("test", "chatgpt")["reason"] == "manual"
        records = json.loads(daemon.PROFILE_COOLDOWNS_FILE.read_text())
        records["limited::chatgpt"] = {**records["test::chatgpt"], "client_id": "limited",
                                         "severity": "suspected_fast_reply"}
        daemon.PROFILE_COOLDOWNS_FILE.write_text(json.dumps(records))
        loaded = daemon.RelayHub(token="fake")
        assert loaded.get_profile_cooldown("test", "chatgpt")["severity"] == "confirmed"
        assert not loaded.get_profile_cooldown("limited", "chatgpt")

    asyncio.run(scenario())


def test_cached_model_miss_still_checks_current_selector(hub, tmp_path):
    async def scenario():
        sent = await bind(hub, model=OLD)
        hub._record_profile_model("test", "chatgpt", requested_model=MODEL, actual_model=OLD, model_matches=False)
        assert hub._profile_model_affinity("test", "chatgpt", MODEL) == 0
        hub.rpc_extension = AsyncMock(return_value={"ok": True, "result": {"afterModel": MODEL}})
        job = await submit(hub, tmp_path / "verified.md", expected_model=MODEL)
        assert job.state == "done" and job.in_place_model_upgraded and len(sent) == 1
        with pytest.raises(ValueError, match="conflicts"):
            hub.resolve_target({"alias": ALIAS, "client_id": "not-owner"})
        with pytest.raises(RuntimeError, match="disconnected"):
            hub._pick_client(client_id="not-owner", site="chatgpt")
    asyncio.run(scenario())


def test_thread_length_warning_does_not_cool_profile():
    fields = dict(site="chatgpt", expected_model=MODEL, actual_model_label=MODEL, turn_model_slug=None,
                  thinking_sec=300, elapsed_sec=400)
    assert not daemon.assess_model_downgrade(**fields, downgrade_notice="已达到此对话的长度上限")[0]
    assert daemon.assess_model_downgrade(**fields, downgrade_notice="已达到模型额度上限")[1] == "confirmed"


def test_git_preflight_reports_state_without_writing(local_review):
    import review_publish
    repo, _, git, _ = local_review
    initial = git("rev-parse", "HEAD")
    state = review_publish.preflight(repo)
    assert state["ok"] and state["commit"] == initial and state["remote_write_access"] == "untested"
    lock = Path(state["git_dir"]) / "index.lock"
    lock.write_text("synthetic owner")
    assert "index.lock exists" in review_publish.preflight(repo)["commit_checks"]
    assert lock.read_text() == "synthetic owner" and initial == git("rev-parse", "HEAD")


@pytest.mark.parametrize("error,category", [("Read-only file system", "Local filesystem"),
    ("fatal: Authentication failed", "Remote authentication"), ("non-fast-forward", "Remote branch advanced"),
    ("protected branch", "Remote branch policy"), ("index.lock: File exists", "Git index is locked")])
def test_git_failure_diagnostics_never_echo_credentials(monkeypatch, tmp_path, error, category):
    import review_publish
    monkeypatch.setattr(review_publish.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=1, stderr=error+" https://user:SECRET@example.invalid", stdout="SECRET"))
    with pytest.raises(RuntimeError, match=category) as caught:
        review_publish._git(tmp_path, "push")
    assert "SECRET" not in str(caught.value)


@pytest.mark.parametrize("mode,requests", [("restored", 2), ("still_missing", 1), ("after_upload", 1), ("wrong_model", 1), ("twice", 2)])
def test_model_unknown_retry_only_before_any_submission(hub, tmp_path, mode, requests):
    async def scenario():
        await bind(hub, model=MODEL)
        client = hub.ext_clients["test"]
        verified = OLD if mode == "still_missing" else MODEL
        hub.rpc_extension = AsyncMock(return_value={"ok": True, "result": {"afterModel": verified}})
        packets = []
        file = tmp_path / "source.md"
        file.write_text("Only the approved material.")
        async def simulate(message):
            if message["type"] != "run_job":
                return
            packets.append(message)
            base = dict(type="job_event", site="chatgpt", job_id=message["job_id"])
            if len(packets) == 2 and mode == "restored":
                await hub._on_job_event(dict(base, event="completed", markdown="Result", model_label=MODEL,
                                             thinking_sec=340), client=client)
                return
            if mode == "after_upload":
                await hub._on_job_event(dict(base, event="progress", state="sending"), client=client)
            observed = OLD if mode == "wrong_model" else None
            await hub._on_job_event(dict(base, event="failed", error_code="model_mismatch", model_label=observed,
                error=f"Requested {MODEL}, active {observed or 'unknown'}. Nothing sent."), client=client)
        client.ws.send_json.side_effect = simulate
        job = await hub.submit_job({"alias": ALIAS, "prompt": "review", "output_md": str(tmp_path / "out.md"),
                                    "expected_model": MODEL, "md_files": [str(file)]})
        done = await hub.wait_job(job.job_id, wait_seconds=4)
        assert done.state == ("done" if mode == "restored" else "error"), done.error
        assert len(packets) == requests
        if requests == 2:
            assert packets[0] == packets[1] and packets[0]["attachments"]
        assert hub.rpc_extension.await_count == int(mode in ("restored", "still_missing", "twice"))
    asyncio.run(scenario())
