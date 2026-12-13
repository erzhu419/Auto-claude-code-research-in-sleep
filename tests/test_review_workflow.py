"""Exercise the review CLI across restarts with a file-backed fake HTTP relay."""

from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError


CONTROLLER = Path(__file__).resolve().parents[1] / "mcp-servers/web-md-relay/loop_controller.py"
ORIGIN = "https://github.com/example/synthetic-review"
MODEL = "6.3 Astra Pro"


def fake_http(request, timeout):
    """Intercept urllib at the transport boundary, including the health probe."""
    if request.get_method() == "GET" and request.full_url == "http://127.0.0.1:1/health":
        result = io.BytesIO(b"{}")
        result.status = 200
        return result
    assert request.get_method() == "POST"
    assert request.full_url == "http://127.0.0.1:1/api/pinned-review"
    assert request.get_header("X-relay-token") == "synthetic"
    body = json.loads(request.data)
    job_id = body["review_id"]
    # The reservation must be durable *before* the daemon sees a request.
    ledger = json.loads(Path(os.environ["TEST_LEDGER"]).read_text())
    assert any(r["status"] == "pending" and r["job_id"] == job_id for r in ledger["codex_reviews"])
    state = Path(os.environ["WEB_MD_RELAY_STATE_DIR"])
    with (state / f"request-{job_id}.json").open("x") as file:
        json.dump(body, file)
    mode = os.environ["TEST_HTTP"]
    if mode == "parallel":
        # Neither POST returns until both are in flight. A global lock would deadlock.
        deadline = time.monotonic() + 6
        while len(list(state.glob("request-*.json"))) < 2:
            assert time.monotonic() < deadline, "A second lane could not enqueue"
            time.sleep(0.02)
    elif mode == "reject":
        raise HTTPError(request.full_url, 503, "not enqueued", {}, io.BytesIO(b'{"error":"offline"}'))
    elif mode == "lost":
        raise URLError("uncertain delivery")
    job = {"job_id": job_id, "state": "queued"}
    (state / "jobs" / f"{job_id}.json").write_text(json.dumps(job))
    return io.BytesIO(json.dumps(job).encode())


if __name__ == "__main__":
    # Each CLI invocation gets a fresh interpreter. Never bind a port or start a daemon.
    sys.path.insert(0, str(CONTROLLER.parent))
    import client_lib

    client_lib._LOCAL_OPENER.open = fake_http
    runpy.run_path(str(CONTROLLER), run_name="__main__")


