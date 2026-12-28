"""Fresh CLI quota recovery with disposable accounts and a local fake executable."""

import hashlib
import json
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

RELAY = Path(__file__).resolve().parents[1] / "mcp-servers" / "web-md-relay"
if str(RELAY) not in sys.path:
    sys.path.insert(0, str(RELAY))
import codex_account_router as router  # noqa: E402


_FAKE = r"""
import hashlib, json, os, signal, sys, time
from pathlib import Path

assert "app-server" not in sys.argv, "unexpected probe"
alias = Path(os.environ["CODEX_HOME"]).name
case = os.environ["SCENARIO"]
prompt = b"" if case == "open-stdin" else sys.stdin.buffer.read()
with open("calls", "a") as fh:
    print(alias, hashlib.sha256(prompt).hexdigest(), file=fh)

def send(kind, **fields):
    print(json.dumps(dict(type=kind, **fields)), flush=True)

if case == "open-stdin":
    print("ok")
    sys.exit()
if "--json" not in sys.argv:
    if alias == "blue":
        if case == "plain-work":
            print("tool started", flush=True)
        print("ERROR: You've hit your usage limit.", file=sys.stderr)
        sys.exit(7)
    print("ok")
    sys.exit()

send("thread.started", thread_id="thread-" + alias)
send("turn.started")
if case == "content":
    send("item.completed", item={"type":"agent_message", "text":"You've hit your usage limit."})
    sys.exit(1)
if alias == "blue" or case == "all":
    if case == "warning":
        print("WARNING: temporary option", file=sys.stderr)
    if case == "work":
        send("item.started", item={"type":"command_execution"})
    if case == "large":
        print("x"*180000, file=sys.stderr, flush=True)
    if case == "unexpected":
        send("unknown.event")
    if case == "interrupt":
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
        print("ERROR: You've hit your usage limit.", file=sys.stderr, flush=True)
        Path("ready").touch()
        time.sleep(10)
    if case == "other":
        send("turn.failed", error={"message":"429 too many requests"})
    elif case == "transient":
        send("error", message="usage_limit_reached", willRetry=True)
    else:
        send("error", message="You've hit your usage limit.")
        send("turn.failed", error={"code":"usage_limit_reached","resetsAt":int(time.time())+30})
    sys.exit(0 if case=="zero" else 7)
send("item.completed", item={"type":"agent_message","text":"ok"})
send("turn.completed")
"""


def _setup(tmp_path, scenario, *, count=2, strict=False):
    pool = tmp_path / "pool"
    binary = tmp_path / "fake"
    binary.write_text(f"#!{sys.executable}\n" + _FAKE)
    binary.chmod(0o700)
    entries = {}
    now = time.time()
    for alias in ("blue", "red", "green", "gray")[:count]:
        home = pool / alias
        home.mkdir(parents=True)
        (home / "auth.json").write_text("{}")
        entries[alias] = router.AccountSnapshot(
            alias=alias, codex_home=str(home), email=alias + "@example.test",
            account_id="account-" + alias, plan_type="pro", ordinary_usage_allowed=True,
            primary_used_pct=2.0, primary_window_mins=10080, primary_resets_at=int(now + 86400),
            fetched_at=now,
        ).to_dict()
    router.set_manual_override("blue", accounts_root=pool, mode="strict" if strict else "priority")
    state = router.get_state_dir(pool)
    (state / "quota_cache.json").write_text(json.dumps({"entries": entries, "generations": {}}))
    env = {"CODEX_REAL_BIN": str(binary), "HOME": str(tmp_path), "SCENARIO": scenario,
           "CODEX_ACCOUNTS_ROOT": str(pool), "PATH": str(tmp_path)}
    return env


