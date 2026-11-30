#!/usr/bin/env python3
"""Offline, fail-closed tests for the exact-head Actions merge gate."""

from __future__ import annotations

import copy
from dataclasses import replace
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).with_name("merge-approved-head.py")
SPEC = importlib.util.spec_from_file_location("merge_approved_head", SCRIPT)
gate = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = gate
SPEC.loader.exec_module(gate)

HEAD = "a" * 40
BASE = "b" * 40
OTHER = "c" * 40
REPO = "example/fanloop"
REPO_ID = 123
PR_NUMBER = 17
PR_ID = 456
RUN_ID = 200
CI_ID = 100
STAMP = "2026-11-30T02:00:00Z"
LATER = "2026-11-30T02:00:02Z"
ACTOR = {"id": 9, "login": "maintainer"}


def reference(sha, ref):
    return {"sha": sha, "ref": ref, "repo": {"id": REPO_ID, "full_name": REPO}}


def pull_request():
    return {"id": PR_ID, "number": PR_NUMBER, "state": "open", "draft": False,
            "head": reference(HEAD, "codex/change"), "base": reference(BASE, "main"),
            "title": "Improve Fanloop", "labels": [{"name": gate.LABEL}]}


def event():
    return {"action": "labeled", "number": PR_NUMBER, "label": {"name": gate.LABEL},
            "repository": {"id": REPO_ID, "full_name": REPO}, "sender": ACTOR.copy(),
            "pull_request": pull_request()}


def environment():
    return {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_REPOSITORY": REPO, "GITHUB_RUN_ID": str(RUN_ID),
            "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SERVER_URL": "https://github.com"}


def run(run_id=CI_ID, path=gate.CI_PATH, number=1, attempt=1):
    pr = pull_request()
    return {"id": run_id, "run_number": number, "run_attempt": attempt,
            "workflow_id": 333 if path == gate.CI_PATH else 444, "path": path,
            "event": "pull_request", "head_sha": HEAD, "head_branch": "codex/change",
            "status": "completed" if path == gate.CI_PATH else "in_progress",
            "conclusion": "success" if path == gate.CI_PATH else None,
            "repository": {"id": REPO_ID}, "head_repository": {"id": REPO_ID},
            "actor": ACTOR.copy(), "created_at": STAMP,
            "pull_requests": [{"id": PR_ID, "number": PR_NUMBER,
                               "head": pr["head"], "base": pr["base"]}]}


def epoch(event_id=50, kind="labeled", stamp=STAMP):
    return {"id": event_id, "event": kind, "created_at": stamp,
            "actor": ACTOR.copy(), "label": {"name": gate.LABEL}}


def jobs(names=None, conclusion="success", attempt=1):
    return [{"id": index + 1, "run_id": CI_ID, "run_attempt": attempt,
             "head_sha": HEAD, "name": name, "status": "completed",
             "conclusion": conclusion}
            for index, name in enumerate(names or sorted(gate.CODE_JOBS))]


