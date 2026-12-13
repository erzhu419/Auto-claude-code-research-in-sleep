"""Local-only recovery checks. No Git, HTTP, browser or live job store."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-servers" / "web-md-relay"))
import daemon  # noqa: E402
import relay_reviews  # noqa: E402


@pytest.fixture
def hub(tmp_path, monkeypatch):
    state = tmp_path / "state"
    for key in ("JOBS_DIR", "BINDINGS_FILE", "PROFILE_COOLDOWNS_FILE", "LOG_FILE", "PID_FILE", "TOKEN_FILE"):
        monkeypatch.setattr(daemon, key, state / getattr(daemon, key).name)
    monkeypatch.setattr(daemon, "STATE_DIR", state)
    daemon.ensure_state_dir()
    return daemon.RelayHub(token="offline")


@pytest.mark.parametrize("state", ["done", "generating"])
def test_restart_preserves_old_receipt_and_downgrade_flags(hub, state):
    job_id = "c" * 16
    flags = {
        "model_label": daemon.CHATGPT_WEB_MODEL, "turn_model_slug": "gpt-6.2-astra-pro",
        "thinking_sec": 29, "downgrade_notice": "Usage limit", "model_downgrade_suspected": True,
        "model_downgrade_severity": "confirmed", "model_downgrade_reason": "different model",
        "tab_hidden_at_submit": True, "refusal_suspected": True, "stream_stalled": True,
        "attachment_download_failed": True, "failed_downloads": [{"filename": "missing.md"}],
        "repo_context_injected": True, "repo_context": {"commit": "a" * 40},
        "last_n_turns": 3, "turns_count": 4, "user_turns_count": 2, "assistant_turns_count": 2,
        "reload": True, "reloaded": True, "scroll_to_bottom": False, "scroll_debug": {"steps": 3},
    }
    path = daemon.JOBS_DIR / f"{job_id}.json"
    path.write_text(json.dumps({"job_id": job_id, "state": state, **flags}), encoding="utf-8")
    original = path.read_bytes()
    restored = daemon.RelayHub(token="offline")
    assert path.read_bytes() == original
    public = restored.status_snapshot()["recent_jobs"][0]
    assert {k: public[k] for k in flags} == flags
    assert public["response_sha256"] is None
    restored.mark_interrupted_jobs()
    durable = json.loads(path.read_text(encoding="utf-8"))
    assert {k: durable[k] for k in flags} == flags
    assert "response_sha256" not in durable
    if state == "generating":
        assert public["error_code"] == durable["error_code"] == "daemon_restarted"
        assert public["finished_at"] == durable["finished_at"]
    else:
        assert path.read_bytes() == original


def attachment(name):
    data = name.encode("utf-8")
    return {"filename": name, "contentBase64": base64.b64encode(data).decode(),
            "fileSize": len(data), "mime": "text/markdown"}


def check_digest(out, job_id):
    job = json.loads((daemon.JOBS_DIR / f"{job_id}.json").read_text(encoding="utf-8"))
    meta = json.loads(Path(str(out) + ".meta.json").read_text(encoding="utf-8"))
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    assert meta["response_sha256"] == job["response_sha256"] == digest
    assert meta["repo_context"] == job["repo_context"]
    assert meta["job_id"] == job["job_id"] == job_id
    assert meta["response_chars"] == job["response_chars"]
    assert meta["attachment_download_failed"] == job["attachment_download_failed"]
    restored = daemon.RelayHub(token="offline")
    assert restored.jobs[job_id].to_public()["response_sha256"] == digest
    return job


@pytest.mark.parametrize("case", ["moved-head", "network", "transport", "recovered"])
@pytest.mark.parametrize("pinned", [True, False])
def test_backup_reuses_first_commit_and_preserves_primary(hub, tmp_path, monkeypatch, case, pinned):
    out = tmp_path / "answer.md"
    thread = "https://chatgpt.com/c/mock"
    url = "https://github.com/Example/Project"
    sha = "a" * 40
    pin = (url.lower(), "main", sha)
    receipt = {"repo_url": url, "branch": "main", "commit": sha, "commit_url": f"{url}/commit/{sha}",
               "push_verified": True}
    publications, sent, snapshots = [], [], []
    monkeypatch.setattr(daemon.review_publish, "review_root", lambda **kwargs: tmp_path)

    def publish(root, *, pin=None):
        assert root == tmp_path
        publications.append(pin)
        if len(publications) == 2:
            # The previous answer is recoverable even if the daemon exits here.
            snapshots.append(check_digest(out, sent[0]["job_id"]))
            if case == "moved-head":
                raise ValueError("approved commit changed")
            if case == "network":
                raise RuntimeError("push failed")
        return receipt

    async def inline(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(daemon.review_publish, "publish", publish)
    monkeypatch.setattr(daemon.asyncio, "to_thread", inline)

    async def scenario():
        async def receive(message):
            if message["type"] != "run_job":
                return
            sent.append(message)
            primary = len(sent) == 1
            if not primary and case == "transport":
                raise ConnectionError("mock browser disconnected")
            event = {
                "type": "job_event", "event": "completed", "job_id": message["job_id"],
                "site": "chatgpt", "tab_id": 7, "thread_url": thread,
                "model_label": daemon.CHATGPT_WEB_MODEL, "thinking_sec": 340 if primary else 2,
                "markdown": ("首答\n[下载](sandbox:/mnt/data/missing.md)" if primary else "new link"),
                "downloaded_files": [attachment("first.md" if primary else "missing.md")],
                "failed_downloads": [{"filename": "missing.md", "reason": "404"}] if primary else [],
            }
            await hub.handle_ext_message(event, client=client)

        ws = SimpleNamespace(closed=False, send_json=AsyncMock(side_effect=receive))
        client = await hub.register_extension(ws, {"profile_id": "offline", "astra_pro_guard": True})
        hub._upsert_binding("review", site="chatgpt", thread_url=thread, client_id="offline", tab_id=7,
                            model_label=daemon.CHATGPT_WEB_MODEL)
        req = {"prompt": "test", "alias": "review", "output_md": str(out), "repo_dir": str(tmp_path),
               "codex_review": True, "download_attachments": True, "include_frontmatter": pinned}
        if pinned:
            req.update(review_id="1" * 16, expected_repo=url, expected_commit=sha, expected_branch="main")
        job = await hub.submit_job(req)
        await asyncio.wait_for(hub._job_tasks[job.job_id], timeout=2)
        assert job.state == "done", job.error
        assert publications == [pin if pinned else None, pin]
        assert len(sent) == (1 if case in ("moved-head", "network") else 2)
        assert len(snapshots) == 1 and snapshots[0]["state"] == "dispatching"
        assert snapshots[0]["attachment_download_failed"]
        assert job.thinking_sec == 340 and job.backup_link_requested
        assert job.repo_context == receipt
        assert job.attachment_download_failed == (case != "recovered")
        body = out.read_text(encoding="utf-8")
        assert "首答" in body and "new link" not in body and body.endswith("\n")
        assert body.startswith("---\n") == pinned
        saved = check_digest(out, job.job_id)
        assert saved["response_sha256"] == job.response_sha256
        expected = {"first.md", "missing.md"} if case == "recovered" else {"first.md"}
        assert {item["name"] for item in job.downloaded_attachments} == expected
        assert {f.name for f in (tmp_path / "attachments").iterdir()} == expected
        row = {"job_id": job.job_id, "output_md": str(out), "alias": "review",
               "repo_url": url, "branch": "main", "commit": sha}
        assert relay_reviews.job_status(row)["state"] == ("done" if case == "recovered" else "unverified")
        if case == "recovered":
            # A same-length edit passes the legacy character-count heuristic.
            out.write_text(body.replace("首答", "改稿"), encoding="utf-8")
            assert relay_reviews.job_status(row)["state"] == "unverified"

    asyncio.run(scenario())