def _invoke(tmp_path, env, *args, prompt=b"test"):
    result = subprocess.run(
        [sys.executable, "-B", str(RELAY / "codex_routed_bin.py"), *args],
        cwd=tmp_path, env=env, input=prompt, capture_output=True, timeout=8,
    )
    state = router.get_state_dir(tmp_path / "pool")
    assert json.loads((state / "reservations.json").read_text()) == {}
    assert not (state / "consume_tx.json").exists()
    calls = (tmp_path / "calls").read_text().splitlines()
    assert all(row.split()[1] == hashlib.sha256(prompt).hexdigest() for row in calls)
    return result, [row.split()[0] for row in calls]


@pytest.mark.parametrize("scenario", ["quota", "zero", "ephemeral", "warning"])
def test_rejected_turn_replays_exact_prompt_and_only_exposes_final_thread(tmp_path, scenario):
    env = _setup(tmp_path, scenario)
    opts = ["--ephemeral"] if scenario == "ephemeral" else []
    payload = b"private marker\n" * 20000
    result, calls = _invoke(tmp_path, env, "exec", "--json", *opts, "-", prompt=payload)
    assert result.returncode == 0 and calls == ["blue", "red"], result.stderr
    assert b"private marker" not in result.stderr and b"usage limit" not in result.stderr
    events = [json.loads(x) for x in result.stdout.splitlines()]
    assert [x["type"] for x in events] == ["thread.started", "turn.started", "item.completed", "turn.completed"]
    assert events[0]["thread_id"] == "thread-red"
    root = tmp_path / "pool"
    assert router.lookup_thread_account("thread-blue", accounts_root=root) is None
    pinned = router.lookup_thread_account("thread-red", accounts_root=root)
    if opts:
        assert pinned is None
    else:
        assert pinned["alias"] == "red"
    holds = json.loads((router.get_state_dir(root) / "quota_exhausted.json").read_text())
    assert time.time() < holds["blue"]["until"] <= time.time() + 31


@pytest.mark.parametrize("scenario", ["work", "other", "unexpected", "content", "transient", "large"])
def test_no_replay_after_activity_or_unconfirmed_error(tmp_path, scenario):
    env = _setup(tmp_path, scenario)
    result, calls = _invoke(tmp_path, env, "exec", "--json", "-")
    assert result.returncode and calls == ["blue"]
    assert b"thread-blue" in result.stdout
    assert (router.get_state_dir(tmp_path / "pool") / "quota_exhausted.json").exists() == (
        scenario in ("work", "unexpected", "large")
    )


@pytest.mark.parametrize("count, strict, attempts", [(1, False, 1), (2, True, 1), (4, False, 3)])
def test_failure_is_bounded_and_strict_pin_never_spills(tmp_path, count, strict, attempts):
    env = _setup(tmp_path, "all", count=count, strict=strict)
    result, calls = _invoke(tmp_path, env, "exec", "--json", "-")
    assert result.returncode == 7 and len(set(calls)) == len(calls) == attempts
    assert result.stdout.count(b"turn.failed") == 1
    assert result.stdout.count(b"thread.started") == 1
    assert b"thread-" + calls[-1].encode() in result.stdout


@pytest.mark.parametrize("case, retry", [("plain", True), ("plain-work", False)])
def test_plain_stderr_rejection_only_when_no_output(tmp_path, case, retry):
    result, calls = _invoke(tmp_path, _setup(tmp_path, case), "exec", "-")
    assert calls == (["blue", "red"] if retry else ["blue"])
    assert result.stdout == (b"ok\n" if retry else b"tool started\n")
    assert result.returncode == (0 if retry else 7)


def test_resume_never_changes_thread_home(tmp_path):
    env = _setup(tmp_path, "quota")
    pool = tmp_path / "pool"
    router.remember_thread_account("safe", alias="blue", codex_home=str(pool / "blue"), accounts_root=pool)
    result, calls = _invoke(tmp_path, env, "exec", "resume", "safe", "--json", "-")
    assert result.returncode == 7 and calls == ["blue"]


