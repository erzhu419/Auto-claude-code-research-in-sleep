"""Offline regression checks for profile-scoped relay activity and dispatch."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-servers" / "web-md-relay"))

import daemon  # noqa: E402


HOME = "https://chatgpt.com/"
THREAD = HOME + "c/first"
OTHER = HOME + "c/other"


@pytest.fixture
def hub(tmp_path, monkeypatch):
    state = tmp_path / "state"
    for key in ("JOBS_DIR", "BINDINGS_FILE", "PROFILE_COOLDOWNS_FILE", "LOG_FILE", "PID_FILE", "TOKEN_FILE"):
        monkeypatch.setattr(daemon, key, state / getattr(daemon, key).name)
    monkeypatch.setattr(daemon, "STATE_DIR", state)
    monkeypatch.setattr(daemon.review_publish, "review_root", lambda **kwargs: None)
    daemon.ensure_state_dir()
    return daemon.RelayHub(token="offline")


def bind(hub, alias, url, profile="one", tab=7):
    return hub._upsert_binding(
        alias, site="gemini" if "gemini" in url else "chatgpt", client_id=profile,
        tab_id=tab, thread_url=url, model_label=daemon.CHATGPT_WEB_MODEL,
    )


@pytest.mark.parametrize("root,thread", [
    (HOME, THREAD),
    ("https://chat.openai.com/", "https://chat.openai.com/c/older"),
    (HOME + "g/g-p-test/", HOME + "g/g-p-test/c/abc"),
    ("https://gemini.google.com/app", "https://gemini.google.com/app/abc"),
    ("https://gemini.google.com/u/1/gem/xyz", "https://gemini.google.com/u/1/gem/xyz/abc"),
])
def test_specific_urls_only_no_prefix_or_stale_tab_matches(hub, root, thread):
    bind(hub, "home", root)
    bind(hub, "actual", thread + "/?ref=old", tab=8)
    bind(hub, "reused-tab", thread + "-unrelated", tab=9)
    bind(hub, "explicit", root, profile="other")
    assert hub._find_matching_binding_aliases(
        thread_url=thread + "#new", client_id="one", tab_id=9, alias="explicit",
    ) == ["explicit", "actual"]
    assert hub._find_matching_binding_aliases(thread_url=root) == []
    assert hub.bindings["actual"]["thread_url"] == thread + "/?ref=old"


@pytest.mark.parametrize("profile,tab", [
    ("one", 7), ("one", "7"), ("one", None), ("one", "bad"), ("one", True),
    (None, 7), ("", 7), ("two", 7), ("one", 8),
])
def test_home_requires_both_profile_and_tab(hub, profile, tab):
    bind(hub, "home", HOME)
    bind(hub, "unknown-profile", HOME, profile=None)
    bind(hub, "bad-tab", HOME, tab="bad")
    actual = hub._find_matching_binding_aliases(thread_url=THREAD, client_id=profile, tab_id=tab)
    assert actual == (["home"] if profile == "one" and str(tab) == "7" else [])


async def connect(hub, profile, sent, url=HOME, tab=7):
    async def receive(message):
        if message["type"] == "run_job":
            sent.append((profile, message["job_id"]))

    ws = SimpleNamespace(closed=False, send_json=AsyncMock(side_effect=receive))
    return await hub.register_extension(ws, {
        "profile_id": profile, "astra_pro_guard": True,
        "tabs": [{"tab_id": tab, "site": "chatgpt", "url": url, "title": profile}],
    })


async def submit(hub, output, **target):
    job = await hub.submit_job({
        **target, "prompt": "offline", "output_md": str(output), "include_repo_context": False,
    })
    await asyncio.sleep(0)
    return job


async def complete(hub, job, url):
    task = hub._job_tasks[job.job_id]
    await hub.handle_ext_message({
        "type": "job_event", "job_id": job.job_id, "event": "completed", "thread_url": url,
        "site": "chatgpt", "model_label": daemon.CHATGPT_WEB_MODEL, "thinking_sec": 300,
        "markdown": "Offline reply.",
    })
    await asyncio.wait_for(task, timeout=1)
    assert job.state == "done", job.error


def test_dispatch_completion_and_status_leave_other_home_bindings_idle(hub, tmp_path):
    async def scenario():
        await connect(hub, "one", [], THREAD)
        bind(hub, "working", THREAD)
        for name, profile, tab in [("same-profile", "one", 9), ("same-number", "two", 7)]:
            bind(hub, name, HOME, profile, tab)["updated_at"] = 1
        job = await submit(hub, tmp_path / "one.md", alias="working")
        for stage in ("dispatching", "done"):
            snap = hub.status_snapshot()
            assert snap["binding_activity"]["working"]["last_state"] == stage
            for alias in ("same-profile", "same-number"):
                assert "last_used_at" not in snap["bindings"][alias]
                assert snap["binding_activity"][alias] == {
                    "last_activity_at": 1, "last_job_kind": None, "last_state": None,
                }
            if stage == "dispatching":
                await complete(hub, job, THREAD)

    asyncio.run(scenario())


def test_restart_repairs_only_proven_prefix_stamps_without_rewriting_files(hub):
    for name, stamp in (("prior-use", 80), ("home", 80), ("uncertain", 79), ("explicit", 80)):
        b = bind(hub, name, HOME)
        b.update(updated_at=1, last_used_at=stamp, last_job_kind="send")
    hub._save_bindings()
    before = daemon.BINDINGS_FILE.read_bytes()
    # The newest job has a lexicographically early random ID.
    for index in range(102):
        name = f"{102-index:04}"
        job = {"job_id": name, "state": "done", "finished_at": 2}
        if index >= 100:
            alias = "explicit" if index == 101 else "prior-use"
            job.update(target={"alias": alias}, client_id="two", tab_id=1, thread_url=THREAD,
                       finished_at=80 if index == 101 else 50)
        path = daemon.JOBS_DIR / (name + ".json")
        path.write_text(json.dumps(job), encoding="utf-8")
        os.utime(path, (index + 1, index + 1))
    fresh = daemon.RelayHub(token="offline")
    activity = fresh.status_snapshot()["binding_activity"]
    assert activity["home"]["last_activity_at"] == 1
    assert activity["prior-use"]["last_activity_at"] == 50
    assert activity["uncertain"]["last_activity_at"] == 79
    assert activity["explicit"]["last_activity_at"] == 80
    assert "last_used_at" not in fresh.bindings["home"]
    assert daemon.BINDINGS_FILE.read_bytes() == before


def test_profiles_with_same_home_tab_number_dispatch_in_parallel(hub, tmp_path):
    async def scenario():
        sent = []
        for profile in ("one", "two"):
            await connect(hub, profile, sent)
            bind(hub, profile, HOME, profile)
        a = await submit(hub, tmp_path / "one.md", alias="one")
        b = await submit(hub, tmp_path / "two.md", alias="two")
        assert sent == [("one", a.job_id), ("two", b.job_id)]
        await complete(hub, b, OTHER)
        await complete(hub, a, THREAD)
        assert not hub._dispatches

    asyncio.run(scenario())


def test_conversation_reached_by_url_alias_or_tab_serializes_without_blocking_others(hub, tmp_path):
    async def scenario():
        sent = []
        await connect(hub, "one", sent, THREAD)
        await connect(hub, "two", sent, OTHER)
        bind(hub, "a", THREAD)
        bind(hub, "alias-of-a", THREAD + "/?ref=copy", "two", tab=9)
        bind(hub, "b", OTHER, "two")
        first = await submit(hub, tmp_path / "a.md", alias="a")
        alias = await submit(hub, tmp_path / "aa.md", alias="alias-of-a")
        direct = await submit(hub, tmp_path / "direct.md", tab_id=7, client_id="one")
        other = await submit(hub, tmp_path / "b.md", alias="b")
        assert sent == [("one", first.job_id), ("two", other.job_id)]
        assert direct.state == alias.state == "queued"
        await hub.cancel_job(direct.job_id)
        await complete(hub, first, THREAD)
        assert sent[-1] == ("one", alias.job_id)
        await complete(hub, alias, THREAD)
        await complete(hub, other, OTHER)
        assert not hub._dispatches and len(sent) == 3

    asyncio.run(scenario())


def test_home_to_thread_transition_keeps_same_conversation_exclusive(hub, tmp_path):
    async def scenario():
        sent = []
        client = await connect(hub, "one", sent)
        bind(hub, "new", HOME)
        first = await submit(hub, tmp_path / "one.md", alias="new")
        early = await submit(hub, tmp_path / "follow-up.md", alias="new")
        assert early.state == "queued" and early._pre_send_is_fresh
        await hub.handle_ext_message({
            "type": "job_event", "event": "progress", "job_id": first.job_id,
            "thread_url": THREAD, "state": "generating", "tab_id": 7,
        }, client=client)
        assert hub.bindings["new"]["thread_url"] == THREAD
        second = await submit(hub, tmp_path / "two.md", thread_url=THREAD + "#last")
        third = await submit(hub, tmp_path / "three.md", alias="new")
        assert second.state == third.state == "queued"
        assert sent == [("one", first.job_id)]
        await hub.cancel_job(third.job_id)
        await complete(hub, first, HOME)
        assert hub.bindings["new"]["thread_url"] == THREAD
        assert sent[-1] == ("one", early.job_id)
        assert early.target["thread_url"] == THREAD and not early._pre_send_is_fresh
        assert second.state == "queued"
        await complete(hub, early, THREAD)
        assert sent[-1] == ("one", second.job_id)
        await complete(hub, second, THREAD)

    asyncio.run(scenario())


def test_independent_threads_can_run_concurrently_in_one_profile(hub, tmp_path):
    async def scenario():
        sent = []
        client = await connect(hub, "one", sent, THREAD)
        tabs = [*client.tabs, {"tab_id": 8, "site": "chatgpt", "url": OTHER}]
        await hub.handle_ext_message({"type": "tabs_update", "tabs": tabs}, client=client)
        bind(hub, "first", THREAD)
        bind(hub, "other", OTHER, tab=8)
        a = await submit(hub, tmp_path / "a.md", alias="first")
        b = await submit(hub, tmp_path / "b.md", alias="other")
        assert sent == [("one", a.job_id), ("one", b.job_id)]
        await complete(hub, b, OTHER)
        await complete(hub, a, THREAD)

    asyncio.run(scenario())


def test_disconnected_bound_home_profile_cannot_send_to_unrelated_tab(hub, tmp_path):
    async def scenario():
        sent = []
        await connect(hub, "one", sent)
        bind(hub, "missing", HOME, "two")
        job = await submit(hub, tmp_path / "missing.md", alias="missing")
        assert job.state == "error" and sent == []

    asyncio.run(scenario())


def test_restart_reconciles_inflight_disk_receipts_only_after_start(hub):
    import json
    from relay_reviews import read_job

    daemon.JOBS_DIR.mkdir(exist_ok=True, parents=True)
    for idx, state in enumerate(("generating", "queued", "done", "cancelled", "error")):
        job_id = f"{idx:016x}"
        (daemon.JOBS_DIR / f"{job_id}.json").write_text(json.dumps({
            "job_id": job_id, "state": state, "repo_context": {"test": "keep"}}))
    other = daemon.RelayHub(token="offline")
    assert read_job("0" * 16)["state"] == "generating"
    other.mark_interrupted_jobs()
    for idx, state in enumerate(("error", "error", "done", "cancelled", "error")):
        job = read_job(f"{idx:016x}")
        assert job["state"] == state and job["repo_context"] == {"test": "keep"}
        assert ("error_code" in job) == (idx < 2)


def test_seven_independent_reviews_on_one_profile_after_fast_reply(hub, tmp_path):
    async def scenario():
        sent = []
        await connect(hub, "one", sent)
        bind(hub, "first", THREAD)
        early = await submit(hub, tmp_path / "early.md", alias="first")
        task = hub._job_tasks[early.job_id]
        await hub.handle_ext_message({
            "type": "job_event", "job_id": early.job_id, "event": "completed",
            "site": "chatgpt", "thread_url": THREAD, "model_label": daemon.CHATGPT_WEB_MODEL,
            "thinking_sec": 99, "markdown": "Short answer requiring independent verification.",
        })
        await task
        assert early.model_downgrade_severity == "suspected_fast_reply"
        assert hub.get_profile_cooldown("one", "chatgpt") is None
        sent.clear()
        jobs = []
        for i in range(7):
            alias = f"review-{i}"
            bind(hub, alias, HOME, tab=100+i)
            jobs.append(await submit(hub, tmp_path / f"{alias}.md", alias=alias))
        assert len(hub.status_snapshot()["active_jobs"]) == len(jobs) == 7
        assert sent == [("one", job.job_id) for job in jobs]
        assert all(job.expected_model == daemon.CHATGPT_WEB_MODEL and job.select_effort == "max" for job in jobs)
        for i, job in reversed(list(enumerate(jobs))):
            await complete(hub, job, HOME + f"c/independent-{i}")
        assert not hub._dispatches
        assert len({hub.bindings[f"review-{i}"]["thread_url"] for i in range(7)}) == 7

    asyncio.run(scenario())