class FakeGitHub:
    def __init__(self):
        self.pr = pull_request()
        self.gate_run = run(RUN_ID, gate.MERGE_PATH)
        self.gate_runs = [self.gate_run]
        self.ci_runs = [run()]
        self.ci_jobs = jobs()
        self.events = [epoch()]
        self.labels = [{"name": gate.LABEL}]
        self.permission = {"permission": "write", "role_name": "write", "user": ACTOR}
        self.base = BASE
        self.calls = []
        self.merges = []
        self.event_reads = 0
        self.mutate = None

    def get(self, path):
        self.calls.append(path)
        if path.endswith(f"/pulls/{PR_NUMBER}"):
            return copy.deepcopy(self.pr)
        if "/collaborators/" in path:
            return copy.deepcopy(self.permission)
        if path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": self.base}}
        if path.endswith(f"/actions/runs/{RUN_ID}"):
            return copy.deepcopy(self.gate_run)
        if path.endswith(f"/actions/runs/{CI_ID}"):
            return copy.deepcopy(self.ci_runs[0])
        raise AssertionError("unexpected API GET: " + path)

    def pages(self, path, key=None):
        self.calls.append(path)
        if "/issues/" in path and "/events?" in path:
            self.event_reads += 1
            if self.mutate:
                self.mutate(self)
            return copy.deepcopy(self.events)
        if "/issues/" in path and "/labels?" in path:
            return copy.deepcopy(self.labels)
        if "/workflows/maintenance-merge.yml/runs?" in path:
            return copy.deepcopy(self.gate_runs)
        if "/workflows/ci.yml/runs?" in path:
            return copy.deepcopy(self.ci_runs)
        if f"/runs/{CI_ID}/attempts/" in path:
            return copy.deepcopy(self.ci_jobs)
        raise AssertionError("unexpected paginated API: " + path)

    def merge(self, approval, title, body):
        self.merges.append((approval, title, body))


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        self.event = event()
        self.env = environment()
        self.approval = gate.approval_from_event(self.event, self.env)

    def test_only_new_exact_label_in_actions_first_attempt(self):
        for field, value in (("GITHUB_ACTIONS", "false"), ("GITHUB_EVENT_NAME", "push"),
                             ("GITHUB_RUN_ATTEMPT", "2"), ("GITHUB_RUN_ID", "0"),
                             ("GITHUB_REPOSITORY", "other/repo"),
                             ("GITHUB_SERVER_URL", "https://example.invalid")):
            with self.subTest(field=field), self.assertRaises(gate.GateError):
                gate.approval_from_event(self.event, {**self.env, field: value})
        for action in ("synchronize", "unlabeled", "closed", "edited", "reopened"):
            with self.subTest(action=action), self.assertRaises(gate.GateError):
                gate.approval_from_event({**self.event, "action": action}, self.env)
        self.event["label"]["name"] = "existing-label"
        with self.assertRaises(gate.GateError):
            gate.approval_from_event(self.event, self.env)

    def test_fork_draft_closed_wrong_base_and_malformed_head_rejected(self):
        for change in ("fork", "draft", "closed", "base", "sha"):
            candidate = event()
            pr = candidate["pull_request"]
            if change == "fork":
                pr["head"]["repo"]["id"] += 1
            elif change == "draft":
                pr["draft"] = True
            elif change == "closed":
                pr["state"] = "closed"
            elif change == "base":
                pr["base"]["ref"] = "develop"
            else:
                pr["head"]["sha"] = "--not-a-sha"
            with self.subTest(change=change), self.assertRaises(gate.GateError):
                gate.approval_from_event(candidate, self.env)

    def test_current_pr_must_keep_the_exact_approved_identity(self):
        for section, key, value in (("head", "sha", OTHER), ("head", "ref", "other"),
                                    ("base", "sha", OTHER), ("base", "ref", "develop")):
            pr = pull_request()
            pr[section][key] = value
            with self.subTest(section=section, key=key), self.assertRaises(gate.GateError):
                gate.validate_pr(pr, self.approval)
        pr = pull_request()
        pr["labels"] = []
        with self.assertRaises(gate.GateError):
            gate.validate_pr(pr, self.approval)

    def test_permission_requires_repository_write_not_triage(self):
        for role, permission in (("write", "write"), ("maintain", "write"), ("admin", "admin")):
            gate.validate_permission({"role_name": role, "permission": permission,
                                      "user": ACTOR}, self.approval)
        for role, permission in (("triage", "read"), ("read", "read"), ("none", "none"),
                                  ("triage", "write")):
            with self.subTest(role=role, permission=permission), self.assertRaises(gate.GateError):
                gate.validate_permission({"role_name": role, "permission": permission,
                                          "user": ACTOR}, self.approval)
        with self.assertRaises(gate.GateError):
            gate.validate_permission({"role_name": "write", "permission": "write",
                                      "user": {"id": 99, "login": "other"}}, self.approval)

    def test_epoch_snapshots_unique_latest_label_addition(self):
        self.assertEqual(gate.label_epoch([epoch()], self.approval, STAMP)["id"], 50)
        history = [epoch(), epoch(51, "unlabeled", LATER),
                   epoch(52, "labeled", "2026-11-30T02:00:04Z")]
        with self.assertRaises(gate.GateError):
            gate.label_epoch(history, self.approval, STAMP)
        new_epoch = gate.label_epoch(history, self.approval, "2026-11-30T02:00:05Z")
        self.assertEqual(new_epoch["id"], 52)
        for invalid in ([epoch(51, "unlabeled")], [epoch(), epoch(51, "unlabeled")],
                        [epoch(), epoch(51)], []):
            with self.subTest(events=invalid), self.assertRaises(gate.GateError):
                gate.label_epoch(invalid, self.approval, STAMP)
        wrong_actor = epoch()
        wrong_actor["actor"] = {"id": 99, "login": "other"}
        with self.assertRaises(gate.GateError):
            gate.label_epoch([wrong_actor], self.approval, STAMP)

    def test_native_invalidation_events_after_label_require_new_approval(self):
        for kind in ("closed", "reopened", "base_ref_changed", "convert_to_draft",
                     "ready_for_review", "head_ref_force_pushed", "head_ref_deleted"):
            invalidation = epoch(51, kind, LATER)
            with self.subTest(kind=kind), self.assertRaises(gate.GateError):
                gate.label_epoch([epoch(), invalidation], self.approval, STAMP)

    def test_latest_execution_is_pr_scoped_not_latest_passing_run(self):
        current = run(RUN_ID, gate.MERGE_PATH)
        other_pr = run(RUN_ID + 1, gate.MERGE_PATH, number=2)
        other_pr["pull_requests"][0]["number"] += 1
        self.assertEqual(gate.latest_pr_run([other_pr, current], self.approval)["id"], RUN_ID)
        replacement = run(RUN_ID + 2, gate.MERGE_PATH, number=3)
        with self.assertRaises(gate.GateError):
            gate.validate_execution(current, [replacement, current], self.approval)
        current["run_attempt"] = 2
        with self.assertRaises(gate.GateError):
            gate.validate_execution(current, [current], self.approval)