class Lane:
    def __init__(self, home, kind="code", *options):
        self.root = home / f"{kind} worktree"
        self.root.mkdir()
        self.ledger = self.root / "workflow" / f"loop_state_{kind}.json"
        self.kind = kind
        self.state_dir = home / "relay"
        (self.state_dir / "jobs").mkdir(parents=True, exist_ok=True)
        self.env = dict(
            PATH=os.environ["PATH"], HOME=str(home), USERPROFILE=str(home),
            GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0",
            WEB_MD_RELAY_HOST="127.0.0.1", WEB_MD_RELAY_PORT="1", WEB_MD_RELAY_TOKEN="synthetic",
            WEB_MD_RELAY_STATE_DIR=str(self.state_dir), WEB_MD_RELAY_NO_AUTOSTART="1",
            TEST_LEDGER=str(self.ledger),
        )

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.root, env=self.env, text=True).strip()

        git("init", "-q", "-b", "review")
        git("remote", "add", "origin", ORIGIN + ".git")
        evidence = self.root / "approved.md"
        evidence.write_text(f"Synthetic {kind} sign checks. One of two failed.")
        git("add", evidence.name)
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
        self.call("configure", "--no-codex", "--codex-account-mode", "off", "--no-backup-auto-redeem",
                  "--max-rounds", "5", *options)
        self.call("next-round", "--skip-codex-probe")
        self.packet = {
            "loop_id": self.state["loop_id"], "rounds": [1], "authorized": True,
            "alias": f"{kind}-review", "question": f"Check the {kind} sign discrepancy.",
            "branch": "review", "commit": git("rev-parse", "HEAD"), "files": [str(evidence)],
        }

    @property
    def state(self):
        return json.loads(self.ledger.read_text())

    @property
    def requests(self):
        return [json.loads(p.read_text()) for p in self.state_dir.glob("request-*.json")]

    def call(self, command, *args, packet=None, http="normal", rc=0):
        result = subprocess.run(
            [sys.executable, "-B", str(Path(__file__).resolve()), command, self.root,
             "--loop-type", self.kind, *args],
            cwd=self.root, env=dict(self.env, TEST_HTTP=http), capture_output=True, text=True,
            input=json.dumps(packet) if packet is not None else "", timeout=20,
        )
        assert result.returncode == rc, (result.stderr, result.stdout[-1500:])
        if rc == 1:
            assert "error:" in result.stderr and "Traceback" not in result.stderr
            return
        return json.loads(result.stdout)

    def record(self, *args, **kwargs):
        return self.call("record-round", "--round", "1", "--verdict", "screened",
                         "--not-goal-achieved", "--summary", "Internal notes stay local.",
                         "--review-kind", "result", "--review-packet",
                         *args, packet=self.packet, **kwargs)

    def complete(self, job_id, **changes):
        md = Path(self.state["codex_reviews"][0]["output_md"])
        md.write_text("Check the sign on the negative row.")
        Path(str(md) + ".meta.json").write_text(json.dumps({"job_id": job_id}))
        receipt = {
            "job_id": job_id, "state": "done", "kind": "send", "site": "chatgpt",
            "target": {"alias": self.packet["alias"]}, "output_md": str(md),
            "repo_context": {"repo_url": ORIGIN, "commit": self.packet["commit"],
                             "branch": "review", "push_verified": True},
            "repo_context_injected": True, "model_label": MODEL, "select_effort": "max",
            **changes,
        }
        (self.state_dir / "jobs" / f"{job_id}.json").write_text(json.dumps(receipt))

    def resolve(self, job_id, decision, **kwargs):
        return self.call("review-resolve", packet={
            "loop_id": self.packet["loop_id"], "job_id": job_id,
            "decision": decision, "summary": "Checked against the frozen sign pair.",
        }, **kwargs)


def test_record_enqueues_once_and_restarts_into_verified_triage(tmp_path):
    lane = Lane(tmp_path)
    recorded = lane.record()
    job_id = recorded["review_submission"]["job_id"]
    assert recorded["web_review"]["action"] == "wait"
    request, = lane.requests
    assert request["review_id"] == job_id
    assert request["prompt"] == lane.packet["question"]
    assert request["md_files"] == lane.packet["files"]
    assert "Internal notes" not in json.dumps(request)
    assert (request["expected_repo"], request["expected_branch"], request["expected_commit"]) == (
        ORIGIN, "review", lane.packet["commit"])
    assert (request["expected_model"], request["select_effort"]) == (MODEL, "max")
    assert request["codex_review"] and request["wait_seconds"] == 0 and not request["auto_failover"]
    assert lane.record()["idempotent_replay"]
    assert lane.call("review-submit", packet=lane.packet)["job_ids"] == [job_id]
    assert len(lane.state["rounds"]) == len(lane.requests) == 1
    lane.resolve(job_id, "retry", rc=1)
    lane.resolve(job_id, "accept", rc=1)

    lane.complete(job_id)
    assert lane.call("review-status")["web_review"]["action"] == "triage"
    assert lane.call("assess")["web_review"]["action"] == "triage"
    lane.resolve(job_id, "retry", rc=1)
    assert lane.resolve(job_id, "fix")["web_review"]["action"] == "fix"
    assert lane.call("assess")["web_review"]["latest_decision"]["outcome"] == "fix"
    assert lane.record()["review_submission"]["idempotent_replay"]
    assert len(lane.requests) == 1 and lane.state["codex_reviews"][0]["status"] == "needs_fix"


def test_unverified_reply_requires_explicit_retry_and_preserves_history(tmp_path):
    lane = Lane(tmp_path)
    first = lane.record()["review_submission"]["job_id"]
    lane.complete(first, model_downgrade_suspected=True)
    status = lane.call("review-status")["web_review"]
    assert status["action"] == "reconcile" and status["jobs"][0]["state"] == "unverified"
    lane.resolve(first, "accept", rc=1)
    assert lane.resolve(first, "retry")["web_review"]["due"] == [1]
    second = lane.call("review-submit", packet=lane.packet)["job_id"]
    assert second != first and len(lane.requests) == 2
    lane.complete(second)
    lane.resolve(second, "accept")
    row, = lane.state["codex_reviews"]
    assert [(item["job_id"], item["outcome"]) for item in row["history"]] == [
        (first, "retry"), (second, "accept")]


