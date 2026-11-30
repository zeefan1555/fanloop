#!/usr/bin/env python3
"""Merge one freshly labeled, CI-verified PR head from GitHub Actions only."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import time
from urllib.parse import quote, urlencode

ROOT = Path(__file__).resolve().parents[2]
LABEL = "maintenance-auto-merge"
CI_PATH = ".github/workflows/ci.yml"
MERGE_PATH = ".github/workflows/maintenance-merge.yml"
CODE_JOBS = {"changes", "test (ubuntu-latest)", "test (macos-latest)",
             "requirement-e2e", "install-doctor", "governance"}
CONFIG_PLACEHOLDER_JOBS = {"changes", "test", "requirement-e2e", "install-doctor", "governance"}
INVALIDATIONS = {"closed", "reopened", "base_ref_changed", "convert_to_draft",
                 "ready_for_review", "head_ref_force_pushed", "head_ref_deleted",
                 "head_ref_restored", "automatic_base_change_succeeded"}
WAIT_SECONDS = 20 * 60
POLL_SECONDS = 10
AIDEN_TRAILER = "Co-Authored-By: Aiden"


class GateError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise GateError(message)


def positive(value):
    require(type(value) is int and value > 0, "missing positive GitHub identity")
    return value


def timestamp(value):
    require(isinstance(value, str) and value.endswith("Z"), "missing GitHub event timestamp")
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as error:
        raise GateError("invalid GitHub event timestamp") from error


def same_actor(actor, approval):
    return (isinstance(actor, dict) and actor.get("id") == approval.actor_id
            and actor.get("login") == approval.actor)


def ref_identity(value):
    require(isinstance(value, dict) and isinstance(value.get("repo"), dict), "missing PR repository")
    sha, ref = value.get("sha"), value.get("ref")
    require(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha), "invalid PR commit SHA")
    require(isinstance(ref, str) and ref and not any(char.isspace() for char in ref), "invalid PR ref")
    return positive(value["repo"].get("id")), ref, sha


@dataclass(frozen=True)
class Approval:
    repository: str
    repo_id: int
    number: int
    pr_id: int
    head: str
    base: str
    head_ref: str
    actor: str
    actor_id: int
    run_id: int


def approval_from_event(event, environ):
    require(environ.get("GITHUB_ACTIONS") == "true", "merge is only allowed inside GitHub Actions")
    require(environ.get("GITHUB_SERVER_URL") == "https://github.com", "unsupported GitHub server")
    require(environ.get("GITHUB_EVENT_NAME") == "pull_request", "approval requires a pull_request event")
    require(environ.get("GITHUB_RUN_ATTEMPT") == "1", "reruns cannot reuse approval; remove and re-add the label")
    require(event.get("action") == "labeled" and event.get("label", {}).get("name") == LABEL,
            "only a newly added maintenance-auto-merge label approves a head")
    repository = environ.get("GITHUB_REPOSITORY", "")
    require(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository), "invalid repository identity")
    repo = event.get("repository", {})
    require(repo.get("full_name") == repository, "event repository differs from Actions repository")
    repo_id = positive(repo.get("id"))
    pr = event.get("pull_request", {})
    head_repo, head_ref, head = ref_identity(pr.get("head"))
    base_repo, base_ref, base = ref_identity(pr.get("base"))
    require(head_repo == base_repo == repo_id and base_ref == "main", "approval requires a same-repository PR to main")
    sender = event.get("sender", {})
    actor = sender.get("login")
    require(isinstance(actor, str) and re.fullmatch(r"[A-Za-z0-9_-]+(?:\[bot\])?", actor), "missing approval actor")
    try:
        run_id = positive(int(environ.get("GITHUB_RUN_ID", "")))
    except ValueError as error:
        raise GateError("missing Actions run ID") from error
    approval = Approval(repository, repo_id, positive(event.get("number")), positive(pr.get("id")),
                        head, base, head_ref, actor, positive(sender.get("id")), run_id)
    validate_pr(pr, approval)
    return approval


def validate_pr(pr, approval):
    require(pr.get("number") == approval.number and pr.get("id") == approval.pr_id, "PR identity changed")
    require(pr.get("state") == "open" and pr.get("draft") is False and not pr.get("merged", False),
            "PR must remain open and non-draft")
    require(ref_identity(pr.get("head")) == (approval.repo_id, approval.head_ref, approval.head), "approved PR head changed")
    require(ref_identity(pr.get("base")) == (approval.repo_id, "main", approval.base), "approved PR base changed")
    require(any(label.get("name") == LABEL for label in pr.get("labels", [])), "approval label was removed")


def validate_permission(permission, approval):
    require(same_actor(permission.get("user"), approval), "permission response belongs to another actor")
    require(permission.get("permission") in {"write", "admin"}
            and permission.get("role_name") in {"write", "maintain", "admin"},
            "label actor needs repository write, maintain or admin permission")


def label_epoch(events, approval, run_created_at):
    relevant = [item for item in events if item.get("event") in INVALIDATIONS
                or (item.get("event") in {"labeled", "unlabeled"}
                    and item.get("label", {}).get("name") == LABEL)]
    for item in relevant:
        positive(item.get("id"))
        timestamp(item.get("created_at"))
    additions = [item for item in relevant if item.get("event") in {"labeled", "unlabeled"}]
    require(additions, "approval label addition is not visible in issue events")
    latest = max(additions, key=lambda item: (timestamp(item["created_at"]), item["id"]))
    require(latest["event"] == "labeled" and same_actor(latest.get("actor"), approval), "latest label addition is not this actor's approval")
    stamp = timestamp(latest["created_at"])
    require(stamp <= timestamp(run_created_at), "label was added after this approval execution was created")
    require(sum(timestamp(item["created_at"]) == stamp for item in relevant) == 1,
            "same-second approval transitions are ambiguous; add the label again later")
    require(not any(item["event"] in INVALIDATIONS and timestamp(item["created_at"]) > stamp
                    for item in relevant), "PR lifecycle changed after approval; add the label again")
    return latest


def associated_pr(run, approval):
    matches = [pr for pr in run.get("pull_requests", []) if pr.get("number") == approval.number]
    require(len(matches) == 1 and matches[0].get("id") == approval.pr_id, "workflow run is not uniquely bound to this PR")
    pr = matches[0]
    require(ref_identity(pr.get("head")) == (approval.repo_id, approval.head_ref, approval.head), "workflow PR head binding differs")
    require(ref_identity(pr.get("base")) == (approval.repo_id, "main", approval.base), "workflow PR base binding differs")


def latest_pr_run(runs, approval):
    matching = [run for run in runs if any(pr.get("number") == approval.number
                                          for pr in run.get("pull_requests", []))]
    for run in matching:
        positive(run.get("id"))
        positive(run.get("run_number"))
    return max(matching, key=lambda run: (run["run_number"], run["id"])) if matching else None


def validate_run_binding(run, approval, path):
    require(run.get("event") == "pull_request" and run.get("path") == path, "unexpected workflow source or event")
    require(run.get("repository", {}).get("id") == approval.repo_id
            and run.get("head_repository", {}).get("id") == approval.repo_id, "workflow repository differs")
    require(run.get("head_sha") == approval.head and run.get("head_branch") == approval.head_ref, "workflow source head differs")
    positive(run.get("id"))
    positive(run.get("run_number"))
    positive(run.get("run_attempt"))
    associated_pr(run, approval)


def validate_execution(current, runs, approval):
    validate_run_binding(current, approval, MERGE_PATH)
    latest = latest_pr_run(runs, approval)
    require(latest and current["id"] == latest["id"] == approval.run_id
            and current["run_number"] == latest["run_number"], "a newer PR event superseded this approval execution")
    require(current["run_attempt"] == latest.get("run_attempt") == 1, "old approval executions cannot be rerun")
    require(current.get("status") == "in_progress" and current.get("conclusion") is None,
            "approval execution is no longer active")
    require(same_actor(current.get("actor"), approval), "workflow actor differs from label actor")


def validate_ci_run(run, approval):
    validate_run_binding(run, approval, CI_PATH)


def validate_jobs(jobs, run, approval, kind):
    require(kind in {"code", "configuration"}, "unknown change classification")
    names = [job.get("name") for job in jobs]
    require(len(set(names)) == len(names), "duplicate CI jobs")
    for job in jobs:
        positive(job.get("id"))
        require(job.get("run_id") == run["id"] and job.get("run_attempt") == run["run_attempt"]
                and job.get("head_sha") == approval.head, "CI job is from another head or run attempt")
        require(job.get("status") == "completed", "CI jobs are not all completed")
    by_name = {job["name"]: job.get("conclusion") for job in jobs}
    require(by_name.get("changes") == "success", "complete-diff classification job did not pass")
    if set(names) == CODE_JOBS and all(value == "success" for value in by_name.values()):
        return
    require(kind == "configuration" and set(names) in (CODE_JOBS, CONFIG_PLACEHOLDER_JOBS)
            and all(value == "skipped" for name, value in by_name.items() if name != "changes"),
            "required code jobs failed, are missing or were only partially skipped")


def flatten_pages(pages, key=None):
    require(isinstance(pages, list), "invalid paginated GitHub response")
    values, counts = [], []
    for page in pages:
        if key is None:
            require(isinstance(page, list), "invalid GitHub array page")
            values.extend(page)
        else:
            require(isinstance(page, dict) and isinstance(page.get(key), list), "invalid GitHub object page")
            count = page.get("total_count")
            require(type(count) is int and count >= 0, "missing pagination total")
            require(key != "workflow_runs" or count < 1000, "workflow run pagination exceeds GitHub's filtered limit")
            counts.append(count)
            values.extend(page[key])
    require(not counts or (len(set(counts)) == 1 and len(values) == counts[0]), "truncated or changing GitHub pagination")
    ids = [item.get("id") for item in values]
    require(all(type(value) is int and value > 0 for value in ids) and len(set(ids)) == len(ids), "duplicate or missing paginated identities")
    return values


class GitHub:
    def __init__(self, repository):
        self.repository = repository

    def request(self, path, paginate=False):
        command = ["gh", "api", path, "--method", "GET", "-H", "Accept: application/vnd.github+json",
                   "-H", "X-GitHub-Api-Version: 2022-11-28"]
        if paginate:
            command.extend(["--paginate", "--slurp"])
        result = subprocess.run(command, capture_output=True, text=True, timeout=60)
        require(result.returncode == 0, "GitHub API request failed: " + path)
        try:
            return json.loads(result.stdout)
        except ValueError as error:
            raise GateError("invalid GitHub API JSON") from error

    def get(self, path):
        result = self.request(path)
        require(isinstance(result, dict), "expected a GitHub object")
        return result

    def pages(self, path, key=None):
        return flatten_pages(self.request(path, paginate=True), key)

    def merge(self, approval, title, body):
        command = ["gh", "pr", "merge", str(approval.number), "--repo", self.repository,
                   "--squash", "--match-head-commit", approval.head,
                   "--subject", title + " (#" + str(approval.number) + ")", "--body-file", "-"]
        result = subprocess.run(command, input=body, capture_output=True, text=True, timeout=60)
        require(result.returncode == 0, "GitHub rejected the approved-head squash merge")
        merged = self.get(f"repos/{self.repository}/pulls/{approval.number}")
        require(merged.get("merged") is True and merged.get("head", {}).get("sha") == approval.head
                and merged.get("merge_commit_sha"), "GitHub has not confirmed a completed approved-head merge")
        print(json.dumps({"merged_head": approval.head, "merge_commit_sha": merged["merge_commit_sha"]}))


def query(**parameters):
    return urlencode(parameters)


def approval_snapshot(api, approval, expected_epoch=None):
    prefix = f"repos/{approval.repository}"
    events = api.pages(f"{prefix}/issues/{approval.number}/events?per_page=100")
    current = api.get(f"{prefix}/actions/runs/{approval.run_id}")
    runs = api.pages(f"{prefix}/actions/workflows/maintenance-merge.yml/runs?" +
                     query(event="pull_request", created=">=" + current["created_at"], per_page=100), "workflow_runs")
    validate_execution(current, runs, approval)
    epoch = label_epoch(events, approval, current.get("created_at"))
    require(expected_epoch is None or epoch["id"] == expected_epoch, "approval label epoch changed")
    permission = api.get(f"{prefix}/collaborators/{quote(approval.actor, safe='')}/permission")
    validate_permission(permission, approval)
    labels = api.pages(f"{prefix}/issues/{approval.number}/labels?per_page=100")
    require(any(label.get("name") == LABEL for label in labels), "approval label is no longer active")
    base = api.get(f"{prefix}/git/ref/heads/main")
    require(base.get("object", {}).get("sha") == approval.base, "main advanced beyond the approved base")
    pr = api.get(f"{prefix}/pulls/{approval.number}")
    validate_pr(pr, approval)
    return epoch["id"], pr


def verified_ci(api, approval, kind):
    prefix = f"repos/{approval.repository}"
    runs = api.pages(f"{prefix}/actions/workflows/ci.yml/runs?" +
                     query(event="pull_request", head_sha=approval.head, per_page=100), "workflow_runs")
    selected = latest_pr_run(runs, approval)
    if selected is None:
        return None
    validate_ci_run(selected, approval)
    if selected.get("status") != "completed":
        require(selected.get("conclusion") is None and selected.get("status") in
                {"queued", "in_progress", "waiting", "pending", "requested"}, "CI has an invalid pending state")
        return None
    require(selected.get("conclusion") == "success", "latest candidate CI did not succeed")
    jobs = api.pages(f"{prefix}/actions/runs/{selected['id']}/attempts/{selected['run_attempt']}/jobs?per_page=100", "jobs")
    validate_jobs(jobs, selected, approval, kind)
    current = api.get(f"{prefix}/actions/runs/{selected['id']}")
    validate_ci_run(current, approval)
    if current["run_attempt"] != selected["run_attempt"] or current.get("status") != "completed":
        return None
    require(current.get("conclusion") == "success", "candidate CI changed during inspection")
    return current


def git(*arguments, input=None):
    result = subprocess.run(["git", *arguments], cwd=ROOT, input=input, text=True,
                            capture_output=True, timeout=60)
    require(result.returncode == 0, "Git command failed during candidate verification")
    return result.stdout


def classify_candidate(approval):
    require(git("rev-parse", "HEAD").strip() == approval.head, "checkout does not equal the approved head")
    git("cat-file", "-e", approval.base + "^{commit}")
    git("merge-base", "--is-ancestor", approval.base, approval.head)
    classifier = runpy.run_path(str(ROOT / ".github/scripts/classify-changes.py"))["classify"]
    previous = os.getcwd()
    try:
        os.chdir(ROOT)
        result = classifier("pull_request", approval.base, approval.head)
    finally:
        os.chdir(previous)
    require(result.get("head") == approval.head and result.get("reason") == "complete diff"
            and result.get("kind") in {"code", "configuration"}, "complete-diff classification is unavailable")
    return result["kind"]


def candidate_messages(approval):
    base = git("merge-base", approval.base, approval.head).strip()
    return git("log", "--reverse", "--format=%B%x00", base + ".." + approval.head).split("\0")


def squash_body(messages, head, ci):
    trailers = []
    for message in messages:
        for trailer in git("interpret-trailers", "--parse", input=message).splitlines():
            key, separator, value = trailer.partition(":")
            if separator and key.strip().lower() == "co-authored-by" and value.strip() == "Aiden":
                continue
            trailers.append(trailer)
    trailers.append(AIDEN_TRAILER)
    body = (f"CI-verified head: {head}\n"
            f"CI run: {ci['id']} (attempt {ci['run_attempt']})\n\n")
    return body + "\n".join(trailers) + "\n"


def run_gate(event, environ, api, clock=time.monotonic, sleep=time.sleep):
    approval = approval_from_event(event, environ)
    epoch, _ = approval_snapshot(api, approval)
    kind = classify_candidate(approval)
    deadline = clock() + WAIT_SECONDS
    while True:
        approval_snapshot(api, approval, epoch)
        ci = verified_ci(api, approval, kind)
        if ci:
            body = squash_body(candidate_messages(approval), approval.head, ci)
            final_ci = verified_ci(api, approval, kind)
            if final_ci and (final_ci["id"], final_ci["run_attempt"]) == (ci["id"], ci["run_attempt"]):
                _, pr = approval_snapshot(api, approval, epoch)
                api.merge(approval, pr["title"], body)
                return
        require(clock() < deadline, "timed out waiting for complete candidate CI; add the label again after CI passes")
        print("Waiting for complete CI on the approved head.", flush=True)
        sleep(POLL_SECONDS)


def main():
    with open(os.environ["GITHUB_EVENT_PATH"]) as source:
        event = json.load(source)
    run_gate(event, os.environ, GitHub(os.environ["GITHUB_REPOSITORY"]))


if __name__ == "__main__":
    try:
        main()
    except (GateError, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        # Do not dump API responses, credentials, commit messages or subprocess stderr.
        print("Merge gate stopped: " + str(error), file=sys.stderr)
        raise SystemExit(1)