class CITests(unittest.TestCase):
    def setUp(self):
        self.approval = gate.approval_from_event(event(), environment())

    def test_successful_code_and_fully_skipped_configuration(self):
        gate.validate_jobs(jobs(), run(), self.approval, "code")
        gate.validate_jobs(jobs(), run(), self.approval, "configuration")
        for names in (gate.CODE_JOBS, gate.CONFIG_PLACEHOLDER_JOBS):
            candidate = jobs(sorted(names), "skipped")
            next(job for job in candidate if job["name"] == "changes")["conclusion"] = "success"
            gate.validate_jobs(candidate, run(), self.approval, "configuration")
            with self.assertRaises(gate.GateError):
                gate.validate_jobs(candidate, run(), self.approval, "code")

    def test_failures_missing_partial_skips_in_progress_and_cancellations(self):
        for bad in ("failure", "cancelled", "timed_out", "neutral", "skipped"):
            candidate = jobs()
            candidate[-1]["conclusion"] = bad
            for kind in ("code", "configuration"):
                with self.subTest(conclusion=bad, kind=kind), self.assertRaises(gate.GateError):
                    gate.validate_jobs(candidate, run(), self.approval, kind)
        for candidate in (jobs()[:-1], jobs() + [jobs()[0]], []):
            with self.subTest(jobs=candidate), self.assertRaises(gate.GateError):
                gate.validate_jobs(candidate, run(), self.approval, "code")
        candidate = jobs()
        candidate[0]["status"] = "in_progress"
        with self.assertRaises(gate.GateError):
            gate.validate_jobs(candidate, run(), self.approval, "code")

    def test_run_and_associated_pr_binding_rejects_old_base_and_other_pr(self):
        gate.validate_ci_run(run(), self.approval)
        for change in ("base", "ref", "repo", "head", "pr", "event", "path", "run-head"):
            candidate = run()
            pr = candidate["pull_requests"][0]
            if change == "base":
                pr["base"]["sha"] = OTHER
            elif change == "ref":
                pr["head"]["ref"] = "other"
            elif change == "repo":
                pr["head"]["repo"]["id"] += 1
            elif change == "head":
                pr["head"]["sha"] = OTHER
            elif change == "pr":
                pr["number"] += 1
            elif change == "run-head":
                candidate["head_sha"] = OTHER
            else:
                candidate[change] = "push" if change == "event" else ".github/workflows/other.yml"
            with self.subTest(change=change), self.assertRaises(gate.GateError):
                gate.validate_ci_run(candidate, self.approval)

    def test_latest_ci_is_selected_before_status_and_base_validation(self):
        old = run()
        latest = run(CI_ID + 1, number=2)
        latest["conclusion"] = "failure"
        self.assertEqual(gate.latest_pr_run([old, latest], self.approval)["id"], CI_ID + 1)
        latest["pull_requests"][0]["base"]["sha"] = OTHER
        selected = gate.latest_pr_run([old, latest], self.approval)
        with self.assertRaises(gate.GateError):
            gate.validate_ci_run(selected, self.approval)

    def test_exact_latest_attempt_and_job_identity(self):
        candidate_run = run(attempt=2)
        gate.validate_jobs(jobs(attempt=2), candidate_run, self.approval, "code")
        for field, value in (("run_attempt", 1), ("run_id", CI_ID + 1), ("head_sha", OTHER)):
            candidate = jobs(attempt=2)
            candidate[0][field] = value
            with self.subTest(field=field), self.assertRaises(gate.GateError):
                gate.validate_jobs(candidate, candidate_run, self.approval, "code")