def test_preflight_rejection_keeps_record_but_uncertain_delivery_never_resends(tmp_path):
    lane = Lane(tmp_path)
    rejected = lane.record(http="reject", rc=2)
    assert "review_error" in rejected and rejected["web_review"]["due"] == [1]
    assert len(lane.state["rounds"]) == 1
    lost = lane.record(http="lost", rc=2)
    assert lost["idempotent_replay"] and lost["web_review"]["action"] == "reconcile"
    reserved = lost["web_review"]["jobs"][0]["job_id"]
    assert lane.record()["review_submission"]["job_ids"] == [reserved]
    assert len(lane.requests) == 2 and len(lane.state["rounds"]) == 1


def test_unapproved_packets_and_open_p0_never_reach_http(tmp_path):
    lane = Lane(tmp_path)
    lane.packet["authorized"] = False
    assert lane.record(rc=2)["web_review"]["action"] == "submit"
    lane.packet["authorized"] = True
    lane.call("review-submit", packet=dict(lane.packet, commit="0" * 40), rc=1)
    assert not lane.requests
    blocked = Lane(tmp_path, "paper")
    assert blocked.record("--new-issue", "Sign unresolved", rc=2)["web_review"]["action"] == "blocked"
    assert not blocked.requests


def test_independent_lanes_can_enqueue_concurrently(tmp_path):
    lanes = [Lane(tmp_path, kind) for kind in ("code", "paper")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = [pool.submit(lane.record, http="parallel") for lane in lanes]
        ids = [f.result()["review_submission"]["job_id"] for f in calls]
    assert len(set(ids)) == 2
    assert {r["alias"] for r in lanes[0].requests} == {"code-review", "paper-review"}
    lanes[0].complete(ids[0])
    assert lanes[0].call("review-status")["web_review"]["action"] == "triage"
    other = lanes[1].call("review-status")["web_review"]
    assert other["action"] == "wait" and other["jobs"][0]["job_id"] == ids[1]


def _next_plan(lane, **extra):
    snapshot = lane.call("assess")
    return dict(digest=snapshot["digest"], findings="The negative row failed.",
                hypothesis="uncertain", gain="new", plan_review="Original checks omitted negatives.",
                question="Does the second parser lose the sign?", decision="continue", approach="replay",
                task="Compare both parsers", rationale="One variable differs", avoid="No new runs",
                acceptance="The signs agree", stop="Stop if the archive is missing",
                budget="One local verification", **extra)


def test_in_turn_packet_and_cross_turn_recovery(tmp_path):
    lane = Lane(tmp_path)
    lane.call("record-round", "--round", "1", "--verdict", "needs_targeted_fix",
              "--review-kind", "result", "--summary", "Evidence excluded one hypothesis.")
    plan = _next_plan(lane)
    lane.call("plan-round", packet=plan, rc=1)
    assert not lane.requests and lane.state["current_round"] == 1
    result = lane.call("plan-round", packet={**plan, "review_packet": lane.packet})
    job = result["web_review"]["jobs"][0]["job_id"]
    assert result["web_review"]["action"] == "wait"
    prompt = Path(result["prompt_injection_md"]).read_text()
    assert job in prompt and lane.packet["question"] not in prompt
    assert "review_packet" not in lane.state["codex_plan"]
    fresh = _next_plan(lane)
    lane.complete(job)
    assert lane.call("assess")["digest"] != fresh["digest"]
    lane.call("plan-round", packet=fresh, rc=1)
    assert len(lane.requests) == 1
    lane.resolve(job, "accept")
    assert lane.call("review-status")["web_review"]["action"] == "none"


def test_historical_queue_is_idempotent_preserves_holds_and_cannot_send(tmp_path):
    for kind, opt in (("code", "--no-web"), ("paper", "--no-auto-push")):
        lane = Lane(tmp_path, kind, opt)
        lane.call("record-round", "--round", "1", "--verdict", "needs_targeted_fix")
        packet = {"loop_id": lane.packet["loop_id"], "rounds": [1]}
        before = lane.state
        lane.call("review-queue", packet={**packet, "loop_id": "unrelated"}, rc=1)
        lane.call("review-queue", packet={**packet, "rounds": [1,2]}, rc=1)
        assert lane.state == before
        result = lane.call("review-queue", packet=packet)
        assert result["web_review"]["action"] == "blocked"
        assert result == lane.call("review-queue", packet=packet)
        assert lane.state["rounds"] == before["rounds"]
        assert len(lane.state["codex_reviews"]) == 1
        lane.call("review-submit", packet=lane.packet, rc=1)
        assert not lane.requests


def test_cadence_and_gemini_size_rules():
    sys.path.insert(0, str(CONTROLLER.parent))
    import relay_reviews
    st = {"rounds": []}
    def route(number, kind="auto", lines=0, core=False, **flags):
        row = {"round": number, "verdict": "needs_targeted_fix", "tests_verified": True, **flags}
        st["rounds"].append(row)
        relay_reviews.route(st, row, kind, {"changed_code_lines": lines, "core_or_runner_touched": core})
    route(1)
    route(2)
    route(3)
    route(4, "minor", lines=149)
    route(5, "minor", lines=150, core=True)
    route(6, "minor", lines=300)
    route(7, strategic_fork=True)
    route(8, codex_plan={"decision": "pivot"})
    route(9, tier2_verdict="PASS")
    assert [(r["round"],r["reason"]) for r in st["codex_reviews"]] == [
        (3,"checkpoint"),(5,"major-build"),(6,"major-build"),(7,"milestone"),(8,"direction-change")]


def test_last_packet_finishes_within_last_round_without_reopening(tmp_path):
    lane = Lane(tmp_path, "code", "--max-rounds", "1")
    response = lane.record()
    assert response["status"] == "budget_exhausted" and not response["should_continue"]
    job = response["review_submission"]["job_id"]
    assert lane.call("assess")["action"] == "hold"
    lane.complete(job)
    lane.resolve(job, "fix")
    assert lane.state["status"] == "budget_exhausted"
    assert lane.state["current_round"] == 1
    assert len(lane.requests) == 1
    # A fresh submission after exhaustion is not part of the last record.
    paper = Lane(tmp_path, "paper", "--max-rounds", "1")
    paper.call("record-round", "--round", "1", "--verdict", "result", "--review-kind", "result")
    paper.call("review-submit", packet=paper.packet, rc=1)
    assert len(paper.requests) == 1


def test_correction_survives_restart_rejection_and_retry(tmp_path):
    lane = Lane(tmp_path)
    first = lane.record()["review_submission"]["job_id"]
    lane.complete(first)
    view = lane.resolve(first, "fix")["web_review"]
    assert view["needs_fix"] == [1] and first in view["fixes"]
    # Load a real legacy shape (the previous controller counted fix as reviewed).
    old = lane.state
    old["codex_reviews"][0]["status"] = "reviewed"
    lane.ledger.write_text(json.dumps(old))
    assert lane.call("assess")["web_review"]["action"] == "fix"
    lane.call("review-submit", packet=dict(lane.packet, recheck_of=first), rc=1)
    (lane.root / "approved.md").write_text("Corrected the sign and checked the frozen pair.")
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "commit", "-qam", "verified correction"], cwd=lane.root, env=lane.env, check=True)
    lane.packet.update(commit=subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=lane.root,
                       env=lane.env, text=True).strip(), question="Recheck the corrected signs.")
    lane.call("review-submit", packet=lane.packet, rc=1)
    lane.packet.update(recheck_of=first)
    lane.call("review-submit", packet=dict(lane.packet, alias="another"), rc=1)
    lane.call("review-submit", packet=lane.packet, http="reject", rc=1)
    assert lane.call("review-status")["web_review"]["needs_fix"] == [1]
    second = lane.call("review-submit", packet=lane.packet)["job_id"]
    lane.complete(second, stream_stalled=True)
    assert lane.resolve(second, "retry")["web_review"]["needs_fix"] == [1]
    final = lane.call("review-submit", packet=lane.packet)["job_id"]
    lane.complete(final)
    assert lane.resolve(final, "accept")["web_review"]["action"] == "none"
    assert [d["outcome"] for d in lane.state["codex_reviews"][0]["history"]] == ["fix", "retry", "accept"]