def test_positional_prompt_does_not_wait_for_stdin_eof(tmp_path):
    env = _setup(tmp_path, "open-stdin")
    with subprocess.Popen(
        [sys.executable, "-B", str(RELAY / "codex_routed_bin.py"), "exec", "hello"],
        cwd=tmp_path, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as proc:
        assert proc.wait(timeout=3) == 0
        assert proc.stdout.read() == b"ok\n"


def test_user_interrupt_never_retries_a_quota_diagnostic(tmp_path):
    env = _setup(tmp_path, "interrupt")
    with subprocess.Popen(
        [sys.executable, "-B", str(RELAY / "codex_routed_bin.py"), "exec", "--json", "-"],
        cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as proc:
        deadline = time.monotonic() + 5
        while not (tmp_path / "ready").exists() and time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.02)
        assert (tmp_path / "ready").exists()
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=3) == 128 + signal.SIGTERM
    assert len((tmp_path / "calls").read_text().splitlines()) == 1


def test_loop_controller_run_codex_midrun_quota_exhaustion_auto_switches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mid-run usage_limit_reached in loop_controller.run-codex auto-switches to another account when read-only
    or when workspace files are untouched, and preserves partial edits when workspace-write already modified files."""
    import loop_controller  # noqa: E402

    proj = tmp_path / "proj"
    proj.mkdir()
    subprocess.run(["git", "-C", str(proj), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(proj), "config", "user.email", "t@example.test"], check=True)
    subprocess.run(["git", "-C", str(proj), "config", "user.name", "Test"], check=True)
    (proj / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(proj), "add", "app.py"], check=True)
    subprocess.run(["git", "-C", str(proj), "commit", "-q", "-m", "init"], check=True)

    pool = tmp_path / "pool"
    entries = {}
    now = time.time()
    for alias in ("acct-a", "acct-b"):
        home = pool / alias
        home.mkdir(parents=True)
        (home / "auth.json").write_text("{}", encoding="utf-8")
        entries[alias] = router.AccountSnapshot(
            alias=alias,
            codex_home=str(home),
            email=f"{alias}@example.test",
            account_id=f"aid-{alias}",
            plan_type="pro",
            ordinary_usage_allowed=True,
            primary_used_pct=10.0 if alias == "acct-a" else 20.0,
            primary_window_mins=10080,
            primary_resets_at=int(now + 86400),
            fetched_at=now,
        ).to_dict()
    router.set_manual_override("acct-a", accounts_root=pool, mode="priority")
    state_dir = router.get_state_dir(pool)
    (state_dir / "quota_cache.json").write_text(json.dumps({"entries": entries, "generations": {}}), encoding="utf-8")

    # Fake codex binary: acct-a emits tool work (so codex_routed_bin cannot pre-work replay),
    # optionally mutates app.py when MUTATE=1, then hits usage_limit_reached; acct-b succeeds.
    fake_bin = tmp_path / "fake_codex"
    fake_bin.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "alias = Path(os.environ['CODEX_HOME']).name\n"
        "_ = sys.stdin.buffer.read()\n"
        "out_p = sys.argv[sys.argv.index('-o') + 1] if '-o' in sys.argv else None\n"
        "with open(os.environ['LOG_FILE'], 'a', encoding='utf-8') as fh:\n"
        "    fh.write(alias + '\\n')\n"
        "print(json.dumps({'type': 'thread.started', 'thread_id': 'tid-' + alias}), flush=True)\n"
        "print(json.dumps({'type': 'turn.started'}), flush=True)\n"
        "print(json.dumps({'type': 'item.started', 'item': {'type': 'command_execution'}}), flush=True)\n"
        "if alias == 'acct-a':\n"
        "    if os.environ.get('MUTATE') == '1':\n"
        "        Path(os.environ['PROJ_DIR'], 'app.py').write_text('x = 2\\n', encoding='utf-8')\n"
        "    print(json.dumps({'type': 'error', 'message': \"You've hit your usage limit.\"}), flush=True)\n"
        "    print(json.dumps({'type': 'turn.failed', 'error': {'code': 'usage_limit_reached'}}), flush=True)\n"
        "    sys.exit(7)\n"
        "if out_p:\n"
        "    Path(out_p).write_text('PASS from ' + alias + '\\n', encoding='utf-8')\n"
        "print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'PASS'}}), flush=True)\n"
        "print(json.dumps({'type': 'turn.completed'}), flush=True)\n",
        encoding="utf-8",
    )
    fake_bin.chmod(0o700)

    log_file = tmp_path / "invocations.log"
    prompt_file = tmp_path / "prompt.md"
    prompt_file.write_text("Audit this repository in English.\n", encoding="utf-8")
    out_md = tmp_path / "audit_out.md"

    monkeypatch.setenv("CODEX_REAL_BIN", str(fake_bin))
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(pool))
    monkeypatch.setenv("LOG_FILE", str(log_file))
    monkeypatch.setenv("PROJ_DIR", str(proj))
    monkeypatch.delenv("CODEX_ROUTER_DISABLED", raising=False)
    monkeypatch.setattr(router, "probe_account", lambda alias, home, timeout=20.0: router.AccountSnapshot.from_dict(entries[alias]))

    assert loop_controller.main(["configure", str(proj), "--loop-type", "code", "--max-rounds", "5"]) == 0
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r1"]) == 0

    # 1. Read-only audit: acct-a exhausts mid-run AFTER tool start -> automatically switches to acct-b and succeeds!
    monkeypatch.setenv("MUTATE", "0")
    rc_ro = loop_controller.main([
        "run-codex", str(proj), "--loop-type", "code",
        "--prompt-file", str(prompt_file), "-o", str(out_md),
        "--sandbox", "read-only",
    ])
    assert rc_ro == 0
    assert log_file.read_text(encoding="utf-8").splitlines() == ["acct-a", "acct-b"]
    assert "PASS from acct-b" in out_md.read_text(encoding="utf-8")

    # 2. Workspace-write that already mutated app.py before hitting usage_limit_reached:
    #    MUST NOT blindly replay over partial edits, and MUST mark acct-a exhausted so next call goes straight to acct-b!
    (state_dir / "quota_exhausted.json").unlink(missing_ok=True)
    log_file.unlink()
    monkeypatch.setenv("MUTATE", "1")
    rc_ww = loop_controller.main([
        "run-codex", str(proj), "--loop-type", "code",
        "--prompt-file", str(prompt_file), "-o", str(out_md),
        "--sandbox", "workspace-write",
    ])
    assert rc_ww == 7
    assert log_file.read_text(encoding="utf-8").splitlines() == ["acct-a"]
    assert (proj / "app.py").read_text(encoding="utf-8") == "x = 2\n"
    assert router.is_alias_quota_exhausted(pool, "acct-a") is True

    # Immediate follow-up call automatically lands on acct-b without touching exhausted acct-a!
    rc_next = loop_controller.main([
        "run-codex", str(proj), "--loop-type", "code",
        "--prompt-file", str(prompt_file), "-o", str(out_md),
        "--sandbox", "workspace-write",
    ])
    assert rc_next == 0
    assert log_file.read_text(encoding="utf-8").splitlines() == ["acct-a", "acct-b"]


def test_free_plan_skipped_for_paid_model_and_unsupported_auto_failover(tmp_path: Path) -> None:
    """Free-plan accounts are skipped proactively for paid models (e.g. gpt-6.3-astra),
    and unknown-plan model-unsupported errors fail over cleanly without marking quota exhausted."""
    pool = tmp_path / "pool"
    now = time.time()
    entries = {}
    for alias, plan, used, resets in (
        ("free-acct", "free", 20.0, int(now + 3600)),
        ("pro-acct", "pro", 45.0, int(now + 86400)),
    ):
        home = pool / alias
        home.mkdir(parents=True)
        (home / "auth.json").write_text("{}", encoding="utf-8")
        entries[alias] = router.AccountSnapshot(
            alias=alias, codex_home=str(home), email=f"{alias}@example.test",
            account_id=f"aid-{alias}", plan_type=plan, ordinary_usage_allowed=True,
            primary_used_pct=used, primary_window_mins=10080, primary_resets_at=resets,
            fetched_at=now,
        ).to_dict()
    router.set_manual_override("free-acct", accounts_root=pool, mode="priority")
    state = router.get_state_dir(pool)
    state.mkdir(parents=True, exist_ok=True)
    (state / "quota_cache.json").write_text(json.dumps({"entries": entries, "generations": {}}), encoding="utf-8")

    fake = tmp_path / "fake_codex"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "from pathlib import Path\n"
        "assert 'app-server' not in sys.argv, 'unexpected probe'\n"
        "_ = sys.stdin.buffer.read()\n"
        "alias = Path(os.environ['CODEX_HOME']).name\n"
        "with open('calls', 'a') as fh: print(alias, file=fh)\n"
        "if alias == 'unknown-plan':\n"
        "    print(\"ERROR: The 'gpt-6.3-astra' model is not supported when using Codex with a ChatGPT account.\", file=sys.stderr)\n"
        "    sys.exit(1)\n"
        "print('ok-' + alias)\n",
        encoding="utf-8",
    )
    fake.chmod(0o700)
    env = {"CODEX_REAL_BIN": str(fake), "HOME": str(tmp_path), "CODEX_ACCOUNTS_ROOT": str(pool), "PATH": str(tmp_path)}

    # 1a. Baseline: without a paid model flag, priority-pinned free-acct IS selected
    r0 = subprocess.run(
        [sys.executable, "-B", str(RELAY / "codex_routed_bin.py"), "exec", "-"],
        cwd=tmp_path, env=env, input=b"hello", capture_output=True, timeout=8,
    )
    assert r0.returncode == 0, r0.stderr
    assert r0.stdout == b"ok-free-acct\n"
    assert (tmp_path / "calls").read_text().splitlines() == ["free-acct"]

    # 1b. Proactive skip: with -m gpt-6.3-astra, free-acct is skipped in favor of pro-acct even under priority override
    (state / "quota_cache.json").write_text(json.dumps({"entries": entries, "generations": {}}), encoding="utf-8")
    (tmp_path / "calls").unlink()
    r1 = subprocess.run(
        [sys.executable, "-B", str(RELAY / "codex_routed_bin.py"), "exec", "-m", "gpt-6.3-astra", "-"],
        cwd=tmp_path, env=env, input=b"hello", capture_output=True, timeout=8,
    )
    assert r1.returncode == 0, r1.stderr
    assert r1.stdout == b"ok-pro-acct\n"
    assert (tmp_path / "calls").read_text().splitlines() == ["pro-acct"]

    # 2. Unknown plan_type failing with "model is not supported" fails over cleanly without marking quota exhausted
    unk_home = pool / "unknown-plan"
    unk_home.mkdir(parents=True)
    (unk_home / "auth.json").write_text("{}", encoding="utf-8")
    entries["unknown-plan"] = router.AccountSnapshot(
        alias="unknown-plan", codex_home=str(unk_home), email="unk@example.test",
        account_id="aid-unk", plan_type=None, ordinary_usage_allowed=True,
        primary_used_pct=15.0, primary_window_mins=10080, primary_resets_at=int(now + 3600),
        fetched_at=now,
    ).to_dict()
    router.set_manual_override("unknown-plan", accounts_root=pool, mode="priority")
    (state / "quota_cache.json").write_text(json.dumps({"entries": entries, "generations": {}}), encoding="utf-8")
    (tmp_path / "calls").unlink()

    r2 = subprocess.run(
        [sys.executable, "-B", str(RELAY / "codex_routed_bin.py"), "exec", "-m", "gpt-6.3-astra", "-"],
        cwd=tmp_path, env=env, input=b"hello", capture_output=True, timeout=8,
    )
    assert r2.returncode == 0, r2.stderr
    assert r2.stdout == b"ok-pro-acct\n"
    assert (tmp_path / "calls").read_text().splitlines() == ["unknown-plan", "pro-acct"]
    assert not router.is_alias_quota_exhausted(pool, "unknown-plan")


def test_plain_exec_startup_banner_preserves_failover_and_post_work_marks_exhausted(tmp_path: Path) -> None:
    """Real non-JSON codex exec startup banners must not kill pre-work failover, and post-work
    explicit CLI `ERROR:` quota diagnostics must still record quota_exhausted without replaying."""
    pool = tmp_path / "pool"
    now = time.time()
    entries = {}
    for alias in ("blue", "red"):
        home = pool / alias
        home.mkdir(parents=True)
        (home / "auth.json").write_text("{}", encoding="utf-8")
        entries[alias] = router.AccountSnapshot(
            alias=alias, codex_home=str(home), email=f"{alias}@example.test",
            account_id=f"aid-{alias}", plan_type="pro", ordinary_usage_allowed=True,
            primary_used_pct=5.0, primary_window_mins=10080, primary_resets_at=int(now + 86400),
            fetched_at=now,
        ).to_dict()
    router.set_manual_override("blue", accounts_root=pool, mode="priority")
    state = router.get_state_dir(pool)
    (state / "quota_cache.json").write_text(json.dumps({"entries": entries, "generations": {}}), encoding="utf-8")

    fake = tmp_path / "fake_plain"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "from pathlib import Path\n"
        "assert 'app-server' not in sys.argv, 'unexpected probe'\n"
        "prompt = sys.stdin.buffer.read().decode('utf-8', errors='replace')\n"
        "alias = Path(os.environ['CODEX_HOME']).name\n"
        "mode = os.environ['MODE']\n"
        "with open('calls', 'a') as fh: print(alias, file=fh)\n"
        "banner = (\n"
        "    'OpenAI Codex v0.177.3\\n'\n"
        "    '--------\\n'\n"
        "    'workdir: /tmp/demo\\n'\n"
        "    'model: gpt-6.3-astra\\n'\n"
        "    'provider: openai\\n'\n"
        "    'approval: on-request\\n'\n"
        "    'sandbox: read-only\\n'\n"
        "    'reasoning effort: ultra\\n'\n"
        "    'reasoning summaries: none\\n'\n"
        "    'session id: 01a2ba2b-5680-7923-8a75-ce201b19cdfb\\n'\n"
        "    '--------\\n'\n"
        ")\n"
        "sys.stderr.write(banner); sys.stderr.flush()\n"
        "if alias == 'blue':\n"
        "    if mode == 'post_work_quota':\n"
        "        print('tool output line', flush=True)\n"
        "        sys.stderr.write(\"ERROR: You've hit your usage limit.\\n\")\n"
        "        sys.exit(7)\n"
        "    if mode == 'prompt_echo_only':\n"
        "        sys.stderr.write('user\\n' + prompt + '\\n')\n"
        "        sys.exit(3)\n"
        "    sys.stderr.write(\"ERROR: You've hit your usage limit.\\n\")\n"
        "    sys.exit(7)\n"
        "print('ok-' + alias, flush=True)\n",
        encoding="utf-8",
    )
    fake.chmod(0o700)
    base_env = {"CODEX_REAL_BIN": str(fake), "HOME": str(tmp_path), "CODEX_ACCOUNTS_ROOT": str(pool), "PATH": str(tmp_path)}

    # 1. Pre-work failure right after standard banner -> replays cleanly on red and marks blue exhausted
    r1 = subprocess.run(
        [sys.executable, "-B", str(RELAY / "codex_routed_bin.py"), "exec", "-m", "gpt-6.3-astra", "-"],
        cwd=tmp_path, env={**base_env, "MODE": "pre_work_quota"}, input=b"run audit", capture_output=True, timeout=8,
    )
    assert r1.returncode == 0, r1.stderr
    assert r1.stdout == b"ok-red\n"
    assert (tmp_path / "calls").read_text().splitlines() == ["blue", "red"]
    assert router.is_alias_quota_exhausted(pool, "blue") is True

    # 2. Post-work quota failure -> MUST NOT replay, MUST still record quota_exhausted for blue
    (state / "quota_exhausted.json").unlink(missing_ok=True)
    (state / "quota_cache.json").write_text(json.dumps({"entries": entries, "generations": {}}), encoding="utf-8")
    (tmp_path / "calls").unlink()
    r2 = subprocess.run(
        [sys.executable, "-B", str(RELAY / "codex_routed_bin.py"), "exec", "-m", "gpt-6.3-astra", "-"],
        cwd=tmp_path, env={**base_env, "MODE": "post_work_quota"}, input=b"run audit", capture_output=True, timeout=8,
    )
    assert r2.returncode == 7
    assert (tmp_path / "calls").read_text().splitlines() == ["blue"]
    assert router.is_alias_quota_exhausted(pool, "blue") is True

    # 3. Echoed prompt containing `ERROR: You've hit your usage limit.` must NOT falsely mark exhausted
    (state / "quota_exhausted.json").unlink(missing_ok=True)
    (state / "quota_cache.json").write_text(json.dumps({"entries": entries, "generations": {}}), encoding="utf-8")
    (tmp_path / "calls").unlink()
    r3 = subprocess.run(
        [sys.executable, "-B", str(RELAY / "codex_routed_bin.py"), "exec", "-m", "gpt-6.3-astra", "-"],
        cwd=tmp_path, env={**base_env, "MODE": "prompt_echo_only"},
        input=b"Please analyze this error string:\nERROR: You've hit your usage limit.\n",
        capture_output=True, timeout=8,
    )
    assert r3.returncode == 3
    assert (tmp_path / "calls").read_text().splitlines() == ["blue"]
    assert router.is_alias_quota_exhausted(pool, "blue") is False


def test_startup_stall_wall_timeout_and_stdout_pipe_disconnect_cleanup(tmp_path: Path) -> None:
    """Verify startup-stall timeout, wall-clock timeout, and parent stdout pipe disconnect
    all terminate the child process group cleanly and release reservations."""
    import os

    pool = tmp_path / "pool"
    now = time.time()
    home = pool / "blue"
    home.mkdir(parents=True)
    (home / "auth.json").write_text("{}", encoding="utf-8")
    entries = {
        "blue": router.AccountSnapshot(
            alias="blue", codex_home=str(home), email="blue@example.test",
            account_id="aid-blue", plan_type="pro", ordinary_usage_allowed=True,
            primary_used_pct=5.0, primary_window_mins=10080, primary_resets_at=int(now + 86400),
            fetched_at=now,
        ).to_dict()
    }
    state = router.get_state_dir(pool)
    state.mkdir(parents=True, exist_ok=True)
    cache_payload = json.dumps({"entries": entries, "generations": {}})
    (state / "quota_cache.json").write_text(cache_payload, encoding="utf-8")

    fake = tmp_path / "fake_hang"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "assert 'app-server' not in sys.argv, 'unexpected probe'\n"
        "_ = sys.stdin.buffer.read()\n"
        "Path(os.environ['PID_FILE']).write_text(str(os.getpid()))\n"
        "if os.environ.get('EMIT_BANNER') == '1':\n"
        "    print('started', flush=True)\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    fake.chmod(0o700)
    base_env = {"CODEX_REAL_BIN": str(fake), "HOME": str(tmp_path), "CODEX_ACCOUNTS_ROOT": str(pool), "PATH": str(tmp_path)}

    # 1. Startup-stall timeout (0 output) -> rc=124, child killed, reservation released
    pid1 = tmp_path / "p1.pid"
    t0 = time.monotonic()
    r1 = subprocess.run(
        [sys.executable, "-B", str(RELAY / "codex_routed_bin.py"), "exec", "-"],
        cwd=tmp_path,
        env={**base_env, "PID_FILE": str(pid1), "CODEX_ROUTER_STARTUP_TIMEOUT_SEC": "0.8", "CODEX_ROUTER_TIMEOUT_SEC": "10"},
        input=b"hi", capture_output=True, timeout=8,
    )
    assert r1.returncode == 124 and (time.monotonic() - t0) < 5.0
    assert b"startup stall" in r1.stderr
    assert json.loads((state / "reservations.json").read_text()) == {}
    child_pid1 = int(pid1.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid1, 0)

    # 2. Wall-clock timeout after output -> rc=124, child killed, reservation released
    (state / "quota_cache.json").write_text(cache_payload, encoding="utf-8")
    pid2 = tmp_path / "p2.pid"
    r2 = subprocess.run(
        [sys.executable, "-B", str(RELAY / "codex_routed_bin.py"), "exec", "-"],
        cwd=tmp_path,
        env={**base_env, "PID_FILE": str(pid2), "EMIT_BANNER": "1", "CODEX_ROUTER_STARTUP_TIMEOUT_SEC": "5", "CODEX_ROUTER_TIMEOUT_SEC": "1.0"},
        input=b"hi", capture_output=True, timeout=8,
    )
    assert r2.returncode == 124
    assert b"wall-clock timeout" in r2.stderr
    assert json.loads((state / "reservations.json").read_text()) == {}

    # 3. Parent stdout pipe disconnect (simulating Windows wsl.exe kill) -> auto-terminates child & clears reservation
    (state / "quota_cache.json").write_text(cache_payload, encoding="utf-8")
    pid3 = tmp_path / "p3.pid"
    proc = subprocess.Popen(
        [sys.executable, "-B", str(RELAY / "codex_routed_bin.py"), "exec", "-"],
        cwd=tmp_path,
        env={**base_env, "PID_FILE": str(pid3), "CODEX_ROUTER_STARTUP_TIMEOUT_SEC": "30", "CODEX_ROUTER_TIMEOUT_SEC": "30"},
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    assert proc.stdin and proc.stdout and proc.stderr
    proc.stdin.write(b"hi")
    proc.stdin.close()
    deadline = time.monotonic() + 5.0
    while not pid3.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert pid3.exists()
    child_pid3 = int(pid3.read_text())
    # Close read end of stdout without signaling proc -> wrapper detects POLLERR and tears down tree!
    proc.stdout.close()
    rc3 = proc.wait(timeout=5.0)
    proc.stderr.close()
    assert rc3 == 141
    assert json.loads((state / "reservations.json").read_text()) == {}
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid3, 0)


def test_automated_exec_disables_mcp_servers_while_preserving_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """Automated `codex exec` / `--ephemeral` disables redundant MCP server spawns unless opted in."""
    import codex_routed_bin as routed_bin

    monkeypatch.delenv("CODEX_ROUTER_ALLOW_EXEC_MCP", raising=False)
    for sample in (
        ["exec", "--sandbox", "read-only", "-"],
        ["exec", "--ephemeral", "--json", "-"],
        ["review", "--uncommitted"],
    ):
        out = routed_bin.inject_exec_mcp_isolation_flags(sample)
        assert out[:2] == ["-c", "mcp_servers={}"]

    # Desktop app-server & interactive sessions keep MCP servers enabled
    assert routed_bin.inject_exec_mcp_isolation_flags(["app-server", "--stdio"]) == ["app-server", "--stdio"]
    assert routed_bin.inject_exec_mcp_isolation_flags(["explain this repo"]) == ["explain this repo"]

    # Explicit caller mcp_servers override is preserved
    explicit = ["exec", "-c", "mcp_servers.custom.command=foo", "-"]
    assert routed_bin.inject_exec_mcp_isolation_flags(explicit) == explicit

    # Explicit env opt-in preserves MCP servers
    monkeypatch.setenv("CODEX_ROUTER_ALLOW_EXEC_MCP", "1")
    assert routed_bin.inject_exec_mcp_isolation_flags(["exec", "--ephemeral", "-"]) == ["exec", "--ephemeral", "-"]