class PaginationTests(unittest.TestCase):
    def test_complete_pages_and_duplicate_or_truncated_responses(self):
        pages = [{"total_count": 3, "jobs": [{"id": 1}, {"id": 2}]},
                 {"total_count": 3, "jobs": [{"id": 3}]}]
        self.assertEqual(len(gate.flatten_pages(pages, "jobs")), 3)
        self.assertEqual(gate.flatten_pages([[epoch()], [epoch(51, "unlabeled", LATER)]]),
                         [epoch(), epoch(51, "unlabeled", LATER)])
        for invalid in (pages[:1], pages + [pages[0]],
                        [{"total_count": 4, "jobs": [{"id": 1}]}],
                        [{"total_count": 1, "jobs": [{"id": 1}]},
                         {"total_count": 2, "jobs": [{"id": 2}]}]):
            with self.subTest(pages=invalid), self.assertRaises(gate.GateError):
                gate.flatten_pages(invalid, "jobs")

    def test_gh_paginates_and_uses_explicit_attempt_endpoint(self):
        response = subprocess.CompletedProcess([], 0, json.dumps([
            {"total_count": 1, "jobs": [{"id": 1}]}]), "")
        with patch.object(gate.subprocess, "run", return_value=response) as call:
            github = gate.GitHub(REPO)
            self.assertEqual(github.pages("repos/example/fanloop/actions/runs/1/attempts/2/jobs?per_page=100", "jobs"),
                             [{"id": 1}])
            command = call.call_args.args[0]
            self.assertIn("--paginate", command)
            self.assertIn("--slurp", command)
            self.assertNotIn("--jq", command)