def test_receipt_content_incomplete_download_and_changed_prompt(tmp_path):
    import hashlib

    lane = Lane(tmp_path)
    job = lane.record()["review_submission"]["job_id"]
    req, = lane.requests
    assert req["download_attachments"] and job in req["attachments_dir"]
    lane.call("review-submit", packet=dict(lane.packet, question="Different scope"), rc=1)
    for changes in ({"attachment_download_failed": True}, {"stream_stalled": True},
                    {"refusal_suspected": True}, {"model_downgrade_suspected": True}):
        lane.complete(job, **changes)
        assert lane.call("review-status")["web_review"]["action"] == "reconcile"
    md = Path(req["output_md"])
    digest = hashlib.sha256(md.read_bytes()).hexdigest()
    lane.complete(job, response_sha256=digest)
    lane.resolve(job, "accept", rc=1)
    meta = Path(str(md) + ".meta.json")
    meta.write_text(json.dumps({"job_id": job, "response_sha256": digest}))
    assert lane.call("review-status")["web_review"]["action"] == "triage"
    md.write_text("Replacement reply.")
    lane.resolve(job, "accept", rc=1)
    assert len(lane.requests) == 1


def test_legacy_codex_record_disposition_and_scoped_policy(tmp_path):
    lane = Lane(tmp_path, "code", "--no-web", "--no-auto-push")
    lane.env["CODEX_THREAD_ID"] = "synthetic"
    lane.call("record-round", "--round", "1", "--verdict", "needs_targeted_fix",
              "--summary", "消融结果出现反例。", "--tier2-verdict", "excluded")
    assert lane.call("review-status")["web_review"]["due"] == [1]
    p = dict(loop_id=lane.packet["loop_id"], round=1, decision="local",
             scope="Owner chose a local audit of the frozen pair", evidence=lane.packet["files"][0])
    lane.call("review-disposition", packet=p, rc=1)
    p.update(authorized=True)
    lane.call("review-disposition", packet=dict(p, evidence=str(tmp_path)), rc=1)
    lane.call("review-disposition", packet=dict(p, decision="superseded", covered_by=1), rc=1)
    before = lane.state
    view = lane.call("review-disposition", packet=p)["web_review"]
    assert view["accounted_locally"] == {"1": "local"} and view["action"] == "none"
    change = dict(loop_id=p["loop_id"], scope="User authorized future Web checks on this project",
                  web=True, auto_push=True)
    lane.call("review-policy", packet=change, rc=1)
    lane.call("review-policy", packet=dict(change, authorized=True))
    after = lane.state
    for key in ("loop_id", "rounds", "termination", "status", "current_round"):
        assert before[key] == after[key]
    assert after["steps"]["web_audit"]["enabled"] and after["steps"]["handoff_and_push"]["auto_push"]
    assert after["review_policy_history"][0]["prior"] == {"web": False, "auto_push": False}
    assert not lane.requests