class GateJourneyTests(unittest.TestCase):
    def setUp(self):
        self.github = FakeGitHub()

    def drive(self, clock=lambda: 0, sleep=lambda _: None):
        with patch.object(gate, "classify_candidate", return_value="code"), \
             patch.object(gate, "candidate_messages", return_value=["Change\n\nSigned-off-by: Dev\n"]):
            return gate.run_gate(event(), environment(), self.github, clock=clock, sleep=sleep)

    def test_merge_happens_only_after_final_approval_and_ci_readbacks(self):
        self.drive()
        self.assertEqual(len(self.github.merges), 1)
        self.assertGreaterEqual(self.github.event_reads, 2)
        ci_reads = [call for call in self.github.calls if "/workflows/ci.yml/runs?" in call]
        self.assertGreaterEqual(len(ci_reads), 2)
        self.assertIn("Signed-off-by: Dev", self.github.merges[0][2])
        self.assertEqual(self.github.merges[0][2].count("Co-Authored-By: Aiden"), 1)

    def test_remove_and_readd_does_not_revive_in_flight_execution(self):
        def revoke(github):
            if github.event_reads >= 2:
                github.events += [epoch(51, "unlabeled", LATER),
                                  epoch(52, "labeled", "2026-11-30T02:00:04Z")]
        self.github.mutate = revoke
        with self.assertRaises(gate.GateError):
            self.drive()
        self.assertEqual(self.github.merges, [])

    def test_live_label_head_base_draft_and_new_execution_block_merge(self):
        for change in ("label", "head", "base", "draft", "execution", "permission"):
            self.github = FakeGitHub()
            def invalidate(github, change=change):
                if github.event_reads >= 2:
                    if change == "label":
                        github.labels = []
                        github.pr["labels"] = []
                    elif change == "head":
                        github.pr["head"]["sha"] = OTHER
                    elif change == "base":
                        github.base = OTHER
                    elif change == "draft":
                        github.pr["draft"] = True
                    elif change == "permission":
                        github.permission = {"permission": "read", "role_name": "triage", "user": ACTOR}
                    else:
                        github.gate_runs.append(run(RUN_ID + 1, gate.MERGE_PATH, number=2))
            self.github.mutate = invalidate
            with self.subTest(change=change), self.assertRaises(gate.GateError):
                self.drive()
            self.assertEqual(self.github.merges, [])

    def test_pending_ci_can_finish_but_timeout_cannot_merge(self):
        self.github.ci_runs[0]["status"] = "in_progress"
        self.github.ci_runs[0]["conclusion"] = None
        waits = []
        def complete(seconds):
            waits.append(seconds)
            self.github.ci_runs[0]["status"] = "completed"
            self.github.ci_runs[0]["conclusion"] = "success"
        self.drive(sleep=complete)
        self.assertEqual(len(waits), 1)
        self.assertEqual(len(self.github.merges), 1)
        self.github = FakeGitHub()
        self.github.ci_runs = []
        clock = iter([0, gate.WAIT_SECONDS + 1]).__next__
        with self.assertRaises(gate.GateError):
            self.drive(clock=clock)
        self.assertEqual(self.github.merges, [])

    def test_ci_rerun_changed_during_inspection_cannot_use_old_attempt(self):
        original_get = self.github.get
        def changed(path):
            result = original_get(path)
            if path.endswith(f"/actions/runs/{CI_ID}"):
                result["run_attempt"] += 1
            return result
        self.github.get = changed
        clock = iter([0, gate.WAIT_SECONDS + 1]).__next__
        with self.assertRaises(gate.GateError):
            self.drive(clock=clock)
        self.assertEqual(self.github.merges, [])

    def test_failed_canceled_and_stale_base_ci_cannot_merge(self):
        for change in ("failure", "cancelled", "action_required", "stale-base", "missing-job"):
            self.github = FakeGitHub()
            if change == "stale-base":
                self.github.ci_runs[0]["pull_requests"][0]["base"]["sha"] = OTHER
            elif change == "missing-job":
                self.github.ci_jobs.pop()
            else:
                self.github.ci_runs[0]["conclusion"] = change
            with self.subTest(change=change), self.assertRaises(gate.GateError):
                self.drive()
            self.assertEqual(self.github.merges, [])