def test_parallel_aliases_within_one_campaign(tmp_path):
    lane = Lane(tmp_path)
    first = lane.record()["review_submission"]["job_id"]
    lane.call("plan-round", packet=_next_plan(lane))
    lane.call("record-round", "--round", "2", "--verdict", "result", "--review-kind", "design")
    packet = dict(lane.packet, rounds=[2])
    lane.call("review-submit", packet=packet, rc=1)
    second = lane.call("review-submit", packet=dict(packet, alias="separate-design"))["job_id"]
    assert {j["job_id"] for j in lane.call("review-status")["web_review"]["jobs"]} == {first, second}
    assert len(lane.requests) == 2


def test_fix_blocks_completion_and_frozen_experiment(tmp_path):
    sys.path.insert(0, str(CONTROLLER.parent))
    import loop_controller as lc
    lane = Lane(tmp_path)
    first = lane.record()["review_submission"]["job_id"]
    lane.complete(first)
    lane.resolve(first, "fix")
    st = lane.state
    st["termination"].update(require_evidence_for_completion=False, min_rounds_for_completion=1)
    st["rounds"][0].update(verdict="pass", goal_achieved=True, tests_verified=True,
                           tier1_verdict="pass", tier2_verdict="pass", disagreement_status="aligned")
    lane.ledger.write_text(json.dumps(st))
    assert lc.evaluate_termination(st, st["rounds"][0])[2] != "completed"
    gate = lc.evaluate_pre_experiment_gate(lane.root, experiment_tier="confirmation")
    assert not gate["allowed"] and any("unresolved_web_review" in r for r in gate["reasons"])
    st["codex_reviews"] = []
    assert lc.evaluate_termination(st, st["rounds"][0])[2] == "completed"