class GitAndMergeTests(unittest.TestCase):
    def test_current_main_must_be_an_ancestor_of_the_approved_head(self):
        approval = gate.approval_from_event(event(), environment())
        def git(*args, **kwargs):
            if args == ("rev-parse", "HEAD"):
                return HEAD + "\n"
            if args == ("merge-base", "--is-ancestor", BASE, HEAD):
                raise gate.GateError("base is not an ancestor")
            return ""
        with patch.object(gate, "git", side_effect=git) as call, \
             patch.object(gate.runpy, "run_path") as classify, self.assertRaises(gate.GateError):
            gate.classify_candidate(approval)
        call.assert_any_call("merge-base", "--is-ancestor", BASE, HEAD)
        classify.assert_not_called()

    def test_squash_message_preserves_other_trailers_and_has_one_aiden(self):
        body = gate.squash_body([
            "One\n\nSigned-off-by: Dev <dev@example.invalid>\nCo-Authored-By: Aiden\n",
            "Two\n\nReviewed-by: Reviewer\nCo-authored-by: Aiden\nCo-Authored-By: Other <other@example.invalid>\n",
        ], HEAD, run())
        self.assertIn("Signed-off-by: Dev <dev@example.invalid>", body)
        self.assertIn("Reviewed-by: Reviewer", body)
        self.assertIn("Co-Authored-By: Other <other@example.invalid>", body)
        self.assertEqual(body.count("Co-Authored-By: Aiden"), 1)
        self.assertTrue(body.endswith("Co-Authored-By: Aiden\n"))

    def test_merge_cli_is_head_matched_squash_without_bypass(self):
        approval = gate.approval_from_event(event(), environment())
        with patch.object(gate.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as call:
            github = gate.GitHub(REPO)
            with patch.object(github, "get", return_value={"merged": True, "head": {"sha": HEAD},
                                                         "merge_commit_sha": OTHER}):
                github.merge(approval, "Improve", "Body\n\nCo-Authored-By: Aiden\n")
            command = call.call_args.args[0]
            self.assertEqual(command[:3], ["gh", "pr", "merge"])
            self.assertIn("--squash", command)
            self.assertEqual(command[command.index("--match-head-commit") + 1], HEAD)
            self.assertNotIn("--admin", command)
            self.assertNotIn("--auto", command)

    def test_real_git_classifier_treats_markdown_as_config_and_gate_code_as_code(self):
        root = SCRIPT.parents[2]
        with tempfile.TemporaryDirectory(prefix="fanloop-merge-classify-") as temporary:
            repo = Path(temporary)
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
            scripts = repo / ".github/scripts"
            scripts.mkdir(parents=True)
            (scripts / "classify-changes.py").write_bytes((root / ".github/scripts/classify-changes.py").read_bytes())
            def commit(message):
                subprocess.run(["git", "add", "."], cwd=repo, check=True)
                subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                                "commit", "-q", "-m", message + "\n\nCo-Authored-By: Aiden"], cwd=repo, check=True)
                return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
            base = commit("Base")
            (repo / "README.md").write_text("Documentation\n")
            head = commit("Docs")
            approval = gate.approval_from_event(event(), environment())
            approval = replace(approval, head=head, base=base)
            with patch.object(gate, "ROOT", repo), patch.dict(os.environ, {"GITHUB_OUTPUT": ""}):
                self.assertEqual(gate.classify_candidate(approval), "configuration")
                (scripts / "gate.py").write_text("print('gate')\n")
                head = commit("Gate")
                self.assertEqual(gate.classify_candidate(replace(approval, head=head)), "code")


if __name__ == "__main__":
    unittest.main()