def test_same_profile_success_after_soft_warning_is_advisory(tmp_path):
    lane = Lane(tmp_path)
    lane.call("record-round", "--round", "1", "--verdict", "result", "--review-kind", "result")
    (lane.state_dir / "profile_cooldowns.json").write_text(json.dumps({"profile": {
        "client_id": "one", "site": "chatgpt", "severity": "suspected_fast_reply",
        "marked_at": time.time() - 120, "expires_at": time.time() + 3600}}))
    job = {"job_id": "a" * 16, "state": "done", "kind": "send", "site": "chatgpt",
           "model_label": MODEL, "select_effort": "max", "created_at": time.time(),
           "client_id": "one", "response_preview": "PRIVATE", "model_downgrade_suspected": False}
    receipt = lane.state_dir / "jobs" / (job["job_id"] + ".json")
    for patch in ({"client_id": "two"}, {"created_at": 1}, {"model_downgrade_suspected": True}, {}):
        receipt.write_text(json.dumps({**job, **patch}))
        view = lane.call("review-status")["web_review"]
        assert view["action"] == "submit" and "PRIVATE" not in json.dumps(view)
        assert ("subsequently completed" in view["next"]) == (not patch)
    assert not lane.requests


def test_local_disposition_never_substitutes_for_frozen_audit(tmp_path):
    sys.path.insert(0, str(CONTROLLER.parent))
    import loop_controller as lc

    lane = Lane(tmp_path, "code", "--no-web")
    lane.call("record-round", "--round", "1", "--verdict", "screen", "--review-kind", "result")
    lane.call("review-disposition", packet=dict(loop_id=lane.packet["loop_id"], round=1, decision="local",
              authorized=True, scope="User chose a local diagnostic only", evidence=lane.packet["files"][0]))
    gate = lc.evaluate_pre_experiment_gate(lane.root, experiment_tier="confirmation")
    assert not gate["allowed"]
    assert any("missing_post_build_web_tier2_audit" in r for r in gate["reasons"])
    assert any("missing_post_build_codex_tier1_audit" in r for r in gate["reasons"])


def test_reassessed_pause_allows_fresh_scoped_plan_without_reopening_a_hold(tmp_path):
    lane = Lane(tmp_path)
    lane.call("record-round", "--round", "1", "--verdict", "result", "--review-kind", "result")
    pause = dict(_next_plan(lane), decision="pause")
    assert lane.call("plan-round", packet=pause)["web_review"]["action"] == "blocked"
    lane.call("review-submit", packet=lane.packet, rc=1)
    snap = lane.call("assess")
    assert snap["web_review"]["action"] == "blocked" and snap["web_on_continue"]["action"] == "submit"
    lane.call("plan-round", packet=dict(pause, review_packet=lane.packet), rc=1)
    assert not lane.requests and "codex_pause_review" in lane.state
    result = lane.call("plan-round", packet=_next_plan(lane, review_packet=lane.packet))
    assert result["web_review"]["action"] == "wait" and len(lane.requests) == 1
    assert "codex_pause_review" not in lane.state and lane.state["current_round"] == 2
    assert lane.requests[0]["review_id"] in Path(result["prompt_injection_md"]).read_text()


def test_scope_remains_local_and_never_authorizes_another_request(tmp_path):
    lane = Lane(tmp_path)
    note = "Approved revisions on the review branch. Exclude raw tables. Private local note."
    lane.packet["scope"] = note
    first = lane.record()["review_submission"]["job_id"]
    assert note not in json.dumps(lane.requests)
    assert lane.call("assess")["web_review"]["prior_scope"] == note
    lane.complete(first)
    lane.resolve(first, "accept")
    lane.call("plan-round", packet=_next_plan(lane))
    lane.call("record-round", "--round", "2", "--verdict", "result", "--review-kind", "result")
    lane.call("review-submit", packet=dict(lane.packet, authorized=False, rounds=[2]), rc=1)
    assert len(lane.requests) == 1
