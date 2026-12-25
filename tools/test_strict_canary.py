#!/usr/bin/env python3
"""Tests for tools/strict_canary.py — the Layer-3 stale-base refusal probe.

The probe talks to GitHub, so the contract worth pinning is the *verdict logic*
and the safety rules around it. A scripted fake API substitutes for the REST
surface; nothing here touches the network or this repository.

Pinned contracts:
  * a refused stale merge plus a refresh that becomes mergeable is a PASS, and
    the throwaway pull request and branch are cleaned up;
  * a merge that is ACCEPTED is a protection regression, not a pass;
  * a 401/403 refusal is inconclusive (the token cannot merge at all, so a
    refusal proves nothing about staleness), and a status other than the
    recorded 405 is inconclusive too;
  * a head that never reports `behind` fails, and so does a refresh that never
    reaches `clean` — the refusal must be attributable to staleness;
  * the merge is never attempted unless a green required check sits on the head
    (otherwise "refused" could just mean "required check never reported");
  * the read-back of that green check polls the eventually consistent
    check-runs list until poll_timeout, at both the pre-merge and post-refresh
    heads, accepts only the run whose id the POST returned (on that head,
    completed, success), and fails with the same message when it never shows;
  * every wait is bounded: poll_timeout and poll_interval must be finite and
    positive (refused before any call; the CLI exits 2), and no poll sleep runs
    past the deadline (a read's retry delays are not poll sleeps: a read being
    retried at the deadline finishes its tries, and nothing is polled after it);
  * a read answering 5xx or nothing is retried (4 tries, 2/5/10 s apart); one
    that never answers exits 3 as "GitHub unavailable", unless cleanup failed
    too (then exit 1); writes and the merge attempt are never retried;
  * the new branch ref is seen at its base before the marker is written on it
    (the write is never retried), and seen to name the marker commit before
    the compare, which names that commit; malformed listing entries never raise;
  * the read-back pages through the head's runs of that name, so the probe's
    run is found past the first page, and paging is bounded: by a page cap,
    and by the deadline, after which no further page is requested;
  * a step the probe needs being refused for configuration reasons (token scopes,
    or a repository policy blocking Actions-created pull requests) exits 3 as
    "cannot probe" — neither a pass nor a protection verdict;
  * cleanup runs on every path, a cleanup failure fails the run, and no ref is
    deleted when the ref was never created;
  * the pull request, its title/body, the marker and the synthetic check run all
    say what they are, so nobody mistakes them for real work or gate evidence.

The fake API substitutes for the REST surface *after* decoding, so the HTTP
client has its own tests over a stubbed transport: an early version of this tool
decoded only JSON objects and silently discarded the commits listing (an array),
which the scripted fake could not reveal because it hands back parsed payloads.
"""
from __future__ import annotations

import contextlib
import hashlib
import http.server
import importlib.util
import io
import json
import os
import signal
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("strict_canary", TOOLS / "strict_canary.py")
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)

REPO = "o/r"
TIP = "a" * 40
BASE = "b" * 40
HEAD1 = "1" * 40
SAME_WORKFLOWS = [("regression-gate.yml", "9" * 40)]  # every commit's, unless a test sets its own
OTHER_WORKFLOWS = [("regression-gate.yml", "8" * 40)]
HEAD2 = "2" * 40


class Clock:
    """Monotonic source that advances on every read, so polls terminate."""

    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        self.t += 1.0
        return self.t


class FakeApi:
    """Scripted stand-in for GitHub's REST API. Records every call."""

    def __init__(
        self,
        *,
        merge_status: int = 405,
        merge_message: str = 'Required status check "regression-gate" is expected',
        states: tuple[str, ...] = ("unknown", "behind"),
        refreshed_state: str = "clean",
        check_runs_green: bool = True,
        create_ref_status: int = 201,
        check_runs_status: int = 201,
        pulls_status: int = 201,
        delete_status: int = 204,
        close_status: int = 200,
        update_branch_status: int = 202,
        refresh_delay: int | None = 0,
        mergeable: bool = True,
        compare: tuple[int, int] = (3, 1),
        check_runs_lag: dict[str, int | None] | None = None,
        foreign_green_runs: tuple[str, ...] = (),
        listing_junk: tuple = (),
        check_run_post_body: dict | None = None,
        ref_lag: int | None = 0,
        ref_lag_status: int = 200,
        branch_lag: int | None = 0,
        listing_filler: int = 0,
        lose_response: dict | None = None,
        existing_refs: tuple[str, ...] = (),
    ):
        self.calls: list[tuple[str, str, dict | None]] = []
        self.merge_status = merge_status
        self.merge_message = merge_message
        self._states = list(states)
        self.refreshed_state = refreshed_state
        self.check_runs_green = check_runs_green
        self.create_ref_status = create_ref_status
        self.check_runs_status = check_runs_status
        self.pulls_status = pulls_status
        self.delete_status = delete_status
        self.close_status = close_status
        self.update_branch_status = update_branch_status
        self.refresh_delay = refresh_delay
        self.mergeable = mergeable
        self.compare = compare
        # head -> how many check-runs listings miss the green run after it was
        # created (GitHub's list is eventually consistent); None means it never
        # shows up. Heads not named show it at once.
        self.check_runs_lag = dict(check_runs_lag or {})
        self.check_runs_gets: dict[str, int] = {}  # every listing, read-back or not
        # Heads that also carry a green `regression-gate` run this probe did not
        # create (another workflow's, or a stale one): listed with a foreign id.
        self.foreign_green_runs = set(foreign_green_runs)
        # Malformed entries put in front of every listing's check_runs.
        self.listing_junk = list(listing_junk)
        # Replaces the POST check-runs response body when set.
        self.check_run_post_body = check_run_post_body
        # How many reads of the throwaway branch ref miss the marker commit
        # (None: it never shows), and the status those reads answer with: 200
        # with the base sha, or 404 for a ref not visible yet.
        self.ref_lag = ref_lag
        self.ref_lag_status = ref_lag_status
        self.ref_gets = 0  # every read of the branch ref
        self.marker_ref_gets = 0  # the reads after the marker commit
        # How many reads of the branch ref answer 404 after it was created (None:
        # it never shows). While it is not visible the contents PUT that writes
        # the marker on it answers 404 too, as GitHub does for a missing branch.
        self.branch_lag = branch_lag
        self.branch_ref_gets = 0  # the reads before the marker commit
        self.marker_written = False
        self.marker_puts = 0
        # Other green runs of the same name listed before the probe's own, so
        # that a large filler pushes the probe's run past the first page.
        self.listing_filler = listing_filler
        self.created_runs: list[dict] = []
        # Creates whose response is lost: {"refs" | "pulls": mode}. "transport"
        # creates the object and then raises TransportError; an int status
        # creates it and answers that status (a 5xx after the fact); "before"
        # raises TransportError without creating anything.
        self.lose_response = dict(lose_response or {})
        self.ref_exists = False
        self.ref_sha: str | None = None  # where the throwaway ref points once created
        self.precreate_ref_gets = 0  # reads of the ref before it was created
        self.marker_commits: list[dict] = []  # POST git/commits bodies
        self.trees: list[dict] = []  # POST git/trees bodies
        # PR listing knobs for the lost-create reconcile: empty listings before
        # the PR shows, a raw payload to return instead, and extra matching PRs.
        self.pulls_lag = 0
        self.pulls_listing_override = None
        self.pr_duplicates = 0
        self.pulls_gets = 0
        self.pr_post_body: dict | None = None
        # Other people's open pull requests: dicts with number, title, head and
        # base. Deleting a branch closes every open pull request that heads it,
        # as GitHub does; closed_by_delete records which.
        self.foreign_prs: list[dict] = []
        self.closed_by_delete: list[int] = []
        self.pr_closed = False
        self.stale_after_close = False  # the listing still shows this run's PR after it closed
        self.pr_number_override = None  # the number the listing reports for this run's PR
        # Payloads the PR listing returns first, one per read, before the model.
        self.pulls_listing_sequence: list = []
        # The commit update-branch makes: its parents (update-branch merges the
        # base into the head, so [old head, main's tip]); main's tip once the
        # branch is refreshed; and what compare says of <commit>...<main tip>.
        self.refresh_parents = [HEAD1, TIP]
        self.main_tip_after_refresh: str | None = None
        self.ancestor_status = "ahead"
        self.refresh_parents_raw = None  # a raw parents value to return instead, malformed or not
        # Refs left behind by an earlier run: creating one again answers 422.
        self.existing_refs = set(existing_refs)
        self.ref_sha_override: str | None = None  # what an existing ref points at, if not BASE
        self.pr_opened = False
        self.pr_title_override: str | None = None
        self.pr_head_override: str | None = None
        self.pr_head_sha_override: str | None = None
        self.refreshed = False
        self._refresh_countdown: int | None = None
        self.check_run_heads: list[str] = []
        self._consumed_state = "unknown"

    # --- helpers -----------------------------------------------------------

    def _history(self) -> list[str]:
        return getattr(self, "history", [TIP, "f" * 40, BASE])

    def _branch_hidden(self) -> bool:
        if self.branch_lag is None:
            return True
        return self.branch_lag > 0 and self.marker_ref_gets <= self.branch_lag

    def calls_matching(self, method: str, needle: str) -> list[tuple[str, str, dict | None]]:
        return [c for c in self.calls if c[0] == method and needle in c[1]]

    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        self.calls.append((method, path, body))
        repo_prefix = f"/repos/{REPO}"

        if method == "GET" and path == f"{repo_prefix}/commits/main":
            if self.refreshed and self.main_tip_after_refresh:
                return 200, {"sha": self.main_tip_after_refresh}
            return 200, {"sha": TIP}

        if method == "GET" and path.startswith(f"{repo_prefix}/commits?sha=main"):
            # GitHub's listing is by date, so a merged branch's own commits sit among main's.
            listing = getattr(self, "date_listing", None) or self._history()
            return 200, [{"sha": sha} for sha in listing]

        if method == "GET" and path.startswith(f"{repo_prefix}/contents/.github/workflows?ref="):
            ref = path.split("?ref=", 1)[1]
            listing = getattr(self, "workflow_listing", {}).get(ref, SAME_WORKFLOWS)
            if listing is None:
                return 404, {"message": "Not Found"}
            return 200, [{"name": name, "sha": sha, "type": "file"} for name, sha in listing]

        if method == "POST" and path == f"{repo_prefix}/git/refs":
            lost = self.lose_response.get("refs")
            if lost == "before":
                raise sc.TransportError("POST git/refs: TimeoutError: timed out")
            if (body or {}).get("ref") in self.existing_refs:
                return 422, {"message": "Reference already exists"}
            if self.create_ref_status >= 300:
                return self.create_ref_status, {"message": "Resource not accessible by integration"}
            self.ref_exists = True
            self.ref_sha = (body or {}).get("sha")
            if lost == "transport":
                raise sc.TransportError("POST git/refs: TimeoutError: timed out")
            if isinstance(lost, int):
                return lost, {"message": "Server Error"}
            return self.create_ref_status, {"ref": (body or {}).get("ref", "")}

        if method == "PUT" and path.startswith(f"{repo_prefix}/contents/"):
            # The marker write on the branch that older heads used; the probe
            # now builds the marker commit with the git data API instead.
            self.marker_puts += 1
            if self._branch_hidden() or self.ref_sha is None:
                return 404, {"message": f"Branch {(body or {}).get('branch')} not found"}
            self.marker_written = True
            self.ref_sha = HEAD1
            return 201, {"commit": {"sha": HEAD1}}

        if method == "GET" and path.startswith(f"{repo_prefix}/git/commits/"):
            sha = path.rsplit("/", 1)[1]
            history = self._history()
            if sha in history:  # main's first-parent line, newest first; each commit its own tree
                i = history.index(sha)
                tree = getattr(self, "commit_trees", {}).get(sha, hashlib.sha1(sha.encode()).hexdigest())
                parents = [history[i + 1]] if i + 1 < len(history) else []
                merged = getattr(self, "second_parents", {}).get(sha)  # a merge's second parent: main's are merges
                if merged:
                    parents.append(merged)
                return 200, {"sha": sha, "tree": {"sha": tree}, "parents": [{"sha": parent} for parent in parents]}
            parents = {HEAD2: self.refresh_parents, HEAD1: [BASE]}.get(sha, [])
            raw = [{"sha": parent} for parent in parents]
            if sha == HEAD2 and self.refresh_parents_raw is not None:
                raw = self.refresh_parents_raw
            return 200, {"sha": sha, "tree": {"sha": "7" * 40}, "parents": raw}

        if method == "GET" and path.startswith(f"{repo_prefix}/git/trees/"):
            # Unless a test lists its trees, commits differ in nothing but their workflow files.
            listing = getattr(self, "tree_listing", {}).get(path.rsplit("/", 1)[1], [("README.md", "blob", "ff" * 20)])
            return 200, {"truncated": False, "tree": [
                {"path": name, "mode": "040000" if kind == "tree" else "100644", "type": kind, "sha": sha}
                for name, kind, sha in listing]}

        if method == "POST" and path == f"{repo_prefix}/git/trees":
            self.trees.append(body or {})
            return 201, {"sha": "8" * 40}

        if method == "POST" and path == f"{repo_prefix}/git/commits":
            self.marker_commits.append(body or {})
            return 201, {"sha": HEAD1, "message": (body or {}).get("message")}

        if method == "GET" and path.startswith(f"{repo_prefix}/git/ref/heads/"):
            self.ref_gets += 1
            name = "refs/heads/" + path.split("/git/ref/heads/", 1)[1]
            if name in self.existing_refs:
                return 200, {"ref": name, "object": {"sha": "e" * 40}}
            if self.ref_sha is None:
                self.precreate_ref_gets += 1
                return 404, {"message": "Not Found"}
            # Reads after the create: hidden for branch_lag reads, then stale
            # (ref_lag reads at the base, or ref_lag_status), then the sha the
            # ref was created at (or ref_sha_override).
            self.marker_ref_gets += 1
            self.branch_ref_gets += 1
            if self._branch_hidden():
                return 404, {"message": "Not Found"}
            seen = self.marker_ref_gets - (self.branch_lag or 0)
            if self.ref_lag is None or seen <= self.ref_lag:
                if self.ref_lag_status != 200:
                    return self.ref_lag_status, {"message": "Not Found"}
                return 200, {"ref": name, "object": {"sha": BASE}}
            current = HEAD2 if (self.refreshed and self.ref_sha == HEAD1) else self.ref_sha
            return 200, {"ref": name, "object": {"sha": self.ref_sha_override or current}}

        if method == "GET" and path.startswith(f"{repo_prefix}/compare/") and "/compare/main..." not in path:
            return 200, {"status": self.ancestor_status}

        if method == "GET" and path.startswith(f"{repo_prefix}/compare/"):
            behind, ahead = self.compare
            return 200, {"status": "behind" if behind else "ahead", "behind_by": behind, "ahead_by": ahead}

        if method == "POST" and path == f"{repo_prefix}/check-runs":
            if self.check_runs_status >= 300:
                self.check_run_heads.append((body or {}).get("head_sha", ""))
                return self.check_runs_status, {"message": "Resource not accessible by integration"}
            self.check_run_heads.append((body or {}).get("head_sha", ""))
            run = {
                "id": 1000 + len(self.check_run_heads),
                "name": (body or {}).get("name"),
                "head_sha": (body or {}).get("head_sha"),
                "status": (body or {}).get("status"),
                "conclusion": (body or {}).get("conclusion"),
            }
            self.created_runs.append(run)
            if self.check_run_post_body is not None:
                return self.check_runs_status, self.check_run_post_body
            return self.check_runs_status, dict(run)

        if method == "GET" and path.split("?")[0].endswith("/check-runs"):
            if not self.check_runs_green:
                return 200, {"check_runs": []}
            bare, _, query = path.partition("?")
            params = dict(part.split("=", 1) for part in query.split("&") if "=" in part)
            page = int(params.get("page", 1))
            per_page = int(params.get("per_page", 30))
            head = bare.split("/commits/")[1].split("/check-runs")[0]
            if page == 1:
                self.check_runs_gets[head] = self.check_runs_gets.get(head, 0) + 1
            listed = list(self.listing_junk)
            listed.extend(
                # Ids from 100000 up never collide with the probe's own (1001, 1002).
                {"id": 100000 + i, "name": sc.CHECK_NAME, "status": "completed",
                 "conclusion": "success", "head_sha": head}
                for i in range(self.listing_filler)
            )
            if head in self.foreign_green_runs:
                listed.append({"id": 7, "name": sc.CHECK_NAME, "status": "completed",
                               "conclusion": "success", "head_sha": head})
            hidden = False
            if head in self.check_runs_lag:
                lag = self.check_runs_lag[head]
                hidden = lag is None or self.check_runs_gets[head] <= lag
            if not hidden:
                listed.extend(dict(run) for run in self.created_runs if run["head_sha"] == head)
            start = (page - 1) * per_page
            return 200, {"total_count": len(listed), "check_runs": listed[start:start + per_page]}

        if method == "POST" and path == f"{repo_prefix}/pulls":
            lost = self.lose_response.get("pulls")
            if lost == "before":
                raise sc.TransportError("POST pulls: TimeoutError: timed out")
            if self.pulls_status >= 300:
                return self.pulls_status, {
                    "message": "GitHub Actions is not permitted to create or approve pull requests."
                }
            self.pr_opened = True
            self.pr_title = (body or {}).get("title")
            if lost == "transport":
                raise sc.TransportError("POST pulls: TimeoutError: timed out")
            if isinstance(lost, int):
                return lost, {"message": "Server Error"}
            if self.pr_post_body is not None:
                return self.pulls_status, self.pr_post_body
            return self.pulls_status, {"number": 99, "html_url": "https://example.invalid/pull/99"}

        if method == "GET" and path.startswith(f"{repo_prefix}/pulls?"):
            self.pulls_gets += 1
            if self.pulls_listing_sequence:
                return 200, self.pulls_listing_sequence.pop(0)
            if self.pulls_listing_override is not None:
                return 200, self.pulls_listing_override
            import urllib.parse
            branch = urllib.parse.unquote(path.split("head=")[1].split("&")[0]).split(":", 1)[1]
            listed = [dict(pr) for pr in self.foreign_prs
                      if pr.get("state") == "open" and pr["head"]["ref"] == branch]
            if self.pulls_gets <= self.pulls_lag:
                return 200, []
            ours_open = self.pr_opened and (not self.pr_closed or self.stale_after_close)
            if ours_open:
                head_sha = HEAD2 if self.refreshed else HEAD1
                listed = [{
                    "number": (self.pr_number_override if self.pr_number_override is not None else 99 + i),
                    "state": "open",
                    "title": self.pr_title_override or self.pr_title,
                    "head": {"ref": self.pr_head_override or branch,
                             "sha": self.pr_head_sha_override or head_sha},
                    "base": {"ref": "main"},
                } for i in range(1 + self.pr_duplicates)] + listed
            return 200, listed

        if method == "PATCH" and path.startswith(f"{repo_prefix}/pulls/"):
            if path == f"{repo_prefix}/pulls/99" and self.close_status < 300:
                self.pr_closed = True
            return self.close_status, {}

        if method == "PUT" and path == f"{repo_prefix}/pulls/99/merge":
            return self.merge_status, {"message": self.merge_message} if self.merge_status >= 300 else {
                "sha": HEAD1,
                "merged": True,
                "message": "Pull Request successfully merged",
            }

        if method == "PUT" and path == f"{repo_prefix}/pulls/99/update-branch":
            # 202 Accepted: the branch moves asynchronously, unless refresh_delay is
            # None, which scripts "accepted but never actually refreshed".
            if self.update_branch_status < 300 and self.refresh_delay is not None:
                self._refresh_countdown = self.refresh_delay
                if self.refresh_delay == 0:
                    self.refreshed = True
            return self.update_branch_status, {"message": "Updating pull request branch."}

        if method == "GET" and path == f"{repo_prefix}/pulls/99":
            if self._refresh_countdown is not None and self._refresh_countdown > 0:
                self._refresh_countdown -= 1
                if self._refresh_countdown == 0:
                    self.refreshed = True
            if self.refreshed:
                state = self.refreshed_state
            else:
                state = self._states.pop(0) if self._states else self._consumed_state
                self._consumed_state = state
            return 200, {
                "number": 99,
                "mergeable": self.mergeable,
                "mergeable_state": state,
                "head": {"sha": HEAD2 if self.refreshed else HEAD1},
            }

        if method == "DELETE" and path.startswith(f"{repo_prefix}/git/refs/heads/"):
            if self.delete_status < 300:
                branch = path.split("/git/refs/heads/", 1)[1]
                for pr in self.foreign_prs:
                    if pr.get("state") == "open" and pr["head"]["ref"] == branch:
                        pr["state"] = "closed"
                        self.closed_by_delete.append(pr["number"])
                if self.pr_opened and not self.pr_closed:
                    self.pr_closed = True
                    self.closed_by_delete.append(99)
            return self.delete_status, {}

        raise AssertionError(f"unscripted call: {method} {path}")


def run_probe(api: FakeApi, **kwargs) -> tuple[sc.StrictCanary, int]:
    canary = sc.StrictCanary(
        api,
        REPO,
        run_id="test-run",
        poll_timeout=6.0,
        poll_interval=1.0,
        sleep=lambda _seconds: None,
        monotonic=Clock(),
        **kwargs,
    )
    return canary, canary.run()


class RefusalProbe(unittest.TestCase):
    def test_refused_stale_merge_then_mergeable_refresh_passes(self):
        api = FakeApi()
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertTrue(canary.ok)
        joined = " | ".join(canary.steps)
        self.assertIn("head-is-stale", joined)
        self.assertIn("merge-refused", joined)
        self.assertIn("refreshed-state", joined)

    def test_cleanup_closes_the_pr_and_deletes_the_branch(self):
        api = FakeApi()
        _, code = run_probe(api)
        self.assertEqual(code, 0)
        self.assertEqual(len(api.calls_matching("PATCH", "/pulls/99")), 1)
        self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1)

    def test_merge_is_attempted_exactly_once(self):
        api = FakeApi()
        run_probe(api)
        self.assertEqual(len(api.calls_matching("PUT", "/merge")), 1)

    def test_green_check_is_placed_on_both_heads(self):
        api = FakeApi()
        run_probe(api)
        self.assertEqual(api.check_run_heads, [HEAD1, HEAD2])


class ProtectionRegressed(unittest.TestCase):
    def test_accepted_merge_is_not_a_pass(self):
        api = FakeApi(merge_status=200)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertTrue(canary.merged)
        self.assertIn("PROTECTION REGRESSED", canary.failure)
        self.assertIn(sc.MARKER_PATH, canary.failure)

    def test_cleanup_still_runs_after_a_regression(self):
        api = FakeApi(merge_status=200)
        run_probe(api)
        self.assertEqual(len(api.calls_matching("PATCH", "/pulls/99")), 1)
        self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1)

    def test_regression_is_banner_in_the_rendered_report(self):
        api = FakeApi(merge_status=200)
        canary, _ = run_probe(api)
        report = sc.render(canary)
        self.assertIn("!!", report)
        self.assertIn("\nstrict-canary: FAIL", report)


class InconclusiveIsNotAPass(unittest.TestCase):
    def test_permission_refusal_is_inconclusive(self):
        api = FakeApi(merge_status=403)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertIn("inconclusive", canary.failure)
        self.assertIn("permission refusal", canary.failure)

    def test_unexpected_refusal_status_is_inconclusive(self):
        api = FakeApi(merge_status=422)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertIn("inconclusive", canary.failure)
        self.assertIn(str(sc.MERGE_REFUSED_STATUS), canary.failure)

    def test_state_that_never_becomes_behind_fails(self):
        api = FakeApi(states=("clean",))
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertIn(sc.STATE_BEHIND, canary.failure)
        self.assertEqual(api.calls_matching("PUT", "/merge"), [], "must not attempt a merge when not stale")

    def test_refresh_that_never_becomes_mergeable_fails(self):
        api = FakeApi(refreshed_state="blocked")
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertIn("blocked", canary.failure)
        self.assertIn("staleness", canary.failure)

    def test_positive_control_failure_names_what_is_pending(self):
        # A bare "state was blocked" is not diagnosable; the failure has to say
        # which checks are on the refreshed head.
        api = FakeApi(refreshed_state="blocked")
        canary, _ = run_probe(api)
        self.assertIn("checks on head", canary.failure)
        self.assertIn(sc.CHECK_NAME, canary.failure)

    def test_unstable_after_refresh_counts_as_no_longer_stale(self):
        # GitHub reports `unstable` for mergeable-with-pending-non-required-checks
        # and reserves `blocked` for a required check, so `unstable` means the
        # staleness block is gone. Seen for real on the first working CI dispatch.
        api = FakeApi(refreshed_state="unstable")
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertIn("unstable", " | ".join(canary.steps))
        self.assertIn("mergeable=True", " | ".join(canary.steps))

    def test_conflicting_refresh_fails_even_when_not_behind(self):
        # `clean` next to mergeable=false must not pass: the point is a merge that
        # staleness is no longer holding up.
        api = FakeApi(refreshed_state="clean", mergeable=False)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertIn("mergeable=False", canary.failure)

    def test_update_branch_refusal_is_inconclusive(self):
        api = FakeApi(update_branch_status=422)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertIn("inconclusive", canary.failure)
        self.assertIn("positive control", canary.failure)

    def test_refresh_that_lands_late_is_tolerated(self):
        # update-branch answers 202 and moves the branch afterwards; the first CI run
        # read the head too early and reported the refresh as having failed.
        api = FakeApi(refresh_delay=3)
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertIn("refreshed", " | ".join(canary.steps))

    def test_head_that_never_moves_fails_the_positive_control(self):
        api = FakeApi(refresh_delay=None)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertIn("never moved", canary.failure)
        self.assertIn("positive control", canary.failure)


class SafetyRules(unittest.TestCase):
    def test_merge_is_never_attempted_without_a_green_check(self):
        api = FakeApi(check_runs_green=False)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertIn(sc.CHECK_NAME, canary.failure)
        self.assertEqual(api.calls_matching("PUT", "/merge"), [])
        self.assertEqual(api.calls_matching("POST", "/pulls"), [])

    def test_cleanup_failure_fails_an_otherwise_passing_run(self):
        api = FakeApi(delete_status=403)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertTrue(canary.cleanup_failed)
        self.assertIn("cleanup failed", canary.failure)
        self.assertIn("must not be left behind", canary.failure)

    def test_ref_creation_failure_is_reported_with_the_needed_permission(self):
        api = FakeApi(create_ref_status=403)
        canary, code = run_probe(api)
        self.assertEqual(code, 3, "scopes/policy are an environment gap, not a verdict")
        self.assertTrue(canary.blocked)
        self.assertIn("contents: write", canary.failure)
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [],
                         "no ref was created, so none may be deleted")

    def test_compare_saying_not_stale_fails_before_any_pr(self):
        api = FakeApi(compare=(0, 1))
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertIn("not stale-with-a-commit", canary.failure)
        self.assertEqual(api.calls_matching("POST", "/pulls"), [])


class SleepClock:
    """A clock that moves only when the probe sleeps, so the time a poll spends
    is exactly the sum of its sleeps and the deadline can be checked precisely."""

    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


def readback_gets(api: FakeApi, head: str) -> int:
    """How many check-runs listings of `head` the read-back made: the GETs that
    directly follow the POST of the synthetic run for that head. (A failed
    positive control lists the head's checks again for its message; that later
    GET is not part of the read-back and is not counted.)"""
    posts = [
        i for i, (method, path, body) in enumerate(api.calls)
        if method == "POST" and path.endswith("/check-runs") and (body or {}).get("head_sha") == head
    ]
    assert len(posts) == 1, f"expected one synthetic run on {head[:7]}, saw {len(posts)}"
    count = 0
    for method, path, _ in api.calls[posts[0] + 1:]:
        if method == "GET" and path.split("?")[0].endswith(f"/commits/{head}/check-runs"):
            count += 1
        else:
            break
    return count


def wait_reads(api: FakeApi) -> int:
    """How many reads of the throwaway ref the probe's wait made: the GETs that
    directly follow the ref's create. (Cleanup reads the ref again before any
    delete; those later reads are not counted.)"""
    posts = [i for i, c in enumerate(api.calls) if c[0] == "POST" and c[1].endswith("/git/refs")]
    assert len(posts) == 1, posts
    count = 0
    for method, path, _ in api.calls[posts[0] + 1:]:
        if method == "GET" and "/git/ref/heads/" in path:
            count += 1
        else:
            break
    return count


def run_probe_clocked(api: FakeApi, poll_timeout: float = 6.0) -> tuple[sc.StrictCanary, int, SleepClock]:
    clock = SleepClock()
    canary = sc.StrictCanary(
        api,
        REPO,
        run_id="test-run",
        poll_timeout=poll_timeout,
        poll_interval=1.0,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )
    return canary, canary.run(), clock


class CheckRunReadBack(unittest.TestCase):
    """After creating the synthetic check run the probe reads the commit's
    check-runs list back. That list is eventually consistent: run 47914928250
    (2026-12-07) failed once at the pre-merge read-back (46ebf73) and, on its
    re-run, at the post-refresh one (efab7aa), each time on a single GET that ran
    before the new run was listed. The read-back has to poll, within
    poll_timeout, and still fail with the same message when the run never shows."""

    MISSING = "after creating one"

    def test_pre_merge_read_back_that_lands_on_the_third_get_passes(self):
        api = FakeApi(check_runs_lag={HEAD1: 2})
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(readback_gets(api, HEAD1), 3)
        self.assertIn("green-check(pre-merge)", " | ".join(canary.steps))
        self.assertEqual(len(api.calls_matching("PUT", "/merge")), 1)
        self.assertEqual(len(api.calls_matching("POST", "/check-runs")), 2,
                         "polling reads the list again; it must not create more runs")

    def test_pre_merge_read_back_that_never_lands_fails_after_the_timeout(self):
        api = FakeApi(check_runs_lag={HEAD1: None})
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn(f"no green {sc.CHECK_NAME} check run on {HEAD1[:7]} {self.MISSING}", canary.failure)
        self.assertIn("tell a stale refusal from a missing check", canary.failure)
        # Polled at poll_interval until poll_timeout had passed, then gave up.
        self.assertEqual(clock.sleeps, [1.0] * 6)
        self.assertEqual(readback_gets(api, HEAD1), 7)
        self.assertEqual(len(api.calls_matching("POST", "/check-runs")), 1)
        # Same safety rule as before: no pull request, no merge attempt.
        self.assertEqual(api.calls_matching("POST", "/pulls"), [])
        self.assertEqual(api.calls_matching("PUT", "/merge"), [])
        self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1)

    def test_post_refresh_read_back_that_lands_on_the_third_get_passes(self):
        api = FakeApi(check_runs_lag={HEAD2: 2})
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(readback_gets(api, HEAD2), 3)
        self.assertIn("green-check(post-refresh)", " | ".join(canary.steps))
        self.assertIn("refreshed-state", " | ".join(canary.steps))

    def test_post_refresh_read_back_that_never_lands_fails_after_the_timeout(self):
        api = FakeApi(check_runs_lag={HEAD2: None})
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn(f"no green {sc.CHECK_NAME} check run on {HEAD2[:7]} {self.MISSING}", canary.failure)
        self.assertIn("merge-refused", " | ".join(canary.steps))
        self.assertNotIn("refreshed-state", " | ".join(canary.steps))
        self.assertEqual(readback_gets(api, HEAD2), 7)
        self.assertEqual(clock.sleeps[-6:], [1.0] * 6)
        self.assertEqual(len(api.calls_matching("PATCH", "/pulls/99")), 1)
        self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1)

    def test_read_back_does_not_sleep_when_the_run_is_listed_at_once(self):
        api = FakeApi()
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual((readback_gets(api, HEAD1), readback_gets(api, HEAD2)), (1, 1))

    def test_non_200_read_back_still_fails_at_once(self):
        # A 4xx is an answer and fails at once; a 5xx is retried (ReadRetry).
        class FailingList(FakeApi):
            def call(self, method, path, body=None):
                if method == "GET" and path.split("?")[0].endswith(f"/commits/{HEAD1}/check-runs"):
                    self.calls.append((method, path, body))
                    return 422, {}
                return super().call(method, path, body)

        api = FailingList()
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn(f"GET commits/{HEAD1[:7]}/check-runs -> HTTP 422", canary.failure)
        self.assertEqual(len(api.calls_matching("GET", f"/commits/{HEAD1}/check-runs")), 1)
        self.assertEqual(clock.sleeps, [])


class ReviewRound1(unittest.TestCase):
    """GPT review of #202 at 087944c: F1 (the read-back must find the run this
    probe created, not any green run of that name), F2 (finite, positive
    polling arguments; a sleep never runs past the deadline), F3 (the marker
    commit is confirmed on the branch ref before the compare, which compares the
    commit itself; malformed listing entries do not raise)."""

    # F1 ------------------------------------------------------------------

    def test_f1_a_foreign_green_run_does_not_satisfy_the_read_back(self):
        # A green regression-gate run that this probe did not create is on the
        # head, and the probe's own run is never listed.
        api = FakeApi(foreign_green_runs=(HEAD1,), check_runs_lag={HEAD1: None})
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn(f"no green {sc.CHECK_NAME} check run on {HEAD1[:7]} after creating one", canary.failure)
        self.assertEqual(api.calls_matching("POST", "/pulls"), [])
        self.assertEqual(clock.sleeps, [1.0] * 6)

    def test_f1_the_read_back_names_the_created_run(self):
        api = FakeApi(foreign_green_runs=(HEAD1, HEAD2))
        canary, code, _ = run_probe_clocked(api)
        self.assertEqual(code, 0, canary.failure)
        joined = " | ".join(canary.steps)
        self.assertIn(f"check run {api.created_runs[0]['id']}", joined)
        self.assertIn(f"check run {api.created_runs[1]['id']}", joined)

    def test_f1_a_listed_run_with_our_id_but_another_conclusion_is_not_green(self):
        class Rewritten(FakeApi):
            def call(self, method, path, body=None):
                status, payload = super().call(method, path, body)
                if method == "GET" and path.split("?")[0].endswith(f"/commits/{HEAD1}/check-runs"):
                    for run in payload["check_runs"]:
                        if isinstance(run, dict) and run.get("id") == 1001:
                            run["conclusion"] = "failure"
                return status, payload

        api = Rewritten()
        canary, code, _ = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn("after creating one", canary.failure)
        self.assertEqual(api.calls_matching("POST", "/pulls"), [])

    def test_f1_a_create_response_without_an_id_fails_at_once(self):
        api = FakeApi(check_run_post_body={"name": sc.CHECK_NAME})
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn("carried no id", canary.failure)
        self.assertEqual(api.calls_matching("GET", f"/commits/{HEAD1}/check-runs"), [])
        self.assertEqual(api.calls_matching("POST", "/pulls"), [])

    def test_f1_a_create_response_for_another_head_fails_at_once(self):
        api = FakeApi(check_run_post_body={
            "id": 5, "name": sc.CHECK_NAME, "head_sha": "9" * 40,
            "status": "completed", "conclusion": "success",
        })
        canary, code, _ = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn("999999", canary.failure)
        self.assertEqual(api.calls_matching("POST", "/pulls"), [])

    # F2 ------------------------------------------------------------------

    def test_f2_non_finite_or_non_positive_polling_is_refused_before_any_call(self):
        for timeout, interval in [
            (float("inf"), 1.0), (float("nan"), 1.0), (0.0, 1.0), (-1.0, 1.0),
            (6.0, float("inf")), (6.0, float("nan")), (6.0, 0.0), (6.0, -1.0),
        ]:
            with self.subTest(timeout=timeout, interval=interval):
                api = FakeApi()
                with self.assertRaises(ValueError):
                    sc.StrictCanary(api, REPO, run_id="t", poll_timeout=timeout, poll_interval=interval)
                self.assertEqual(api.calls, [])

    def test_f2_cli_refuses_non_finite_polling_with_exit_2(self):
        import contextlib
        import os
        from unittest import mock

        # 127.0.0.1:9 refuses connections, so a probe that did start would end,
        # after its read retries, as GitHub unavailable (exit 3), never touch a
        # real API, and never hang.
        for args in (["--timeout", "inf"], ["--timeout", "nan"], ["--timeout", "0"],
                     ["--poll-interval", "nan"], ["--poll-interval", "-1"]):
            with self.subTest(args=args):
                err = io.StringIO()
                with mock.patch.dict(os.environ, {"GH_TOKEN": "dummy"}), \
                        contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                    code = sc.main(["--repo", REPO, "--api-root", "http://127.0.0.1:9", *args])
                self.assertEqual(code, 2)
                self.assertIn("finite", err.getvalue())

    def test_f2_the_last_sleep_is_capped_to_the_time_left(self):
        api = FakeApi(check_runs_lag={HEAD1: None})
        clock = SleepClock()
        canary = sc.StrictCanary(api, REPO, run_id="t", poll_timeout=2.5, poll_interval=1.0,
                                 sleep=clock.sleep, monotonic=clock.monotonic)
        code = canary.run()
        self.assertEqual(code, 1)
        self.assertEqual(clock.sleeps, [1.0, 1.0, 0.5])
        self.assertEqual(clock.t, 2.5)
        self.assertEqual(readback_gets(api, HEAD1), 4)

    # F3 ------------------------------------------------------------------

    def test_f3_branch_ref_that_shows_the_marker_late_is_waited_for(self):
        api = FakeApi(ref_lag=2)
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(wait_reads(api), 3)
        self.assertIn("marker-on-branch", " | ".join(canary.steps))

    def test_f3_branch_ref_that_404s_while_not_visible_is_waited_for(self):
        api = FakeApi(ref_lag=1, ref_lag_status=404)
        canary, code, _ = run_probe_clocked(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(wait_reads(api), 2)

    def test_f3_branch_ref_that_never_shows_the_marker_fails_before_any_pr(self):
        api = FakeApi(ref_lag=None)
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn("never pointed at the marker commit", canary.failure)
        self.assertEqual(clock.sleeps[:6], [1.0] * 6)
        self.assertEqual(api.calls_matching("GET", "/compare/"), [])
        self.assertEqual(api.calls_matching("POST", "/check-runs"), [])
        self.assertEqual(api.calls_matching("POST", "/pulls"), [])
        # The ref still reads at the base, not this run's marker: since the
        # review of b82dafe it is left in place and reported, not deleted.
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertTrue(canary.cleanup_failed)

    def test_f3_branch_ref_error_other_than_404_fails_at_once(self):
        api = FakeApi(ref_lag=None, ref_lag_status=422)
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 1)
        # 422, not a 5xx: a 5xx is retried (ReadRetry); any other non-200,
        # non-404 answer still fails at once, with no wait.
        self.assertTrue(canary.failure.startswith(
            "GET git/ref/heads/canary/strict-probe-test-run -> HTTP 422"), canary.failure)
        self.assertEqual(clock.sleeps, [], "no retry on a 422, and cleanup's read stops at once on it")
        self.assertEqual(api.calls_matching("GET", "/compare/"), [])

    def test_f3_compare_names_the_marker_commit_not_the_branch(self):
        api = FakeApi()
        run_probe_clocked(api)
        compares = api.calls_matching("GET", "/compare/")
        self.assertEqual([c[1] for c in compares], [f"/repos/{REPO}/compare/main...{HEAD1}"])

    def test_f3_malformed_listing_entries_do_not_raise(self):
        api = FakeApi(listing_junk=(None, "x", 3, ["y"]))
        canary, code, _ = run_probe_clocked(api)
        self.assertEqual(code, 0, canary.failure)

    def test_f3_malformed_entries_in_a_failed_positive_control_do_not_raise(self):
        api = FakeApi(listing_junk=(None, "x"), refreshed_state="blocked")
        canary, code, _ = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn("checks on head", canary.failure)

    def test_f3_non_list_check_runs_is_read_as_empty(self):
        class OddListing(FakeApi):
            def call(self, method, path, body=None):
                status, payload = super().call(method, path, body)
                if method == "GET" and path.split("?")[0].endswith(f"/commits/{HEAD1}/check-runs"):
                    return status, {"check_runs": 5}
                return status, payload

        api = OddListing()
        canary, code, _ = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn("after creating one", canary.failure)

    def test_f3_non_object_compare_body_fails_cleanly(self):
        class OddCompare(FakeApi):
            def call(self, method, path, body=None):
                status, payload = super().call(method, path, body)
                if method == "GET" and "/compare/" in path:
                    return 200, ["not", "an", "object"]
                return status, payload

        api = OddCompare()
        canary, code, _ = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn("not stale-with-a-commit", canary.failure)


class ReviewRound2(unittest.TestCase):
    """GPT review of #202 at 8b4b056: the new branch ref must be seen before the
    probe relies on it, and the read-back must find the probe's run past the
    first page of the listing."""

    # Since the round-6 review the marker commit is built before the ref and the
    # ref is created at it, so nothing writes on the branch after it is made;
    # what is left of this round is the wait for the new ref to be seen.

    def test_branch_not_yet_visible_after_its_create_is_waited_for(self):
        api = FakeApi(branch_lag=2)
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(wait_reads(api), 3)
        self.assertEqual(api.marker_puts, 0, "nothing is written on the branch")
        self.assertIn("marker-on-branch", " | ".join(canary.steps))

    def test_branch_never_visible_fails_before_any_pr(self):
        api = FakeApi(branch_lag=None)
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn("never pointed at the marker commit", canary.failure)
        self.assertEqual(clock.sleeps[:6], [1.0] * 6)
        self.assertEqual(api.calls_matching("POST", "/pulls"), [])
        # The ref was created but never seen at this run's head: cleanup cannot
        # verify it, so it is left in place and reported (round-7 policy).
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertTrue(canary.cleanup_failed)
        self.assertIn("cleanup unresolved", canary.failure)

    def test_branch_read_error_other_than_404_fails_at_once(self):
        class Broken(FakeApi):
            def call(self, method, path, body=None):
                if method == "GET" and "/git/ref/heads/" in path and self.ref_sha is not None:
                    self.calls.append((method, path, body))
                    return 422, {}
                return super().call(method, path, body)

        api = Broken()
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn("HTTP 422", canary.failure)
        self.assertEqual(clock.sleeps, [])
        self.assertEqual(api.calls_matching("POST", "/pulls"), [])

    def test_created_run_on_the_second_page_is_found(self):
        # 100 other green runs of the same name fill the first page of 100.
        api = FakeApi(listing_filler=100)
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertIn(f"check run {api.created_runs[0]['id']}", " | ".join(canary.steps))
        pages = [c[1] for c in api.calls_matching("GET", f"/commits/{HEAD1}/check-runs")]
        self.assertTrue(any("page=2" in path for path in pages), pages)
        self.assertEqual(clock.sleeps.count(1.0), 1, "found in the first poll; only _wait_state slept")

    def test_read_back_asks_for_the_check_by_name(self):
        api = FakeApi()
        run_probe_clocked(api)
        first = api.calls_matching("GET", f"/commits/{HEAD1}/check-runs")[0][1]
        self.assertIn(f"check_name={sc.CHECK_NAME}", first)
        self.assertIn("filter=all", first)
        self.assertIn("per_page=100", first)

    def test_paging_is_bounded_when_every_page_is_full(self):
        class Endless(FakeApi):
            def call(self, method, path, body=None):
                if method == "GET" and path.split("?")[0].endswith(f"/commits/{HEAD1}/check-runs"):
                    self.calls.append((method, path, body))
                    return 200, {"check_runs": [
                        {"id": 1, "name": sc.CHECK_NAME, "status": "completed",
                         "conclusion": "success", "head_sha": HEAD1}
                    ] * 100}
                return super().call(method, path, body)

        api = Endless()
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn("after creating one", canary.failure)
        gets = len(api.calls_matching("GET", f"/commits/{HEAD1}/check-runs"))
        # Six polls read every page; the seventh starts at the deadline, so it
        # reads the first page only (no page after the first past the deadline).
        self.assertEqual(gets, 6 * sc.CHECK_RUN_MAX_PAGES + 1)


class ReviewRound3(unittest.TestCase):
    """GPT review of #202 at 6382cce: the page scan must stop at the deadline.
    A page fetch takes time; once the budget is spent, no further page may be
    requested (each could take a full HTTP timeout)."""

    @staticmethod
    def clocked(seconds_per_page: float, **kwargs):
        clock = SleepClock()

        class Slow(FakeApi):
            def call(self, method, path, body=None):
                result = super().call(method, path, body)
                if method == "GET" and path.split("?")[0].endswith(f"/commits/{HEAD1}/check-runs"):
                    clock.t += seconds_per_page
                return result

        api = Slow(**kwargs)
        canary = sc.StrictCanary(api, REPO, run_id="t", poll_timeout=6.0, poll_interval=1.0,
                                 sleep=clock.sleep, monotonic=clock.monotonic)
        return api, canary, clock

    def pages(self, api):
        return [c[1] for c in api.calls_matching("GET", f"/commits/{HEAD1}/check-runs")]

    def test_no_page_is_fetched_once_the_deadline_has_passed(self):
        # Page one is full and takes 7 s of a 6 s budget; page two would hold
        # the probe's run, but asking for it would overrun the deadline.
        api, canary, clock = self.clocked(7.0, listing_filler=100)
        code = canary.run()
        self.assertEqual(code, 1)
        self.assertIn(f"no green {sc.CHECK_NAME} check run on {HEAD1[:7]} after creating one", canary.failure)
        pages = self.pages(api)
        self.assertEqual(len(pages), 1, pages)
        self.assertIn("page=1", pages[0])
        self.assertEqual(clock.sleeps, [], "the budget was spent by the fetch, so no sleep either")
        self.assertEqual(api.calls_matching("POST", "/pulls"), [])

    def test_the_scan_stops_mid_listing_at_the_deadline(self):
        # 3 s a page, 6 s budget, every page full: pages 1 and 2 fit (t=3, t=6),
        # and at t=6 the deadline has passed, so page 3 is never asked for.
        api, canary, clock = self.clocked(3.0, listing_filler=1000)
        code = canary.run()
        self.assertEqual(code, 1)
        pages = self.pages(api)
        self.assertEqual([("page=1" in pages[0]), ("page=2" in pages[1])], [True, True])
        self.assertEqual(len(pages), 2, pages)

    def test_paging_within_the_budget_still_finds_the_run(self):
        api, canary, clock = self.clocked(2.0, listing_filler=100)
        code = canary.run()
        self.assertEqual(code, 0, canary.failure)
        self.assertTrue(any("page=2" in path for path in self.pages(api)))

    def test_the_first_page_is_fetched_even_with_no_budget_left(self):
        # A scan always lists at least once; the deadline only stops the pages
        # after the first. The scan starts with the deadline already passed.
        for filler, found in ((0, True), (100, False)):
            with self.subTest(filler=filler):
                api, canary, clock = self.clocked(0.0, listing_filler=filler)
                api.created_runs.append({"id": 1001, "name": sc.CHECK_NAME, "head_sha": HEAD1,
                                         "status": "completed", "conclusion": "success"})
                clock.t = 10.0
                green = canary._find_created_run(HEAD1, 1001, deadline=5.0)
                self.assertEqual(bool(green), found)
                pages = self.pages(api)
                self.assertEqual(len(pages), 1, pages)
                self.assertIn("page=1", pages[0])


class GuardsPinned(unittest.TestCase):
    """Break test of #202 at 78886b4 (H7): with any one of these guards removed
    the suite stayed green. Each test here fails when its guard is removed."""

    @staticmethod
    def own_run_rewritten(field: str, value):
        """A FakeApi that lists the probe's own pre-merge run with one field changed."""

        class Rewritten(FakeApi):
            def call(self, method, path, body=None):
                status, payload = super().call(method, path, body)
                if method == "GET" and path.split("?")[0].endswith(f"/commits/{HEAD1}/check-runs"):
                    for run in payload["check_runs"]:
                        if isinstance(run, dict) and run.get("id") == 1001:
                            run[field] = value
                return status, payload

        return Rewritten()

    def test_own_id_listed_on_another_head_does_not_count(self):
        api = self.own_run_rewritten("head_sha", "9" * 40)
        canary, code, _ = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn("after creating one", canary.failure)
        self.assertEqual(api.calls_matching("POST", "/pulls"), [])

    def test_own_id_listed_under_another_name_does_not_count(self):
        api = self.own_run_rewritten("name", "some-other-check")
        canary, code, _ = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn("after creating one", canary.failure)
        self.assertEqual(api.calls_matching("POST", "/pulls"), [])

    def test_own_id_listed_as_not_completed_does_not_count(self):
        # conclusion "success" next to status "in_progress": only a completed run
        # is a reported check.
        api = self.own_run_rewritten("status", "in_progress")
        canary, code, _ = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn("after creating one", canary.failure)
        self.assertEqual(api.calls_matching("POST", "/pulls"), [])

    def test_bool_polling_arguments_are_refused(self):
        # bool is an int subclass: True would pass as a 1 s timeout.
        for timeout, interval in [(True, 1.0), (6.0, True), (False, 1.0)]:
            with self.subTest(timeout=timeout, interval=interval):
                self.assertIsNotNone(sc.polling_error(timeout, interval))
                with self.assertRaises(ValueError):
                    sc.StrictCanary(FakeApi(), REPO, run_id="t", poll_timeout=timeout, poll_interval=interval)

    def test_branch_seen_at_another_commit_is_not_taken_as_the_new_branch(self):
        # After the create the ref must be seen at the marker commit it was
        # created at; a ref at some other commit is not the branch this probe made.
        class Elsewhere(FakeApi):
            def call(self, method, path, body=None):
                status, payload = super().call(method, path, body)
                if method == "GET" and "/git/ref/heads/" in path and self.ref_sha is not None:
                    return 200, {"ref": "refs/heads/x", "object": {"sha": "9" * 40}}
                return status, payload

        api = Elsewhere()
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn("never pointed at the marker commit", canary.failure)
        self.assertEqual(clock.sleeps[:6], [1.0] * 6)
        self.assertEqual(api.calls_matching("POST", "/pulls"), [])
        # GPT review of b82dafe, F1: the ref read at another commit contradicts
        # this run's ownership, so cleanup must not delete it by name.
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertTrue(canary.cleanup_failed)
        self.assertIn("cleanup unresolved", canary.failure)
        self.assertIn("left in place", canary.failure)
        self.assertTrue(canary.failure.startswith("branch canary/strict-probe-test-run never pointed"))


class LostCreateResponse(unittest.TestCase):
    """GPT review of #202 at 9d877ee, F2: a create that succeeded but whose
    response was lost (a transport failure, or a 5xx after the fact) left the
    probe without the branch flag or the PR number, so cleanup could not remove
    them. Cleanup now looks them up: the branch by its exact ref, taken as this
    run's only at this run's marker commit (since b82dafe); the PR by head,
    closed only when its head, head commit, base and title are this run's. A
    create is never retried."""

    def test_branch_whose_create_response_was_lost_is_deleted(self):
        for mode in ("transport", 502):
            with self.subTest(mode=mode):
                api = FakeApi(lose_response={"refs": mode})
                canary, code = run_probe(api)
                self.assertEqual(code, 1)
                self.assertEqual(len(api.calls_matching("POST", "/git/refs")), 1, "never retried")
                self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1)
                self.assertIn("found after its create response was lost", " | ".join(canary.cleanup))

    def test_branch_that_was_never_created_is_not_deleted(self):
        api = FakeApi(lose_response={"refs": "before"})
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertIn("not found", " | ".join(canary.cleanup))
        self.assertFalse(canary.cleanup_failed)

    def test_ref_at_another_commit_is_not_taken_as_ours(self):
        api = FakeApi(lose_response={"refs": "transport"})
        api.ref_sha_override = "9" * 40
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertTrue(canary.cleanup_failed)
        self.assertIn("left in place", canary.failure)

    def test_pr_whose_create_response_was_lost_is_closed(self):
        for mode in ("transport", 502):
            with self.subTest(mode=mode):
                api = FakeApi(lose_response={"pulls": mode})
                canary, code = run_probe(api)
                self.assertEqual(code, 1)
                self.assertEqual(len(api.calls_matching("POST", "/pulls")), 1, "never retried")
                self.assertEqual(len(api.calls_matching("PATCH", "/pulls/99")), 1)
                self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1)
                lookup = [c[1] for c in api.calls_matching("GET", "/pulls?")]
                self.assertEqual(len(lookup), 2, "the reconcile, then the check before the delete")
                self.assertIn("head=o:canary/strict-probe-test-run", lookup[0])
                self.assertIn("found after its create response was lost", " | ".join(canary.cleanup))

    def test_pr_that_was_never_opened_is_not_closed(self):
        api = FakeApi(lose_response={"pulls": "before"})
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(api.calls_matching("PATCH", "/pulls/"), [])
        self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1)
        self.assertFalse(canary.cleanup_failed)

    def test_pr_with_another_title_is_not_taken_as_ours(self):
        api = FakeApi(lose_response={"pulls": "transport"})
        api.pr_title_override = "someone else's pull request"
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(api.calls_matching("PATCH", "/pulls/"), [])
        # A pull request this run cannot claim heads the branch: deleting the
        # branch would close it, so the branch stays (GPT review of b82dafe, F2).
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertEqual(api.closed_by_delete, [])
        self.assertTrue(canary.cleanup_failed)

    def test_pr_with_another_head_is_not_taken_as_ours(self):
        api = FakeApi(lose_response={"pulls": "transport"})
        api.pr_head_override = "someone-elses-branch"
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(api.calls_matching("PATCH", "/pulls/"), [])
        # A pull request this run cannot claim heads the branch: deleting the
        # branch would close it, so the branch stays (GPT review of b82dafe, F2).
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertEqual(api.closed_by_delete, [])
        self.assertTrue(canary.cleanup_failed)

    def test_a_definite_refusal_is_not_reconciled(self):
        # 422 is an answer, not a lost one: nothing was created by this request,
        # so cleanup looks nothing up and deletes nothing.
        api = FakeApi(create_ref_status=422)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        post = next(i for i, c in enumerate(api.calls) if c[0] == "POST" and c[1].endswith("/git/refs"))
        self.assertEqual([c for c in api.calls[post + 1:] if "/git/ref/heads/" in c[1] and c[0] == "GET"], [],
                         "no read after the create: only the pre-check read the name")
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])


class RunAttemptInBranchName(unittest.TestCase):
    """Owner decision on break-test H6 (2026-12-08): a re-run attempt of the same
    workflow run gets its own throwaway branch,
    canary/strict-probe-<GITHUB_RUN_ID>-<GITHUB_RUN_ATTEMPT>, so a branch an
    earlier attempt left behind cannot make the next attempt fail with 422."""

    @staticmethod
    def env(run_id=None, attempt=None):
        import os
        from unittest import mock

        values = {k: v for k, v in (("GITHUB_RUN_ID", run_id), ("GITHUB_RUN_ATTEMPT", attempt)) if v is not None}
        patcher = mock.patch.dict(os.environ, values)
        patcher.start()
        for key, value in (("GITHUB_RUN_ID", run_id), ("GITHUB_RUN_ATTEMPT", attempt)):
            if value is None:
                os.environ.pop(key, None)
        return patcher

    def canary_in(self, api=None, **env):
        patcher = self.env(**env)
        self.addCleanup(patcher.stop)
        return sc.StrictCanary(api or FakeApi(), REPO, poll_timeout=6.0, poll_interval=1.0,
                               sleep=lambda _s: None, monotonic=Clock())

    def test_two_attempts_of_one_run_get_distinct_branches(self):
        first = self.canary_in(run_id="123", attempt="1").branch
        second = self.canary_in(run_id="123", attempt="2").branch
        self.assertNotEqual(first, second)
        self.assertEqual(second, "canary/strict-probe-123-2")

    def test_a_branch_left_by_attempt_one_does_not_fail_attempt_two(self):
        leftover = self.canary_in(run_id="123", attempt="1").branch
        api = FakeApi(existing_refs=(f"refs/heads/{leftover}",))
        canary = self.canary_in(api, run_id="123", attempt="2")
        code = canary.run()
        self.assertEqual(code, 0, canary.failure)
        created = [c[2]["ref"] for c in api.calls_matching("POST", "/git/refs")]
        self.assertEqual(created, ["refs/heads/canary/strict-probe-123-2"])
        deleted = [c[1] for c in api.calls_matching("DELETE", "/git/refs/heads/")]
        self.assertEqual(deleted, [f"/repos/{REPO}/git/refs/heads/canary/strict-probe-123-2"])
        opened = api.calls_matching("POST", "/pulls")[0][2]
        self.assertEqual(opened["head"], "canary/strict-probe-123-2")

    def test_lost_create_reconcile_uses_the_attempt_branch(self):
        api = FakeApi(lose_response={"refs": "transport", "pulls": "transport"})
        canary = self.canary_in(api, run_id="123", attempt="2")
        canary.run()
        reads = [c[1] for c in api.calls_matching("GET", "/git/ref/heads/")]
        self.assertTrue(reads and all(r.endswith("/canary/strict-probe-123-2") for r in reads), reads)
        self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/canary/strict-probe-123-2")), 1)

    def test_lost_pr_reconcile_looks_up_the_attempt_branch(self):
        api = FakeApi(lose_response={"pulls": "transport"})
        canary = self.canary_in(api, run_id="123", attempt="2")
        canary.run()
        lookup = [c[1] for c in api.calls_matching("GET", "/pulls?")]
        self.assertEqual(len(lookup), 2, "the reconcile, then the check before the delete")
        self.assertIn("head=o:canary/strict-probe-123-2&", lookup[0])
        self.assertEqual(len(api.calls_matching("PATCH", "/pulls/99")), 1)

    def test_a_run_id_without_an_attempt_is_attempt_one(self):
        # A local run that sets only GITHUB_RUN_ID (Actions always sets both).
        self.assertEqual(self.canary_in(run_id="123").branch, "canary/strict-probe-123-1")
        self.assertEqual(self.canary_in(run_id="123", attempt="").branch, "canary/strict-probe-123-1")

    def test_invalid_run_id_or_attempt_is_refused_before_any_call(self):
        for run_id, attempt in [("abc", "1"), ("0", "1"), ("-5", "1"), ("1.5", "1"), ("１２", "1"),
                                ("123", "0"), ("123", "x"), ("123", "-2"), ("123", " 2")]:
            with self.subTest(run_id=run_id, attempt=attempt):
                api = FakeApi()
                with self.assertRaises(ValueError):
                    self.canary_in(api, run_id=run_id, attempt=attempt)
                self.assertEqual(api.calls, [])

    def test_cli_refuses_an_invalid_attempt_with_exit_2(self):
        import contextlib
        import os
        from unittest import mock

        err = io.StringIO()
        with mock.patch.dict(os.environ, {"GH_TOKEN": "dummy", "GITHUB_RUN_ID": "123",
                                          "GITHUB_RUN_ATTEMPT": "zero"}), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = sc.main(["--repo", REPO, "--api-root", "http://127.0.0.1:9"])
        self.assertEqual(code, 2)
        self.assertIn("GITHUB_RUN_ATTEMPT", err.getvalue())

    def test_an_explicit_run_id_is_used_as_given(self):
        patcher = self.env(run_id="123", attempt="2")
        self.addCleanup(patcher.stop)
        self.assertEqual(sc.StrictCanary(FakeApi(), REPO, run_id="manual").branch, "canary/strict-probe-manual")

    def test_without_a_run_id_the_attempt_is_not_used(self):
        branch = self.canary_in(attempt="2").branch
        self.assertRegex(branch, r"^canary/strict-probe-\d{8}T\d{6}Z-[0-9a-f]{8}$")


class OwnershipEvidence(unittest.TestCase):
    """GPT review of #202 at 9cbfa8c, F1: a lost create followed by a matching
    lookup is not proof that this invocation made the branch. Now the branch
    name is checked to be free before anything is written (exit 3 if it is
    taken, left untouched); the marker commit is built first, with a nonce only
    this invocation knows, and the ref is created at it; after a lost create the
    ref is this run's only if it points at that exact commit. A label from the
    clock carries a random suffix, so it never repeats."""

    def test_a_branch_that_already_exists_is_refused_before_any_write(self):
        api = FakeApi(existing_refs=("refs/heads/canary/strict-probe-test-run",))
        canary, code = run_probe(api)
        self.assertEqual(code, 3, canary.failure)
        self.assertTrue(canary.blocked)
        self.assertIn("already exists", canary.failure)
        self.assertEqual(api.calls_matching("POST", "/git/refs"), [])
        self.assertEqual(api.calls_matching("POST", "/git/commits"), [])
        self.assertEqual(api.calls_matching("PUT", "/contents/"), [])
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])

    def test_lost_create_with_the_ref_at_the_base_is_not_taken_as_ours(self):
        # GPT's repro: the create's outcome is unknown and the name resolves to a
        # ref this run cannot show it made (here, at the base). Untouched, reported.
        api = FakeApi(lose_response={"refs": "transport"})
        api.ref_sha_override = BASE
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertNotIn("found after its create response was lost", " | ".join(canary.cleanup),
                         "the reconcile itself does not claim a ref at the base")
        self.assertTrue(canary.cleanup_failed)
        self.assertIn("left in place", canary.failure)
        self.assertTrue(canary.failure.startswith("POST git/refs: TimeoutError"), canary.failure)

    def test_the_marker_commit_exists_before_the_ref_is_created_at_it(self):
        api = FakeApi()
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        order = [(c[0], c[1].split("/repos/o/r")[1].split("?")[0]) for c in api.calls]
        self.assertLess(order.index(("POST", "/git/commits")), order.index(("POST", "/git/refs")))
        created = api.calls_matching("POST", "/git/refs")[0][2]
        self.assertEqual(created["sha"], HEAD1, "the ref is created at the marker commit")
        self.assertEqual(api.marker_commits[0]["parents"], [BASE])
        self.assertEqual(api.calls_matching("PUT", "/contents/"), [])

    def test_two_invocations_with_one_label_make_different_marker_commits(self):
        messages = []
        for _ in range(2):
            api = FakeApi()
            run_probe(api)
            messages.append(api.marker_commits[0]["message"])
        self.assertNotEqual(messages[0], messages[1])

    def test_a_clock_label_does_not_repeat(self):
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GITHUB_RUN_ID", None)
            labels = {sc.default_run_id() for _ in range(20)}
        self.assertEqual(len(labels), 20)
        for label in labels:
            self.assertRegex(label, r"^\d{8}T\d{6}Z-[0-9a-f]{8}$")


class ReconcileUncertainty(unittest.TestCase):
    """GPT review of #202 at 9cbfa8c, F2: a single not-found or empty answer is
    not proof of absence. After a lost create, absence counts only after
    bounded read-only re-reads; a malformed listing, more than one match, or a
    create answer without a usable number leaves cleanup unresolved and says
    so. The original failure is always kept first, and nothing is created
    again."""

    def test_a_branch_that_shows_late_is_still_found_and_deleted(self):
        api = FakeApi(lose_response={"refs": "transport"}, branch_lag=2)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1)
        self.assertIn("found after its create response was lost", " | ".join(canary.cleanup))

    def test_absence_of_the_branch_is_read_more_than_once(self):
        api = FakeApi(lose_response={"refs": "before"})
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 1)
        reads_after_create = len(api.calls_matching("GET", "/git/ref/heads/")) - 1  # minus the pre-check
        self.assertGreater(reads_after_create, 1)
        self.assertEqual(clock.sleeps, [1.0] * 6, "re-read until the timeout")
        self.assertIn("not found", " | ".join(canary.cleanup))
        self.assertEqual(len(api.calls_matching("POST", "/git/refs")), 1, "never retried")

    def test_a_pr_listed_late_is_still_found_and_closed(self):
        api = FakeApi(lose_response={"pulls": "transport"})
        api.pulls_lag = 2
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(len(api.calls_matching("PATCH", "/pulls/99")), 1)
        self.assertEqual(len(api.calls_matching("POST", "/pulls")), 1, "never retried")

    def test_a_malformed_pr_listing_is_unresolved(self):
        api = FakeApi(lose_response={"pulls": "transport"})
        api.pulls_listing_override = {"message": "not a list"}
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertTrue(canary.cleanup_failed)
        self.assertIn("unresolved", canary.failure)
        self.assertIn("malformed", canary.failure)
        self.assertTrue(canary.failure.startswith("POST pulls: TimeoutError"), canary.failure)
        self.assertEqual(api.calls_matching("PATCH", "/pulls/"), [])
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [], "unresolved: the branch stays")

    def test_more_than_one_matching_pr_is_unresolved(self):
        api = FakeApi(lose_response={"pulls": "transport"})
        api.pr_duplicates = 1
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertTrue(canary.cleanup_failed)
        self.assertIn("unresolved", canary.failure)
        self.assertIn("2 open pull requests match this run's head", canary.failure)
        self.assertTrue(canary.failure.startswith("POST pulls: TimeoutError"), canary.failure)
        self.assertEqual(api.calls_matching("PATCH", "/pulls/"), [])
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [], "unresolved: the branch stays")

    def test_a_pr_at_another_head_commit_is_not_taken_as_ours(self):
        api = FakeApi(lose_response={"pulls": "transport"})
        api.pr_head_sha_override = "9" * 40
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(api.calls_matching("PATCH", "/pulls/"), [])
        self.assertTrue(canary.cleanup_failed)
        self.assertIn("none is this run's", canary.failure)
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [], "unresolved: the branch stays")

    def test_a_pr_create_answer_without_a_number_is_reconciled(self):
        api = FakeApi()
        api.pr_post_body = {"html_url": "https://example.invalid/pull/99"}
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertIn("carried no number", canary.failure)
        self.assertEqual(len(api.calls_matching("GET", "/pulls?")), 2, "the reconcile, then the check before the delete")
        self.assertEqual(len(api.calls_matching("PATCH", "/pulls/99")), 1)
        self.assertEqual(len(api.calls_matching("POST", "/pulls")), 1, "never retried")


class CleanupOwnership(unittest.TestCase):
    """GPT review of #202 at b82dafe, F1-F3: every destructive cleanup step
    goes through one ownership rule. The branch is deleted only when a fresh
    read shows it at the head this run expects to own (the marker commit, then
    the head update-branch was seen to move it to) and no open pull request
    other than this run's own heads it (deleting a branch closes the pull
    requests it heads). Anything else is left in place and reported as
    unresolved; the original failure stays first and nothing is re-created."""

    def test_someone_elses_pr_heading_the_branch_keeps_the_branch(self):
        api = FakeApi()
        api.foreign_prs = [{"number": 7, "state": "open", "title": "not the canary's",
                            "head": {"ref": "canary/strict-probe-test-run", "sha": "9" * 40},
                            "base": {"ref": "main"}}]
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(len(api.calls_matching("PATCH", "/pulls/99")), 1, "this run's own PR is closed")
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertEqual(api.foreign_prs[0]["state"], "open")
        self.assertEqual(api.closed_by_delete, [])
        self.assertTrue(canary.cleanup_failed)
        self.assertIn("#7", canary.failure)
        self.assertIn("left in place", canary.failure)

    def test_after_update_branch_the_branch_is_deleted_at_the_refreshed_head(self):
        api = FakeApi()
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        delete = next(i for i, c in enumerate(api.calls) if c[0] == "DELETE")
        reads = [i for i, c in enumerate(api.calls[:delete]) if c[0] == "GET" and "/git/ref/heads/" in c[1]]
        self.assertTrue(reads and reads[-1] > next(i for i, c in enumerate(api.calls) if c[0] == "PATCH"),
                        "the ref is read again after the PR is closed, before the delete")
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/canary/strict-probe-test-run")[0][1],
                         f"/repos/{REPO}/git/refs/heads/canary/strict-probe-test-run")

    def test_a_branch_not_at_the_refreshed_head_is_not_deleted(self):
        class Unmoved(FakeApi):
            def call(self, method, path, body=None):
                status, payload = super().call(method, path, body)
                if method == "GET" and "/git/ref/heads/" in path and self.pr_closed:
                    return 200, {"ref": "refs/heads/x", "object": {"sha": HEAD1}}
                return status, payload

        api = Unmoved()
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertTrue(canary.cleanup_failed)
        self.assertIn(HEAD2[:7], canary.failure)

    def test_a_branch_that_cannot_be_read_is_not_deleted(self):
        class Unreadable(FakeApi):
            def call(self, method, path, body=None):
                if method == "GET" and "/git/ref/heads/" in path and self.pr_closed:
                    self.calls.append((method, path, body))
                    return 502, {}
                return super().call(method, path, body)

        api = Unreadable()
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertTrue(canary.cleanup_failed)
        self.assertIn("HTTP 502", canary.failure)

    def test_a_listing_that_still_shows_this_runs_closed_pr_does_not_block_the_delete(self):
        api = FakeApi()
        api.stale_after_close = True
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1)

    def test_a_listing_that_cannot_be_read_before_the_delete_keeps_the_branch(self):
        class ListingDown(FakeApi):
            def call(self, method, path, body=None):
                if method == "GET" and "/pulls?" in path:
                    self.calls.append((method, path, body))
                    return 502, {}
                return super().call(method, path, body)

        for api in (ListingDown(), FakeApi()):
            if not isinstance(api, ListingDown):
                api.pulls_listing_override = {"message": "not a list"}
            with self.subTest(api=type(api).__name__):
                canary, code = run_probe(api)
                self.assertEqual(code, 1)
                self.assertEqual(len(api.calls_matching("PATCH", "/pulls/99")), 1)
                self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
                self.assertTrue(canary.cleanup_failed)
                self.assertIn("could not be listed", canary.failure)

    def test_a_lost_pr_listed_with_a_zero_or_negative_number_is_unresolved(self):
        for number in (0, -5):
            with self.subTest(number=number):
                api = FakeApi(lose_response={"pulls": "transport"})
                api.pr_number_override = number
                canary, code = run_probe(api)
                self.assertEqual(code, 1)
                self.assertEqual(api.calls_matching("PATCH", "/pulls/"), [])
                self.assertTrue(canary.cleanup_failed)
                self.assertIn("unresolved", canary.failure)
                self.assertTrue(canary.failure.startswith("POST pulls: TimeoutError"), canary.failure)


class OwnershipIsSticky(unittest.TestCase):
    """GPT review of #202 at d742483. F1: once ownership is unresolved it stays
    unresolved; a later listing that looks clean cannot authorise a delete. A
    failed close of this run's own, identified PR is a cleanup failure, not an
    ownership doubt. F2: after update-branch the new head becomes the owned head
    only when it is shown to be that update: a merge whose first parent is the
    previous owned head and whose second is main's tip (or an ancestor of it).
    F3: the own-PR exception needs a positive integer number."""

    def test_an_unresolved_listing_then_an_empty_one_does_not_delete(self):
        api = FakeApi(lose_response={"pulls": "transport"})
        api.pulls_listing_sequence = [{"message": "not a list"}, []]
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertTrue(canary.failure.startswith("POST pulls: TimeoutError"), canary.failure)
        self.assertIn("manual cleanup", canary.failure)
        self.assertTrue(canary.ownership_unresolved)

    def test_a_failed_close_of_this_runs_pr_is_not_an_ownership_doubt(self):
        api = FakeApi(close_status=500)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertTrue(canary.cleanup_failed)
        self.assertFalse(canary.ownership_unresolved)
        self.assertIn("closing PR #99", canary.failure)
        self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1)

    def test_a_refreshed_head_with_another_first_parent_is_not_owned(self):
        api = FakeApi()
        api.refresh_parents = ["9" * 40, TIP]
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertTrue(canary.ownership_unresolved)
        self.assertIn("update-branch", canary.failure)
        self.assertIn("manual cleanup", canary.failure)

    def test_a_refreshed_head_that_is_not_a_merge_is_not_owned(self):
        api = FakeApi()
        api.refresh_parents = [HEAD1]
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertTrue(canary.ownership_unresolved)

    def test_the_genuine_update_branch_merge_is_owned(self):
        api = FakeApi()
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(len(api.calls_matching("GET", f"/git/commits/{HEAD2}")), 1)
        self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1)
        self.assertFalse(canary.ownership_unresolved)

    def test_a_merge_of_an_older_main_tip_is_owned_when_it_is_an_ancestor(self):
        # main moved on between the probe's read and the merge (update-branch
        # merged c...), and again before the check (tip e...): c is not the tip
        # read before, but main still contains it.
        api = FakeApi()
        api.refresh_parents = [HEAD1, "c" * 40]
        api.main_tip_after_refresh = "e" * 40
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1)
        self.assertEqual(len(api.calls_matching("GET", f"/compare/{'c' * 40}...{'e' * 40}")), 1)

    def test_a_second_parent_that_is_not_in_main_is_not_owned(self):
        api = FakeApi()
        api.refresh_parents = [HEAD1, "d" * 40]
        api.ancestor_status = "diverged"
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertTrue(canary.ownership_unresolved)

    def test_a_listed_number_equal_but_not_an_int_is_not_this_runs_pr(self):
        api = FakeApi()
        api.stale_after_close = True
        api.pr_number_override = 99.0
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertTrue(canary.ownership_unresolved)


class ProvenanceKeepsTheVerdict(unittest.TestCase):
    """GPT review of #202 at 88fc798. F1 (blocking): a malformed parents value
    raised TypeError past run(), so no verdict was rendered; a transport failure
    on a provenance-only read aborted the probe. Both are now unavailable
    provenance: ownership is unresolved (sticky, no branch delete) and the
    positive control goes on to a rendered verdict. F2: parents must be a list
    of exactly two objects with usable shas, checked on the raw array. F3: the
    marker and the pull request body promise deletion only while ownership
    holds."""

    def assert_rendered_unowned(self, api, canary, code):
        self.assertEqual(code, 1, canary.failure)
        self.assertTrue(canary.ownership_unresolved)
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertIn("refreshed-state", " | ".join(canary.steps), "the positive control went on")
        self.assertIn("\nstrict-canary: FAIL", sc.render(canary))
        self.assertIn("manual cleanup", canary.failure)

    def test_a_malformed_parents_value_is_unavailable_provenance(self):
        for raw in (7, 3.5, True, "abc", {"sha": HEAD1}):
            with self.subTest(parents=raw):
                api = FakeApi()
                api.refresh_parents_raw = raw
                canary, code = run_probe(api)
                self.assert_rendered_unowned(api, canary, code)

    def test_a_transport_failure_on_each_provenance_read_is_unavailable_provenance(self):
        def failing(match):
            class Failing(FakeApi):
                def call(self, method, path, body=None):
                    if match(self, method, path):
                        self.calls.append((method, path, body))
                        raise sc.TransportError(f"{method} {path}: TimeoutError: timed out")
                    return super().call(method, path, body)
            return Failing()

        cases = {
            # main's tip read just before update-branch (the second read of it)
            "tip before update-branch": lambda api, m, p: (
                m == "GET" and p.endswith("/commits/main")
                and len(api.calls_matching("GET", "/commits/main")) >= 1
                and not api.calls_matching("PUT", "/update-branch")),
            "the refreshed commit": lambda api, m, p: m == "GET" and p.endswith(f"/git/commits/{HEAD2}"),
            "tip after the refresh": lambda api, m, p: (
                m == "GET" and p.endswith("/commits/main") and api.refreshed),
            "the ancestor compare": lambda api, m, p: (
                m == "GET" and "/compare/" in p and "/compare/main..." not in p),
        }
        for name, match in cases.items():
            with self.subTest(read=name):
                api = failing(match)
                api.refresh_parents = [HEAD1, "c" * 40]  # main moved: every provenance read is used
                api.main_tip_after_refresh = "e" * 40
                canary, code = run_probe(api)
                self.assert_rendered_unowned(api, canary, code)

    def test_parents_with_a_non_object_entry_are_not_owned(self):
        api = FakeApi()
        api.refresh_parents_raw = [{"sha": HEAD1}, {"sha": TIP}, "junk"]
        canary, code = run_probe(api)
        self.assert_rendered_unowned(api, canary, code)

    def test_a_parent_without_a_usable_sha_is_not_owned(self):
        api = FakeApi()
        api.refresh_parents_raw = [{"sha": HEAD1}, {"sha": 5}]
        canary, code = run_probe(api)
        self.assert_rendered_unowned(api, canary, code)

    def test_marker_and_pr_body_promise_deletion_only_while_owned(self):
        for text in (sc.marker_text("run-1", "n"), sc.pr_body("run-1", "canary/strict-probe-run-1", HEAD1, BASE)):
            self.assertIn("still its own", text)
            self.assertIn("manual cleanup", text)


class LocalGitHub:
    """A real HTTP endpoint on loopback that serves a FakeApi, so the probe runs
    through the real GitHub client and urllib (request construction, URL
    encoding, the socket). The FakeApi alone accepts any path string, which
    hides failures that only happen when a request is built."""

    def __init__(self, api: FakeApi, rewrite=None):
        import http.server
        import json
        import threading

        fake = api
        # rewrite(method, path, raw) -> raw: edits a response's bytes after encoding,
        # to serve bodies the FakeApi's JSON cannot express.
        rewrite_body = rewrite or (lambda _method, _path, raw: raw)

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _serve(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                try:
                    status, payload = fake.call(self.command, self.path, body)
                except sc.TransportError:
                    self.close_connection = True
                    self.connection.close()
                    return
                raw = rewrite_body(self.command, self.path, json.dumps(payload).encode())
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _serve

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
        self.client = sc.GitHub("tok", api_root=f"http://127.0.0.1:{self.server.server_address[1]}",
                                timeout=5.0, opener=opener)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


class CommitIdsAreValidated(unittest.TestCase):
    """GPT review of #202 at efc916c, F1: a provenance answer could carry a
    non-hex, non-ASCII commit id; built into the next request's URL it raised
    UnicodeError in http.client, past run(), and the verdict was lost. Every
    provenance commit id is now checked against the full hex commit-id format
    first; an invalid one is unavailable evidence. Run through the real client
    on a loopback endpoint."""

    def run_real(self, api, rewrite=None):
        import urllib.request  # noqa: F401  (used by LocalGitHub)

        endpoint = LocalGitHub(api, rewrite)
        self.addCleanup(endpoint.close)
        canary = sc.StrictCanary(endpoint.client, REPO, run_id="test-run", poll_timeout=6.0,
                                 poll_interval=1.0, sleep=lambda _s: None, monotonic=Clock())
        return canary, canary.run()

    def test_the_real_client_runs_a_clean_probe(self):
        canary, code = self.run_real(FakeApi())
        self.assertEqual(code, 0, canary.failure)

    def test_a_non_ascii_parent_id_is_unavailable_provenance(self):
        api = FakeApi()
        api.refresh_parents = [HEAD1, "\u00e9" * 40]
        canary, code = self.run_real(api)
        self.assertEqual(code, 1, canary.failure)
        self.assertTrue(canary.ownership_unresolved)
        self.assertIn("refreshed-state", " | ".join(canary.steps), "the positive control went on")
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertIn("\nstrict-canary: FAIL", sc.render(canary))

    def test_a_non_ascii_main_tip_is_unavailable_provenance(self):
        api = FakeApi()
        api.refresh_parents = [HEAD1, "c" * 40]
        api.main_tip_after_refresh = "\u00e9" * 40
        canary, code = self.run_real(api)
        self.assertEqual(code, 1, canary.failure)
        self.assertTrue(canary.ownership_unresolved)
        self.assertIn("refreshed-state", " | ".join(canary.steps))
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertIn("\nstrict-canary: FAIL", sc.render(canary))

    def test_a_non_hex_refreshed_head_fails_the_probe_with_a_rendered_verdict(self):
        # The refreshed head feeds the probe's own later requests, not only the
        # provenance reads, so an invalid one fails the probe: rendered, no crash.
        class OddHead(FakeApi):
            def call(self, method, path, body=None):
                status, payload = super().call(method, path, body)
                if method == "GET" and path.endswith("/pulls/99") and self.refreshed:
                    payload = dict(payload, head={"sha": "\u00e9" * 40})
                return status, payload

        api = OddHead()
        canary, code = self.run_real(api)
        self.assertEqual(code, 1)
        self.assertIn("not a commit id", canary.failure)
        self.assertIn("\nstrict-canary: FAIL", sc.render(canary))
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])

    def test_a_deeply_nested_body_is_unavailable_provenance(self):
        # GPT's repro (review of ad8e97d): valid JSON nested past Python's
        # recursion limit in a provenance answer raised RecursionError in
        # _decode, past run(), so the verdict was lost.
        api = FakeApi()
        api.refresh_parents = [HEAD1, "DEEP"]
        deep = b"[" * 11000 + b"0" + b"]" * 11000

        def rewrite(method, path, raw):
            if method == "GET" and path.endswith(f"/git/commits/{HEAD2}"):
                return raw.replace(b'"DEEP"', deep)
            return raw

        canary, code = self.run_real(api, rewrite)
        self.assertEqual(code, 1, canary.failure)
        self.assertTrue(canary.ownership_unresolved)
        self.assertIn("refreshed-state", " | ".join(canary.steps), "the positive control went on")
        self.assertIn("\nstrict-canary: FAIL", sc.render(canary))
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])

    def test_commit_id_format(self):
        for good in ("a" * 40, "0123456789abcdef" * 4, "f" * 64):
            self.assertTrue(sc.is_commit_id(good), good)
        for bad in ("", "a" * 39, "a" * 41, "A" * 40, "g" * 40, "\u00e9" * 40, 40, None, "a" * 63):
            self.assertFalse(sc.is_commit_id(bad), bad)


class DisposableArtifacts(unittest.TestCase):
    def test_marker_lives_under_a_canary_owned_path(self):
        self.assertTrue(sc.MARKER_PATH.startswith("canary/"), sc.MARKER_PATH)

    def test_marker_says_what_its_presence_on_main_would_mean(self):
        text = sc.marker_text("run-1")
        self.assertIn("run-1", text)
        self.assertIn("Disposable", text)
        self.assertIn("regressed", text)

    def test_pr_title_and_body_say_throwaway_and_auto_closed(self):
        title = sc.pr_title("run-1")
        body = sc.pr_body("run-1", "canary/strict-probe-run-1", HEAD1, BASE)
        self.assertIn("canary", title)
        self.assertIn("throwaway", title)
        self.assertIn("auto-closed", title)
        self.assertIn("Throwaway", body)
        self.assertIn("closes this pull request", body)
        self.assertIn("synthetic", body)

    def test_synthetic_check_discloses_it_is_not_gate_evidence(self):
        api = FakeApi()
        run_probe(api)
        payloads = [
            body
            for method, path, body in api.calls
            if method == "POST" and path.endswith("/check-runs")
        ]
        self.assertEqual(len(payloads), 2)
        for payload in payloads:
            self.assertEqual(payload["name"], sc.CHECK_NAME)
            self.assertIn("NOT gate evidence", payload["output"]["summary"])

    def test_branch_name_carries_the_run_id(self):
        canary = sc.StrictCanary(FakeApi(), REPO, run_id="abc123")
        self.assertIn("abc123", canary.branch)


class CannotProbeIsItsOwnVerdict(unittest.TestCase):
    """Configuration refusals exit 3 and never read as PASS or as a regression."""

    def test_blocked_pr_creation_names_the_repository_policy(self):
        api = FakeApi(pulls_status=403)
        canary, code = run_probe(api)
        self.assertEqual(code, 3)
        self.assertTrue(canary.blocked)
        self.assertIn("can_approve_pull_request_reviews", canary.failure)
        self.assertIn("CANARY_TOKEN", canary.failure)
        self.assertEqual(api.calls_matching("PUT", "/merge"), [],
                         "nothing may be merged when the PR could not even be opened")

    def test_blocked_check_placement_exits_three(self):
        api = FakeApi(check_runs_status=403)
        canary, code = run_probe(api)
        self.assertEqual(code, 3)
        self.assertIn("checks: write", canary.failure)

    def test_blocked_run_is_not_rendered_as_pass_or_fail(self):
        canary, _ = run_probe(FakeApi(pulls_status=403))
        report = sc.render(canary)
        self.assertIn("CANNOT PROBE", report)
        self.assertIn("unproven", report)
        self.assertNotIn("strict-canary: FAIL", report)
        self.assertNotIn("strict-canary: PASS", report)

    def test_cleanup_still_runs_when_blocked(self):
        api = FakeApi(pulls_status=403)
        run_probe(api)
        self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1,
                         "a blocked probe must not leave its throwaway branch behind")


class FlakyReads(FakeApi):
    """FakeApi whose GETs matching `needle` fail `failures` times first: with a
    5xx status, or with TransportError when `failure` is "transport". None
    means they never stop failing. With after_create, GETs before the branch
    create (POST git/refs) pass untouched and are not counted: since #202 the
    probe reads the branch ref once before writing anything (the name must be
    free), and a test of the reads after the create must not hit that one."""

    def __init__(self, needle: str, failures: int | None, failure="transport", *,
                 after_create: bool = False, skip: int = 0, **kwargs):
        super().__init__(**kwargs)
        self.needle = needle
        self.failures = failures
        self.failure = failure
        self.after_create = after_create
        # The first `skip` matching GETs pass untouched and are not counted: the base commit is read once by the
        # first-parent walk and once more before the marker tree, and a test of the second must not hit the first.
        self.skip = skip
        self.skipped = 0
        self.flaky_gets = 0

    def call(self, method, path, body=None):
        created = any(c[0] == "POST" and c[1].endswith("/git/refs") for c in self.calls)
        if method == "GET" and self.needle in path and (created or not self.after_create):
            if self.skipped < self.skip:
                self.skipped += 1
                return super().call(method, path, body)
            self.flaky_gets += 1
            if self.failures is None or self.flaky_gets <= self.failures:
                self.calls.append((method, path, body))
                if self.failure == "transport":
                    raise sc.TransportError(f"GET {path}: RemoteDisconnected: closed")
                return self.failure, {"message": "Server Error"}
        return super().call(method, path, body)


class ReadRetry(unittest.TestCase):
    """Run 48322412573 (2026-12-09, attempt 1) ended with exit 1 on one
    `GET commits/<sha>/check-runs -> HTTP 500`: a GitHub blip read as a
    protection failure. Every read is now retried on a 5xx or a transport
    failure, READ_ATTEMPTS tries in all with READ_RETRY_DELAYS between them,
    and a read that never succeeds exits 3 (cannot probe). Writes, and the
    merge attempt above all, are never retried."""

    # (label, needle, matching reads to let through first). Break test of 9dbd557, F2: with the walk in front of
    # it, "/git/commits/" had come to match the walk's read of the tip, so the base commit's own read went untested.
    READS = (
        ("commits/main", "/commits/main", 0),
        ("first-parent walk", f"/git/commits/{TIP}", 0),  # main's first-parent line, read for the stale base
        ("first-parent walk past the tip", f"/git/commits/{'f' * 40}", 0),
        ("workflow files", "/contents/.github/workflows?ref=", 0),  # the tip's: the first listing read
        # Break test of 9dde98c, F1: the needle above is used up by the tip's listing, so a candidate's own listing
        # read (in the walk's loop) was never failed.
        ("workflow files past the tip", f"/contents/.github/workflows?ref={'f' * 40}", 0),
        ("tree listing", "/git/trees/", 0),  # break test of 7f2bcd2: a read without the retry passed every test
        ("branch ref", "/git/ref/heads/", 0),
        ("base commit", f"/git/commits/{BASE}", 1),  # since #202: read before the marker tree, after the walk's
        ("compare", "/compare/", 0),
        ("check-runs read-back", f"/commits/{HEAD1}/check-runs", 0),
        ("pull request state", "/pulls/99", 0),
    )

    def test_each_read_survives_transient_failures(self):
        for label, needle, skip in self.READS:
            for failure in ("transport", 500, 502, 503):
                with self.subTest(read=label, failure=failure):
                    api = FlakyReads(needle, sc.READ_ATTEMPTS - 1, failure, skip=skip)
                    # Retry delays are time spent waiting: a timeout above their
                    # sum leaves the poll room to go on after the read succeeds.
                    canary, code, clock = run_probe_clocked(
                        api, poll_timeout=sum(sc.READ_RETRY_DELAYS) + 6.0)
                    self.assertEqual(code, 0, canary.failure)
                    self.assertGreaterEqual(api.flaky_gets, sc.READ_ATTEMPTS)
                    self.assertEqual(
                        [s for s in clock.sleeps if s in sc.READ_RETRY_DELAYS][:sc.READ_ATTEMPTS - 1],
                        list(sc.READ_RETRY_DELAYS),
                    )

    def test_each_read_that_never_succeeds_exits_three(self):
        for label, needle, skip in self.READS:
            for failure in ("transport", 500):
                with self.subTest(read=label, failure=failure):
                    api = FlakyReads(needle, None, failure, skip=skip)
                    canary, code = run_probe(api)
                    self.assertEqual(code, 3, canary.failure)
                    self.assertTrue(canary.blocked)
                    self.assertTrue(canary.unavailable)
                    self.assertIn("GitHub unavailable", canary.failure)
                    self.assertIn(f"all {sc.READ_ATTEMPTS} tries", canary.failure)
                    self.assertEqual(api.flaky_gets, sc.READ_ATTEMPTS, "bounded: no more tries")
                    self.assertEqual(api.calls_matching("PUT", "/merge"), [])

    def test_the_run_48322412573_failure_now_exits_three(self):
        # Exactly the observed case: the pre-merge read-back answering HTTP 500.
        api = FlakyReads(f"/commits/{HEAD1}/check-runs", None, 500)
        canary, code = run_probe(api)
        self.assertEqual(code, 3)
        self.assertIn("last: HTTP 500", canary.failure)
        report = sc.render(canary)
        self.assertIn("CANNOT PROBE (exit 3)", report)
        self.assertIn("answers from GitHub", report)
        self.assertNotIn("strict-canary: FAIL", report)
        self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1, "cleanup still runs")

    def test_a_single_500_on_the_read_back_passes(self):
        api = FlakyReads(f"/commits/{HEAD1}/check-runs", 1, 500)
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(clock.sleeps[0], sc.READ_RETRY_DELAYS[0])

    def test_a_4xx_read_is_not_retried(self):
        api = FlakyReads("/compare/", None, 404)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(api.flaky_gets, 1)
        self.assertIn("HTTP 404", canary.failure)

    def test_the_merge_attempt_is_never_retried(self):
        for status in (500, 502, 503):
            with self.subTest(status=status):
                api = FakeApi(merge_status=status)
                canary, code = run_probe(api)
                self.assertEqual(code, 1)
                self.assertFalse(canary.blocked)
                self.assertEqual(len(api.calls_matching("PUT", "/merge")), 1)
                self.assertIn(f"HTTP {status}", canary.failure)
                self.assertIn(str(sc.MERGE_REFUSED_STATUS), canary.failure)

        class MergeLost(FakeApi):
            def call(self, method, path, body=None):
                if method == "PUT" and path.endswith("/merge"):
                    self.calls.append((method, path, body))
                    raise sc.TransportError("PUT merge: timed out")
                return super().call(method, path, body)

        api = MergeLost()
        canary, code = run_probe(api)
        self.assertEqual(code, 1, "a merge with no answer is not 'cannot probe'")
        self.assertEqual(len(api.calls_matching("PUT", "/merge")), 1)

    def test_an_accepted_merge_still_fails_after_a_retried_read(self):
        api = FlakyReads("/pulls/99", 2, 502, merge_status=200)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertTrue(canary.merged)
        self.assertIn("PROTECTION REGRESSED", canary.failure)

    def test_writes_are_not_retried(self):
        api = FakeApi(check_runs_status=502)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(len(api.calls_matching("POST", "/check-runs")), 1)
        self.assertEqual(len(api.calls_matching("POST", "/git/commits")), 1)
        self.assertEqual(len(api.calls_matching("POST", "/git/refs")), 1)

    def test_lost_create_lookup_retries_its_read(self):
        api = FlakyReads("/pulls?", 2, 502, lose_response={"pulls": "transport"})
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        # Three tries of the lookup, then the open-PR listing the branch
        # delete reads first (since #202).
        self.assertEqual(api.flaky_gets, 4)
        self.assertEqual(len(api.calls_matching("PATCH", "/pulls/99")), 1)
        self.assertFalse(canary.cleanup_failed)

    def test_lost_create_lookup_that_never_answers_is_a_cleanup_failure(self):
        api = FlakyReads("/pulls?", None, "transport", lose_response={"pulls": "transport"})
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(api.flaky_gets, sc.READ_ATTEMPTS)
        self.assertTrue(canary.cleanup_failed)

    def test_pending_work_lookup_failure_keeps_the_verdict(self):
        # The positive control failed (refresh stays blocked); the diagnostic
        # check-runs listing then fails too. That must stay a FAIL (exit 1),
        # not turn into "GitHub unavailable".
        class Diag(FakeApi):
            def call(self, method, path, body=None):
                if method == "GET" and path == f"/repos/{REPO}/commits/{HEAD2}/check-runs":
                    self.calls.append((method, path, body))
                    raise sc.TransportError("GET check-runs: timed out")
                return super().call(method, path, body)

        api = Diag(refreshed_state="blocked")
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertFalse(canary.blocked)
        self.assertIn("check-runs lookup failed", canary.failure)
        diagnostic = [c for c in api.calls if c[1] == f"/repos/{REPO}/commits/{HEAD2}/check-runs"]
        self.assertEqual(len(diagnostic), sc.READ_ATTEMPTS)

    def test_retry_schedule_is_pinned(self):
        # The exact schedule, not one derived from the constants (GPT review of
        # ca4c0df, F4): changing it is a decision, and the changelog states it.
        self.assertEqual(sc.READ_ATTEMPTS, 4)
        self.assertEqual(sc.READ_RETRY_DELAYS, (2.0, 5.0, 10.0))

    def test_exhausted_read_sleeps_exactly_the_schedule(self):
        api = FlakyReads("/commits/main", None, 503)
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 3)
        self.assertEqual(api.flaky_gets, 4)
        self.assertEqual(clock.sleeps, [2.0, 5.0, 10.0])

    def test_retries_crossing_the_deadline_start_no_further_poll(self):
        # The read-back's first page fails three times (17 s of retry delay,
        # past the 6 s poll_timeout), then answers without the run. The poll
        # must end there: no poll sleep, no second listing.
        api = FlakyReads(f"/commits/{HEAD1}/check-runs", 3, 502, check_runs_lag={HEAD1: None})
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn("no green", canary.failure)
        self.assertEqual(clock.sleeps, [2.0, 5.0, 10.0])
        self.assertEqual(api.check_runs_gets[HEAD1], 1, "one answered listing, then stop")

    def test_retries_crossing_the_deadline_ask_for_no_later_page(self):
        # Page 1 is full of other runs, so the probe's run would be on page 2;
        # page 1's retries pass the deadline, so page 2 is never asked for.
        api = FlakyReads(f"/commits/{HEAD1}/check-runs", 3, 502, listing_filler=sc.CHECK_RUN_PAGE_SIZE)
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 1)
        pages = [c[1] for c in api.calls_matching("GET", f"/commits/{HEAD1}/check-runs")]
        self.assertFalse(any("page=2" in p for p in pages), pages)
        self.assertEqual(clock.sleeps, [2.0, 5.0, 10.0])


class AfterRefreshFlaky(FakeApi):
    """GET pulls/99 fails `failures` times (None: forever) once `ok_before`
    reads of it have succeeded since update-branch was called: 0 targets the
    refreshed-head wait's first read, and with refresh_delay=0 (the head moves
    at once) 1 targets the post-refresh mergeable_state wait."""

    def __init__(self, ok_before: int, failures: int | None, failure=500, **kwargs):
        super().__init__(**kwargs)
        self.ok_before = ok_before
        self.failures = failures
        self.failure = failure
        self.updated = False
        self.ok_after_update = 0
        self.failed = 0

    def call(self, method, path, body=None):
        if method == "PUT" and path.endswith("/update-branch"):
            self.updated = True
        if method == "GET" and path == f"/repos/{REPO}/pulls/99" and self.updated:
            if self.ok_after_update == self.ok_before and (
                    self.failures is None or self.failed < self.failures):
                self.failed += 1
                self.calls.append((method, path, body))
                if self.failure == "transport":
                    raise sc.TransportError("GET pulls/99: RemoteDisconnected")
                return self.failure, {"message": "Server Error"}
            self.ok_after_update += 1
        return super().call(method, path, body)


class ReviewRoundCa4c0df(unittest.TestCase):
    """GPT review of #237 at ca4c0df."""

    # F1: an outage must not hide a cleanup failure.
    def test_f1_outage_plus_failed_cleanup_exits_one(self):
        api = FlakyReads(f"/commits/{HEAD1}/check-runs", None, 500, delete_status=403)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertTrue(canary.blocked and canary.cleanup_failed)
        self.assertFalse(canary.cannot_probe)
        self.assertIn("GitHub unavailable", canary.failure)
        self.assertIn("cleanup failed", canary.failure)
        report = sc.render(canary)
        self.assertIn("strict-canary: FAIL", report)
        self.assertNotIn("CANNOT PROBE", report)

    def test_f1_config_block_plus_failed_cleanup_exits_one(self):
        api = FakeApi(pulls_status=403, delete_status=500)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertIn("cleanup failed", canary.failure)

    # F2: a failed positive control is not replaced by exit 3.
    def test_f2_positive_control_failure_needs_no_further_read(self):
        api = FakeApi(refreshed_state="blocked")
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertIn("after refresh", canary.failure)

    def test_f2_outage_after_a_failed_positive_control_keeps_exit_one(self):
        # Refreshed head stays blocked until the deadline; every read after
        # that point (only the diagnostic listing now) answers 500.
        class Late(FakeApi):
            def call(self, method, path, body=None):
                if (method == "GET" and self.refreshed and path.endswith(f"/commits/{HEAD2}/check-runs")):
                    self.calls.append((method, path, body))
                    return 500, {}
                return super().call(method, path, body)

        api = Late(refreshed_state="blocked")
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertFalse(canary.blocked)
        self.assertIn("check-runs lookup -> HTTP 500", canary.failure)

    def test_f2_no_pull_request_read_after_the_wait_gives_up(self):
        # GPT's scenario: the refreshed head stays blocked to the deadline, and
        # every pull request read after the wait's last one answers 500. With
        # run_probe's clock the wait makes 5 reads after update-branch (one by
        # the refreshed-head wait, four by the state wait); a sixth read would
        # exhaust its retries and turn this FAIL into exit 3.
        api = AfterRefreshFlaky(5, None, 500, refreshed_state="blocked")
        canary, code = run_probe(api)
        self.assertEqual(api.ok_after_update, 5)
        self.assertEqual(api.failed, 0, "no pull request read after the wait")
        self.assertEqual(code, 1)
        self.assertFalse(canary.blocked)
        self.assertIn("after refresh", canary.failure)

    def test_f2_diagnostic_is_not_read_on_success(self):
        api = FakeApi()
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        bare = [c for c in api.calls if c[1] == f"/repos/{REPO}/commits/{HEAD2}/check-runs"]
        self.assertEqual(bare, [])

    def test_f2_mergeable_false_on_the_last_poll_fails(self):
        api = FakeApi(mergeable=False)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertIn("mergeable=False", canary.failure)

    # F3: phase-specific faults at the later read sites.
    def test_f3_refreshed_head_wait_retries_and_exhausts(self):
        for failure in (502, "transport"):
            with self.subTest(failure=failure):
                api = AfterRefreshFlaky(0, 3, failure, refresh_delay=2)
                canary, code = run_probe(api)
                self.assertEqual(code, 0, canary.failure)
                self.assertEqual(api.failed, 3)
                api = AfterRefreshFlaky(0, None, failure, refresh_delay=2)
                canary, code = run_probe(api)
                self.assertEqual(code, 3, canary.failure)
                self.assertEqual(api.failed, 4)
                self.assertIn("GET pulls/99", canary.failure)
                self.assertEqual(api.calls_matching("POST", "/check-runs")[1:], [],
                                 "no post-refresh check: the refreshed head was never seen")

    def test_f3_post_refresh_state_wait_retries_and_exhausts(self):
        for failure in (502, "transport"):
            with self.subTest(failure=failure):
                api = AfterRefreshFlaky(1, 3, failure)
                canary, code = run_probe(api)
                self.assertEqual(code, 0, canary.failure)
                self.assertEqual(api.failed, 3)
                self.assertEqual(len(api.calls_matching("POST", "/check-runs")), 2,
                                 "the failures fell after the post-refresh check")
                api = AfterRefreshFlaky(1, None, failure)
                canary, code = run_probe(api)
                self.assertEqual(code, 3, canary.failure)
                self.assertEqual(api.failed, 4)
                self.assertEqual(len(api.calls_matching("POST", "/check-runs")), 2)

    def test_f3_lost_branch_create_lookup_retries_its_read(self):
        api = FlakyReads("/git/ref/heads/", 2, 502, lose_response={"refs": "transport"},
                         after_create=True)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        # Three tries of the lookup, then the fresh read the branch delete
        # needs (since #202).
        self.assertEqual(api.flaky_gets, 4)
        self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1)
        self.assertFalse(canary.cleanup_failed)

    def test_f3_lost_branch_create_lookup_that_never_answers(self):
        for failure in (502, "transport"):
            with self.subTest(failure=failure):
                api = FlakyReads("/git/ref/heads/", None, failure, lose_response={"refs": "transport"},
                                 after_create=True)
                canary, code = run_probe(api)
                self.assertEqual(code, 1)
                self.assertEqual(api.flaky_gets, 4)
                self.assertTrue(canary.cleanup_failed)
                self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])


class BreakTestA0e2a0b(unittest.TestCase):
    """Break test of #237 at a0e2a0b: contract probes from a fresh reader."""

    def test_h1_outage_during_a_state_wait_keeps_what_the_wait_saw(self):
        # Strict mode off looks like a head that reports `clean`, never
        # `behind`. An outage in the middle of that wait must not drop it.
        class StrictOffThenOutage(FakeApi):
            def __init__(self):
                super().__init__(states=("clean",) * 3)
                self.reads = 0

            def call(self, method, path, body=None):
                if method == "GET" and path == f"/repos/{REPO}/pulls/99":
                    self.reads += 1
                    if self.reads > 3:
                        self.calls.append((method, path, body))
                        return 500, {}
                return super().call(method, path, body)

        canary, code = run_probe(StrictOffThenOutage())
        self.assertEqual(code, 3)
        self.assertIn("seen before that: clean, clean, clean", canary.failure)
        self.assertIn("report behind", canary.failure)

    def test_h5_a_misconfiguration_is_not_told_to_wait_for_github(self):
        # A name that does not resolve or a certificate the runner rejects
        # fails every run the same way; "run again once GitHub answers" would
        # send the operator to wait for nothing.
        import socket
        import ssl

        for reason in (socket.gaierror(-2, "Name or service not known"),
                       ssl.SSLCertVerificationError(1, "certificate verify failed")):
            with self.subTest(reason=type(reason).__name__):
                def opener(_request, timeout=None, _reason=reason):
                    raise urllib.error.URLError(_reason)

                sleeps = []
                canary = sc.StrictCanary(sc.GitHub("tok", api_root="https://api.example.invalid",
                                                   opener=opener),
                                         REPO, run_id="test-run", sleep=sleeps.append)
                code = canary.run()
                self.assertEqual(code, 3)
                self.assertEqual(sleeps, [2.0, 5.0, 10.0])
                self.assertIn("check --api-root and the runner's network", canary.failure)
                self.assertNotIn("once GitHub answers", canary.failure)

    def test_h6_cleanup_message_claims_a_green_check_only_once_one_was_posted(self):
        # The compare (after the branch is made, before any check) never
        # answers; cleanup can still read the branch, and its delete fails.
        api = FlakyReads("/compare/", None, 503, delete_status=503)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(api.calls_matching("POST", "/check-runs"), [])
        self.assertNotIn("green check must not", canary.failure)
        self.assertIn("no green check was placed yet", canary.failure)

        api = FakeApi(merge_status=422, delete_status=503)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertIn("a stale head with a green check must not be left behind", canary.failure)

    def test_h3_a_merge_with_no_clear_answer_warns_it_may_have_merged(self):
        # The server can apply the merge and lose the answer. Exit 1 as before,
        # never retried, never "refused": the report says to look for the marker.
        class AppliedThenLost(FakeApi):
            def __init__(self, mode):
                super().__init__()
                self.mode = mode

            def call(self, method, path, body=None):
                if method == "PUT" and path.endswith("/merge"):
                    self.calls.append((method, path, body))
                    if self.mode == "transport":
                        raise sc.TransportError("PUT merge: TimeoutError: timed out")
                    return self.mode, {"message": "Server Error"}
                return super().call(method, path, body)

        for mode in (500, 502, "transport"):
            with self.subTest(mode=mode):
                api = AppliedThenLost(mode)
                canary, code = run_probe(api)
                self.assertEqual(code, 1)
                self.assertFalse(canary.blocked)
                self.assertEqual(len(api.calls_matching("PUT", "/merge")), 1, "never retried")
                self.assertTrue(canary.merge_unknown)
                self.assertIn("may have been applied", canary.failure)
                self.assertNotIn("refused with", canary.failure)
                report = sc.render(canary)
                self.assertIn(f"check main for {sc.MARKER_PATH}", report)
                self.assertIn("strict-canary: FAIL", report)

    def test_h3_a_definite_refusal_carries_no_merge_warning(self):
        for status in (405, 422):
            with self.subTest(status=status):
                canary, _ = run_probe(FakeApi(merge_status=status))
                self.assertFalse(canary.merge_unknown)
                self.assertNotIn("may have been applied", sc.render(canary))

    def test_gpt_p3_positive_control_uses_the_same_payload(self):
        # GPT review of a0e2a0b, P3: the state poll that answers `clean` with
        # mergeable=False decides. Any later read would see mergeable=True, or
        # a 500 that would exhaust into exit 3; neither may happen.
        class FlipsAfterVerdict(FakeApi):
            def __init__(self):
                super().__init__(mergeable=False)
                self.decided = False
                self.reads_after = 0

            def call(self, method, path, body=None):
                # Armed once the post-refresh check is posted: from then on,
                # pull request reads are the mergeable_state wait's.
                if method == "GET" and path == f"/repos/{REPO}/pulls/99" and HEAD2 in self.check_run_heads:
                    if self.decided:
                        self.reads_after += 1
                        self.calls.append((method, path, body))
                        return 500, {}
                    status, payload = super().call(method, path, body)
                    if payload.get("mergeable_state") == "clean":
                        self.decided = True
                        self.mergeable = True  # what a separate read would see
                    return status, payload
                return super().call(method, path, body)

        api = FlipsAfterVerdict()
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertIn("mergeable=False", canary.failure)
        self.assertEqual(api.reads_after, 0, "no pull request read after the deciding poll")


class ReviewRound247cada(unittest.TestCase):
    """GPT review of #237 at 247cada."""

    def test_f1_malformed_state_then_outage_still_exits_three(self):
        # A non-string mergeable_state followed by an exhausted read raised
        # TypeError while the outage message was built, skipping the verdict.
        for raw in (123, [1], {"x": 1}, True):
            with self.subTest(raw=raw):
                class Malformed(FakeApi):
                    def __init__(self):
                        super().__init__()
                        self.reads = 0

                    def call(self, method, path, body=None):
                        if method == "GET" and path == f"/repos/{REPO}/pulls/99":
                            self.reads += 1
                            self.calls.append((method, path, body))
                            if self.reads == 1:
                                return 200, {"number": 99, "mergeable_state": raw, "head": {"sha": HEAD1}}
                            return 503, {}
                        return super().call(method, path, body)

                canary, code = run_probe(Malformed())
                self.assertEqual(code, 3, canary.failure)
                self.assertIn(f"seen before that: {raw!r}", canary.failure)
                self.assertIn("CANNOT PROBE", sc.render(canary))

    def test_f1_malformed_state_to_the_deadline_is_a_verdict(self):
        # An unhashable state used to raise TypeError in the `in accept`
        # lookup (also on #202's head); it now reads as a state that never
        # became `behind`.
        class Unhashable(FakeApi):
            def call(self, method, path, body=None):
                if method == "GET" and path == f"/repos/{REPO}/pulls/99":
                    self.calls.append((method, path, body))
                    return 200, {"number": 99, "mergeable_state": [1], "head": {"sha": HEAD1}}
                return super().call(method, path, body)

        canary, code = run_probe(Unhashable())
        self.assertEqual(code, 1)
        self.assertIn("never reported 'behind' (last state '[1]')", canary.failure)

    def test_f2_lost_check_run_answer_still_counts_as_a_placed_check(self):
        # The server creates the check and the answer is lost: the flag must
        # already be set, so a failed cleanup warns about a green check.
        for mode in ("transport", 503):
            with self.subTest(mode=mode):
                class CreatedThenLost(FakeApi):
                    def call(self, method, path, body=None):
                        if method == "POST" and path == f"/repos/{REPO}/check-runs":
                            super().call(method, path, body)  # the run is created
                            if mode == "transport":
                                raise sc.TransportError("POST check-runs: timed out")
                            return 503, {"message": "Service Unavailable"}
                        return super().call(method, path, body)

                api = CreatedThenLost(delete_status=503)
                canary, code = run_probe(api)
                self.assertEqual(code, 1)
                self.assertEqual(len(api.calls_matching("POST", "/check-runs")), 1)
                self.assertEqual(len(api.created_runs), 1)
                self.assertIn("a stale head with a green check must not be left behind", canary.failure)


class BreakTestDa022c2(unittest.TestCase):
    """Break test of #237 at da022c2: contract probes from a fresh reader."""

    def test_h1_a_deeply_nested_body_decodes_as_empty(self):
        self.assertEqual(sc._decode(b"[" * 100000), {})

    def test_h1_a_merge_2xx_with_a_deeply_nested_body_is_still_a_regression(self):
        class DeepMergeBody(FakeApi):
            def call(self, method, path, body=None):
                if method == "PUT" and path.endswith("/merge"):
                    self.calls.append((method, path, body))
                    return 200, sc._decode(b"[" * 100000)
                return super().call(method, path, body)

        canary, code = run_probe(DeepMergeBody())
        self.assertEqual(code, 1)
        self.assertTrue(canary.merged)
        self.assertIn("PROTECTION REGRESSED", canary.failure)

    def test_h3_a_non_string_sha_fails_the_probe_with_a_verdict(self):
        class TipNotText(FakeApi):
            def call(self, method, path, body=None):
                if method == "GET" and path == f"/repos/{REPO}/commits/main":
                    self.calls.append((method, path, body))
                    return 200, {"sha": 12345}
                return super().call(method, path, body)

        class MarkerShaNotText(FakeApi):
            def call(self, method, path, body=None):
                if method == "POST" and path.endswith("/git/commits"):
                    super().call(method, path, body)
                    return 201, {"sha": {"a": 1}}
                return super().call(method, path, body)

        class BaseShaNotText(FakeApi):
            def call(self, method, path, body=None):
                if method == "GET" and path == f"/repos/{REPO}/git/commits/{TIP}":
                    self.calls.append((method, path, body))
                    return 200, {"sha": TIP, "tree": {"sha": "1" * 40}, "parents": [{"sha": ["b"]}]}
                return super().call(method, path, body)

        for api, text in ((TipNotText(), "commits/main returned no commit id"),
                          (MarkerShaNotText(), "marker commit carried no commit id"),
                          (BaseShaNotText(), "history entry carried no commit id")):
            with self.subTest(api=type(api).__name__):
                canary, code = run_probe(api)
                self.assertEqual(code, 1)
                self.assertIn(text, canary.failure)
                self.assertIn("strict-canary: FAIL", sc.render(canary))

    def test_h3_a_non_string_refreshed_head_after_the_refusal_is_a_verdict(self):
        # After the 405 the refreshed-head wait reads head.sha; a non-string
        # one used to raise TypeError on [:7], losing the verdict.
        class RefreshedHeadNotText(FakeApi):
            def call(self, method, path, body=None):
                status, payload = super().call(method, path, body)
                if method == "GET" and path == f"/repos/{REPO}/pulls/99" and self.refreshed:
                    payload = dict(payload)
                    payload["head"] = {"sha": 7}
                return status, payload

        canary, code = run_probe(RefreshedHeadNotText())
        self.assertEqual(code, 1)
        self.assertIn("merge-refused", " ".join(canary.steps))
        self.assertIn("the head is not a commit id", canary.failure)

    def test_h2_h5_a_bad_target_exits_two_before_any_call(self):
        import contextlib
        import os
        from unittest import mock

        cases = (
            (["--repo", REPO, "--api-root", "api.github.com"], "--api-root"),
            (["--repo", REPO, "--api-root", "ftp://example.invalid"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://api.github.com/a b"], "--api-root"),
            # GPT review of 3711471, F1 and F2:
            (["--repo", REPO, "--api-root", "https://[broken"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://host:bad/api/v3"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://host:65536/api/v3"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://host/api/v3?x=1"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://host/api/v3?"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://host/api/v3#fragment"], "--api-root"),
            # GPT review of c021136:
            (["--repo", REPO, "--api-root", "https://example.invalid/café"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://user:pw@example.invalid/api/v3"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://host:0/x"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://ho%73t/x"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://bücher.example/x"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://-bad-.example/x"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://[::g]/x"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://host/a b"], "--api-root"),
            # GPT review of afc87aa: legacy numeric IPv4 forms, dot and empty
            # path segments, a trailing-dot host, an over-long host name.
            (["--repo", REPO, "--api-root", "https://1.2.3/"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://012.1.1.1/"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://123/"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://999.1.1.1/"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://0x7f.1/"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://0x7f000001/"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://api.github.com./"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://" + ".".join(["a" * 63] * 4) + "/"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://host/api/../v3"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://host/api/%2E%2e/v3"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://host/./api/v3"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://host//api/v3"], "--api-root"),
            (["--repo", REPO, "--api-root", "https://host/api/v3//"], "--api-root"),
            # GPT review of ef14203: an escaped separator makes a new segment
            # once a server decodes the path.
            (["--repo", REPO, "--api-root", "http://127.0.0.1:9/prefix%2f.."], "--api-root"),
            (["--repo", REPO, "--api-root", "http://127.0.0.1:9/prefix%2F..%2Fv3"], "--api-root"),
            (["--repo", REPO, "--api-root", "http://127.0.0.1:9/prefix%5c.."], "--api-root"),
            (["--repo", REPO, "--api-root", "http://127.0.0.1:9/%252e%252e/v3"], "--api-root"),
            (["--repo", REPO, "--api-root", "http://127.0.0.1:9/api%00/v3"], "--api-root"),
            (["--repo", REPO, "--api-root", "http://127.0.0.1:9/api%0a/v3"], "--api-root"),
            (["--repo", REPO, "--api-root", "http://127.0.0.1:9/caf%C3/v3"], "--api-root"),
            (["--repo", "owner/my repo", "--api-root", "http://127.0.0.1:9"], "--repo"),
            (["--repo", "owner", "--api-root", "http://127.0.0.1:9"], "--repo"),
            (["--repo", "owner/name/extra", "--api-root", "http://127.0.0.1:9"], "--repo"),
            (["--repo", "owner/..", "--api-root", "http://127.0.0.1:9"], "--repo"),
            (["--repo", "o\nx/r", "--api-root", "http://127.0.0.1:9"], "--repo"),
        )
        for args, flag in cases:
            with self.subTest(args=args):
                err = io.StringIO()
                opened = []
                with mock.patch.dict(os.environ, {"GH_TOKEN": "dummy"}), \
                        mock.patch.object(sc, "_open", side_effect=opened.append), \
                        contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                    code = sc.main(["--run-id", "1", *args])
                self.assertEqual(code, 2)
                self.assertIn(flag, err.getvalue())
                self.assertEqual(opened, [], "nothing is called")

    def test_h2_h5_good_targets_pass(self):
        for repo, root in (("StepenkoAnatoli/Holdshort", "https://api.github.com"),
                           ("o-1/r.name_x-y", "http://127.0.0.1:9"),
                           ("o/r", "https://ghe.example.com/api/v3"),
                           ("o/r", "https://ghe.example.com:8443/api/v3/"),
                           ("o/r", "http://[::1]:9"),
                           # GPT review of 3711471, F3: an Enterprise Managed User owner.
                           ("alice_contoso/project", "https://api.github.com"),
                           ("o/r", "https://xn--bcher-kva.example/api/v3"),
                           ("o/r", "https://10.0.0.1:65535/caf%C3%A9/"),
                           ("o/r", "http://[2001:db8::1]/api/v3"),
                           # GPT review of afc87aa: schemes are case-insensitive.
                           ("o/r", "HTTPS://api.github.com"),
                           ("o/r", "Http://127.0.0.1:9/"),
                           ("o/r", "https://192.168.0.10/api/v3"),
                           ("o/r", "https://1password.example/api/v3"),
                           ("o/r", "https://host.example/a.b/..c/v3"),
                           ("o/r", "https://host.example/caf%C3%A9/%7Eteam/v3"),
                           ("o/r", "https://" + ".".join(["a" * 63] * 3 + ["a" * 61]))):
            with self.subTest(repo=repo, root=root):
                self.assertIsNone(sc.target_error(repo, root))

    def test_h4_a_definitely_refused_check_is_not_reported_as_left_behind(self):
        for status in (403, 422):
            with self.subTest(status=status):
                canary, code = run_probe(FakeApi(check_runs_status=status, delete_status=500))
                self.assertEqual(code, 1)
                self.assertIn("cleanup failed", canary.failure)
                self.assertNotIn("green check must not", canary.failure)
                self.assertIn("no green check was placed yet", canary.failure)

    def test_h4_a_refused_post_refresh_check_keeps_the_pre_merge_one(self):
        # The pre-merge check is on a head; refusing the second POST must not
        # make cleanup say no green check was placed.
        class SecondCheckRefused(FakeApi):
            def call(self, method, path, body=None):
                if (method == "POST" and path == f"/repos/{REPO}/check-runs"
                        and (body or {}).get("head_sha") == HEAD2):
                    self.calls.append((method, path, body))
                    return 422, {"message": "Unprocessable"}
                return super().call(method, path, body)

        canary, code = run_probe(SecondCheckRefused(delete_status=500))
        self.assertEqual(code, 1)
        self.assertIn("a stale head with a green check must not be left behind", canary.failure)

    def test_target_error_never_raises_and_does_not_echo_credentials(self):
        class Hostile:
            def __repr__(self):
                raise RuntimeError("repr")

        for repo, root in ((Hostile(), "https://h"), ("o/r", Hostile()),
                           (10 ** 5000, "https://h"), ("o/r", None)):
            with self.subTest(repo=type(repo).__name__, root=type(root).__name__):
                self.assertIsInstance(sc.target_error(repo, root), str)

    def test_a_rejected_value_is_never_echoed(self):
        # GPT review of afc87aa, F2 and F4: a mistyped argument can hold a
        # token, and a str subclass's repr can raise.
        import contextlib
        import os
        from unittest import mock

        class BadString(str):
            def __repr__(self):
                raise RuntimeError("repr")

        for repo, root in (("o/r", "https://user:TEST_SECRET@example.invalid"),
                           ("o/r", "https://example.invalid/api/v3?access_token=TEST_SECRET"),
                           ("o/r", "https://example.invalid/api/v3#TEST_SECRET"),
                           ("o/r", "TEST_SECRET"),
                           ("ghp_TEST_SECRET", "https://api.github.com"),
                           ("o/r TEST_SECRET", "https://api.github.com"),
                           (BadString("TEST_SECRET"), "https://api.github.com"),
                           ("o/r", BadString("TEST_SECRET"))):
            with self.subTest(repo=str.__str__(repo), root=str.__str__(root)):
                message = sc.target_error(repo, root)
                self.assertIsInstance(message, str)
                self.assertNotIn("TEST_SECRET", message)
                err = io.StringIO()
                with mock.patch.dict(os.environ, {"GH_TOKEN": "dummy"}), \
                        mock.patch.object(sc, "_open", side_effect=AssertionError), \
                        contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                    code = sc.main(["--run-id", "1", "--repo", str.__str__(repo), "--api-root", str.__str__(root)])
                self.assertEqual(code, 2)
                self.assertNotIn("TEST_SECRET", err.getvalue())

    def test_every_accepted_root_builds_a_request(self):
        # The contract the allowlist exists for: a root it accepts never makes
        # urllib or http.client raise while the request is being built.
        import http.client

        for root in ("https://api.github.com", "https://ghe.example.com:8443/api/v3/",
                     "http://[::1]:9", "https://xn--bcher-kva.example/api/v3",
                     "https://10.0.0.1:65535/caf%C3%A9/", "HTTPS://api.github.com"):
            with self.subTest(root=root):
                self.assertIsNone(sc.target_error(REPO, root))
                request = urllib.request.Request(root.rstrip("/") + "/repos/o/r/commits/main")
                conn = http.client.HTTPConnection(request.host)
                conn.putrequest("GET", request.selector)


class BreakTest0c0dccb(unittest.TestCase):
    """Break test of 0c0dccb: contract probes from a fresh reader. Each is red
    on 0c0dccb."""

    def _main(self, argv, env=None):
        import contextlib
        import os
        from unittest import mock

        opened, err = [], io.StringIO()
        values = {"GH_TOKEN": "dummy", "GITHUB_RUN_ID": "5", "GITHUB_RUN_ATTEMPT": "1", **(env or {})}
        with mock.patch.dict(os.environ, values), \
                mock.patch.object(sc, "_open", side_effect=lambda req, *a, **k: opened.append(req)), \
                mock.patch.object(sc.time, "sleep", side_effect=AssertionError("no wait before exit 2")), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = sc.main(argv)
        return code, opened, err.getvalue()

    def test_h1_a_unicode_case_fold_of_the_scheme_is_exit_two(self):
        # 'ſ' (U+017F) folds to 's' under re.IGNORECASE: httpſ:// matched the
        # scheme, urllib then refused it as an unknown url type, and that was
        # retried for 17 s and reported as GitHub unavailable (exit 3).
        for root in ("httpſ://api.github.com", "HTTPſ://api.github.com"):
            with self.subTest(root=root):
                self.assertIsNotNone(sc.target_error(REPO, root))
                code, opened, _err = self._main(["--run-id", "1", "--api-root", root])
                self.assertEqual((code, opened), (2, []))

    def test_h2_h3_h4_a_bad_run_id_is_exit_two_before_any_call(self):
        # A non-ASCII id raised UnicodeEncodeError after the branch was made;
        # '#' and '%2F' made reads and the cleanup DELETE name another branch;
        # an empty id skipped the GITHUB_RUN_ATTEMPT check and raised.
        for run_id in ("é", "1#x", "1%2Fx", "", "-x", ".x", "a..b", "x.lock", "a b", "test.",
                       "a/b", "a" * 65, "SECRET\n"):
            with self.subTest(run_id=run_id):
                code, opened, err = self._main([f"--run-id={run_id}"], {"GITHUB_RUN_ATTEMPT": "x"})
                self.assertEqual((code, opened), (2, []))
                self.assertIn("--run-id", err)
                if run_id:
                    self.assertNotIn(run_id.strip(), err.replace("--run-id", ""))

    def test_good_run_ids_pass_including_both_default_forms(self):
        for run_id in ("1", "test-run", "5-1", "abc_1.2", "a" * 64,
                       sc.default_run_id({}), sc.default_run_id({"GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "2"})):
            with self.subTest(run_id=run_id):
                self.assertIsNone(sc.run_id_error(run_id))

    def test_h7_a_malformed_head_sha_fails_the_probe_without_entering_a_path(self):
        # A non-hex head sha after the refresh went into request paths, where
        # a space is a transport error: retried, then exit 3.
        for bad in ("ab cd", "é" * 40, "g" * 40, "3" * 39):
            with self.subTest(sha=bad):
                self.assertFalse(sc.is_commit_id(bad))

                class BadHead(FakeApi):
                    def call(self, method, path, body=None):
                        if " " in path or not path.isascii():
                            raise sc.TransportError("InvalidURL: bad path")
                        status, payload = super().call(method, path, body)
                        if self.refreshed and path.endswith("/pulls/99"):
                            payload = {**payload, "head": {"sha": bad}}
                        return status, payload

                api = BadHead()
                canary, code = run_probe(api)
                self.assertEqual(code, 1)
                self.assertFalse(any(bad in call[1] for call in api.calls))
        self.assertTrue(sc.is_commit_id("a" * 64))


class ReviewRoundF1cf6b2(unittest.TestCase):
    """GPT review of f1cf6b2. Each test is red on f1cf6b2."""

    def test_f1_a_run_id_ending_in_a_dot_is_refused(self):
        # git check-ref-format refuses canary/strict-probe-test.
        for run_id in ("test.", "a.", "1-2."):
            with self.subTest(run_id=run_id):
                self.assertIsNotNone(sc.run_id_error(run_id))
        self.assertIsNone(sc.run_id_error("a.b"))

    def test_f2_a_bad_pr_number_is_reconciled_not_put_in_a_path(self):
        # A 2xx create answer whose number is not a positive int: before, a
        # truthy "é" went into the merge and close paths (UnicodeEncodeError,
        # no verdict); now the PR is found by head, base and title in
        # cleanup, closed by its real number, and the branch is deleted.
        for bad in ("é", "99", "1/../2", True, 0, -1, 1.5, None, [99]):
            with self.subTest(number=bad):
                class BadNumber(FakeApi):
                    def call(self, method, path, body=None):
                        if not path.isascii() or " " in path:
                            raise UnicodeEncodeError("ascii", path, 0, 1, "not ASCII")
                        status, payload = super().call(method, path, body)
                        if method == "POST" and path.endswith("/pulls"):
                            payload = {**payload, "number": bad}
                        return status, payload

                api = BadNumber()
                canary, code = run_probe(api)
                self.assertEqual(code, 1)
                self.assertIn("carried no number", canary.failure)
                paths = [call[1] for call in api.calls]
                self.assertTrue(any(p.endswith("/pulls/99") for p in paths if "pulls/" in p),
                                "the real PR is closed by the number the lookup found")
                self.assertFalse(any(p.rsplit("/", 1)[-1] == str(bad) for p in paths if "/pulls/" in p
                                     and str(bad) != "99"))
                self.assertTrue(api.calls_matching("DELETE", "/git/refs/heads/"))
                self.assertFalse(canary.cleanup_failed)

    def test_f2_the_cleanup_lookup_never_takes_a_bad_number(self):
        # GPT review of fbe794d, F1: the lookup's own number check, through
        # reconciliation. The create answer is lost, and the one matching pull
        # request in the listing has a number that is not a positive int: it is
        # not taken and no PATCH is sent. Since #202 (merged at c7f3951) that is
        # an unresolved cleanup, so the branch is left in place as well.
        for bad in (True, "99", 0, -1, 1.5, None, "é"):
            with self.subTest(number=bad):
                class BadListing(FakeApi):
                    def call(self, method, path, body=None):
                        if not path.isascii():
                            raise UnicodeEncodeError("ascii", path, 0, 1, "not ASCII")
                        status, payload = super().call(method, path, body)
                        if method == "GET" and "/pulls?" in path and isinstance(payload, list):
                            payload = [{**pull, "number": bad} for pull in payload]
                        return status, payload

                api = BadListing(lose_response={"pulls": "transport"})
                canary, code = run_probe(api)
                self.assertEqual(code, 1)
                self.assertIsNone(canary.pr)
                self.assertEqual(api.calls_matching("PATCH", "/pulls/"), [])
                self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
                self.assertTrue(canary.cleanup_failed)
                self.assertIn("no usable number", canary.failure)

    def test_f2_an_unusable_cleanup_listing_is_a_cleanup_failure(self):
        # GPT review of fbe794d, F2: a 200 that is not a list did not show
        # whether the pull request exists, so it is not reported as absent
        # (and, since #202, the branch is left in place).
        for listing in ({}, None, "x"):
            with self.subTest(listing=listing):
                class OddListing(FakeApi):
                    def call(self, method, path, body=None):
                        status, payload = super().call(method, path, body)
                        if method == "GET" and "/pulls?" in path:
                            return 200, listing
                        return status, payload

                api = OddListing(lose_response={"pulls": "transport"})
                canary, code = run_probe(api)
                self.assertEqual(code, 1)
                self.assertTrue(canary.cleanup_failed)
                self.assertIn("malformed", canary.failure)
                self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])

    def test_f2_a_lookup_number_that_is_a_bool_is_not_taken(self):
        self.assertFalse(sc.positive_int(True))
        self.assertFalse(sc.positive_int("1"))
        self.assertTrue(sc.positive_int(1))


def _isolate_from_ambient_proxies(test: unittest.TestCase) -> None:
    """For a test that drives the default opener (sc._open, proxies from the
    environment) against a loopback server: bypass every proxy, and set an
    unreachable one, so an ambient proxy can neither carry the request nor go
    unnoticed if the bypass ever stopped working."""
    import os
    from unittest import mock

    patcher = mock.patch.dict(os.environ, {
        "http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9",
        "https_proxy": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9",
        "no_proxy": "*", "NO_PROXY": "*",
    })
    patcher.start()
    test.addCleanup(patcher.stop)


class BreakTest740fef3(unittest.TestCase):
    """Break test of 740fef3: contract probes from a fresh reader. Each is red
    on 740fef3."""

    def test_h1_a_token_that_cannot_be_a_header_is_exit_two_and_not_shown(self):
        import contextlib
        import os
        from unittest import mock

        for token in ("FAKETOKEN123\n", "FAKETOKEN123\r\n", "FAKE…TOKEN123", "FAKE TOKEN123", " FAKETOKEN123",
                      "FAKE\udce2\udc80\udca6TOKEN123"):  # "…" as an ASCII locale delivers it
            with self.subTest(token=token):
                opened, out = [], io.StringIO()
                # A plain mapping in place of os.environ: under an ASCII locale
                # with UTF-8 mode off, os.environ cannot hold "…" (it would
                # arrive from the system as surrogate escapes), and setting it
                # raised before the tool ran.
                with mock.patch.object(os, "environ", {**os.environ, "GH_TOKEN": token, "GITHUB_RUN_ID": "5"}), \
                        mock.patch.object(sc, "_open", side_effect=lambda req, *a, **k: opened.append(req)), \
                        contextlib.redirect_stderr(out), contextlib.redirect_stdout(out):
                    code = sc.main(["--run-id", "1", "--api-root", "http://127.0.0.1:9"])
                self.assertEqual((code, opened), (2, []))
                self.assertNotIn("TOKEN123", out.getvalue())

    def test_h2_a_redirected_write_is_its_own_status_and_a_read_still_follows(self):
        # urllib re-sent a POST that got a 301 as a GET, and the GET's 200 was
        # taken as the create's. Real urllib against a loopback server.
        import http.server
        import threading

        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _answer(self):
                seen.append((self.command, self.path))
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                if not self.path.startswith("/moved"):
                    self.send_response(301)
                    self.send_header("Location", "/moved" + self.path)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = b"[]"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _answer

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        _isolate_from_ambient_proxies(self)
        api = sc.GitHub("dummy", api_root=f"http://127.0.0.1:{server.server_port}")
        for method in ("POST", "PATCH", "DELETE"):
            with self.subTest(method=method):
                seen.clear()
                status, _payload = api.call(method, "/repos/o/r/git/refs", {"x": 1} if method != "DELETE" else None)
                self.assertEqual(status, 301)
                self.assertEqual(seen, [(method, "/repos/o/r/git/refs")], "the write is not re-sent")
        seen.clear()
        self.assertEqual(api.call("GET", "/repos/o/r/pulls"), (200, []))
        self.assertEqual(seen, [("GET", "/repos/o/r/pulls"), ("GET", "/moved/repos/o/r/pulls")])

    def test_h3_a_created_but_unnumbered_pr_not_found_is_a_cleanup_failure(self):
        class Unnumbered(FakeApi):
            def call(self, method, path, body=None):
                status, payload = super().call(method, path, body)
                if method == "POST" and path.endswith("/pulls"):
                    payload = {**payload, "number": "99"}
                if method == "GET" and "/pulls?" in path:
                    payload = []
                return status, payload

        api = Unnumbered()
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertTrue(canary.cleanup_failed)
        self.assertIn("created (2xx) but no open or closed pull request", canary.failure)
        # Since #202 an unresolved cleanup leaves the branch in place.
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        # A lost create that finds nothing is still not a failure.
        canary, code = run_probe(FakeApi(lose_response={"pulls": "before"}))
        self.assertFalse(canary.cleanup_failed)


class ReviewRound2f2b813(unittest.TestCase):
    """GPT review of 2f2b813. Each test is red on 2f2b813."""

    def _redirect_server(self, location: str, code: int):
        import http.server
        import threading

        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _answer(self):
                seen.append((self.command, self.path))
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(code)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _answer

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        _isolate_from_ambient_proxies(self)
        return sc.GitHub("dummy", api_root=f"http://127.0.0.1:{server.server_port}"), seen

    def test_f2_a_write_redirect_to_a_malformed_location_is_its_own_status(self):
        # urllib parsed the Location before asking whether to follow, and a
        # malformed one raised ValueError out of cleanup: no verdict, no DELETE.
        for code in (301, 302, 303, 307, 308):
            api, seen = self._redirect_server("http://[broken/x", code)
            for method in ("POST", "PUT", "PATCH", "DELETE"):
                with self.subTest(code=code, method=method):
                    seen.clear()
                    status, _payload = api.call(method, "/repos/o/r/pulls/1", {"x": 1} if method != "DELETE" else None)
                    self.assertEqual(status, code)
                    self.assertEqual(len(seen), 1)

    def test_f2_a_read_redirect_to_a_malformed_location_is_a_transport_error(self):
        api, _seen = self._redirect_server("http://[broken/x", 301)
        with self.assertRaises(sc.TransportError):
            api.call("GET", "/repos/o/r/pulls")

    def test_f1_a_body_lost_after_a_2xx_keeps_the_status(self):
        import http.client

        class Cut(io.BytesIO):
            status = 201

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, *args):
                raise http.client.IncompleteRead(b"{", 10)

        api = sc.GitHub("dummy", opener=lambda request, timeout=None: Cut())
        with self.assertRaises(sc.TransportError) as caught:
            api.call("POST", "/repos/o/r/pulls", {"x": 1})
        self.assertEqual(caught.exception.status, 201)

    def _created_then_cut(self, open_listing, closed_listing):
        class CreatedThenCut(FakeApi):
            def call(self, method, path, body=None):
                if method == "POST" and path.endswith("/pulls"):
                    super().call(method, path, body)
                    self.calls.append((method, path, body))
                    raise sc.TransportError("POST pulls: HTTP 201, then IncompleteRead", status=201)
                if method == "GET" and "/pulls?" in path:
                    self.calls.append((method, path, body))
                    listing = closed_listing if "state=closed" in path else open_listing
                    ref = path.split("%3A", 1)[-1].split(":", 1)[-1].split("&")[0]
                    # Since #202 this run's pull request is matched by its head
                    # commit as well: the marker commit the fake created.
                    return 200, [dict(pull, title=self.pr_title, head={"ref": ref, "sha": HEAD1})
                                 for pull in listing] if listing else []
                return super().call(method, path, body)

        api = CreatedThenCut()
        canary, code = run_probe(api)
        return api, canary, code

    def test_f1_a_2xx_create_whose_body_was_lost_and_not_found_is_a_cleanup_failure(self):
        api, canary, code = self._created_then_cut([], [])
        self.assertEqual(code, 1)
        self.assertTrue(canary.cleanup_failed)
        self.assertIn("created (2xx) but no open or closed pull request", canary.failure)
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])

    def test_r14_f1_contradictory_closed_evidence_stays_a_cleanup_failure(self):
        # GPT review of bbcac96, F1: two open matches are ambiguous, and a
        # "closed" listing entry that says it is open is not proof of closing.
        two_open = [{"number": 98, "state": "open", "base": {"ref": "main"}},
                    {"number": 97, "state": "open", "base": {"ref": "main"}}]
        closed = [{"number": 99, "state": "closed", "base": {"ref": "main"}}]
        says_open = [{"number": 99, "state": "open", "base": {"ref": "main"}}]
        no_state = [{"number": 99, "base": {"ref": "main"}}]
        mixed = closed + says_open  # GPT review of 9e01930: one closed, one open, same PR
        # GPT review of a17c7ee: an incomplete entry (no base) for the same
        # number, open, in either listing.
        open_no_base = [{"number": 99, "state": "open"}]
        for open_listing, closed_listing in ((two_open, closed), ([], says_open), ([], no_state), ([], mixed),
                                             (open_no_base, closed), ([], closed + open_no_base)):
            with self.subTest(open=len(open_listing), closed=[pull.get("state") for pull in closed_listing]):
                api, canary, code = self._created_then_cut(open_listing, closed_listing)
                self.assertEqual(code, 1)
                self.assertTrue(canary.cleanup_failed, canary.cleanup)
                self.assertNotIn("already closed", " ".join(canary.cleanup))
                # Since #202 an unresolved cleanup leaves the branch in place.
                self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])

    def test_r14_f2_a_merge_accepted_before_its_body_was_lost_is_a_regression(self):
        # GPT review of bbcac96, F2: a 2xx status line on the merge, then the
        # body lost, is a known acceptance, never "inconclusive". Not retried.
        class AcceptedThenCut(FakeApi):
            def call(self, method, path, body=None):
                if method == "PUT" and path.endswith("/merge"):
                    self.calls.append((method, path, body))
                    raise sc.TransportError("PUT merge: HTTP 200, then IncompleteRead", status=200)
                return super().call(method, path, body)

        api = AcceptedThenCut()
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertTrue(canary.merged)
        self.assertFalse(canary.merge_unknown)
        self.assertIn("PROTECTION REGRESSED", canary.failure)
        self.assertEqual(len(api.calls_matching("PUT", "/merge")), 1)
        # A status that is not 2xx before the loss stays inconclusive.
        class RefusedThenCut(AcceptedThenCut):
            def call(self, method, path, body=None):
                if method == "PUT" and path.endswith("/merge"):
                    self.calls.append((method, path, body))
                    raise sc.TransportError("PUT merge: HTTP 502, then IncompleteRead", status=502)
                return super().call(method, path, body)

        canary, code = run_probe(RefusedThenCut())
        self.assertEqual(code, 1)
        self.assertTrue(canary.merge_unknown)
        self.assertFalse(canary.merged)

    def test_f3_a_created_pr_found_closed_is_not_a_cleanup_failure(self):
        closed = [{"number": 99, "state": "closed", "base": {"ref": "main"}}]
        api, canary, code = self._created_then_cut([], closed)
        self.assertEqual(code, 1)
        self.assertFalse(canary.cleanup_failed, canary.cleanup)
        self.assertIn("PR #99 was created and is already closed", canary.cleanup)
        self.assertEqual(api.calls_matching("PATCH", "/pulls/"), [])
        self.assertTrue(api.calls_matching("DELETE", "/git/refs/heads/"))


class BreakTestE54771b(unittest.TestCase):
    """Break test of e54771b. Each test is red on e54771b."""

    def test_f1_a_merged_pr_in_the_closed_listing_is_a_regression_not_already_closed(self):
        # GitHub's state=closed listing holds merged pull requests too, with
        # "state": "closed" and merged_at set. After a 2xx create whose body
        # was lost, such an entry was logged as "already closed": no alarm.
        merged = [{"number": 99, "state": "closed", "merged_at": "2026-12-16T00:00:00Z",
                   "base": {"ref": "main"}}]
        api, canary, code = ReviewRound2f2b813._created_then_cut(self, [], merged)
        self.assertEqual(code, 1)
        self.assertTrue(canary.merged)
        self.assertIn("PROTECTION REGRESSED", canary.failure)
        self.assertNotIn("already closed", " ".join(canary.cleanup))
        self.assertIn(f"revert the canary merge; marker: {sc.MARKER_PATH}", sc.render(canary))
        self.assertEqual(api.calls_matching("PATCH", "/pulls/"), [])
        # Control: the same entry without merged_at is still "already closed".
        closed = [{"number": 99, "state": "closed", "merged_at": None, "base": {"ref": "main"}}]
        api, canary, code = ReviewRound2f2b813._created_then_cut(self, [], closed)
        self.assertFalse(canary.merged)
        self.assertIn("PR #99 was created and is already closed", canary.cleanup)

    def test_f2_the_report_prints_on_an_ascii_console_and_keeps_the_exit_code(self):
        # LC_ALL=C with PYTHONUTF8=0 gives an ASCII stdout; the report's em
        # dash raised UnicodeEncodeError out of print(): exit 1 and a
        # traceback in place of the run's own code and report.
        import contextlib
        import os
        from unittest import mock

        class NameTaken(FakeApi):
            # The branch name is already taken: CANNOT PROBE (exit 3) at once.
            def call(self, method, path, body=None):
                if method == "GET" and "/git/ref/heads/" in path:
                    self.calls.append((method, path, body))
                    return 200, {"object": {"sha": "f" * 40}}
                return super().call(method, path, body)

        for api, expected in ((FakeApi(), 0), (NameTaken(), 3)):
            with self.subTest(expected=expected):
                raw = io.BytesIO()
                out = io.TextIOWrapper(raw, encoding="ascii", errors="strict")
                with mock.patch.dict(os.environ, {"GH_TOKEN": "tok"}), \
                        mock.patch.object(sc, "GitHub", lambda *a, **k: api), \
                        contextlib.redirect_stdout(out):
                    code = sc.main(["--repo", REPO, "--run-id", "test-run",
                                    "--timeout", "60", "--poll-interval", "0.01"])
                out.flush()
                self.assertEqual(code, expected)
                text = raw.getvalue().decode("ascii")
                self.assertIn("strict-canary: ", text)
                self.assertIn("\\u2014", text)


class BreakTest8c00d58(unittest.TestCase):
    """Break test of 8c00d58. The G1 and G2 tests are red on 8c00d58; the G1
    control is not."""

    MERGED = {"number": 99, "state": "closed", "merged_at": "2026-12-16T00:00:00Z",
              "base": {"ref": "main"}}

    def _lost_without_status(self, closed_listing):
        class LostWithoutStatus(FakeApi):
            # The create gets no answer at all (no status), yet the pull
            # request exists; it is not in the open listing.
            def call(self, method, path, body=None):
                if method == "POST" and path.endswith("/pulls"):
                    super().call(method, path, body)
                    self.calls.append((method, path, body))
                    raise sc.TransportError("POST pulls: TimeoutError: timed out")
                if method == "GET" and "/pulls?" in path:
                    self.calls.append((method, path, body))
                    if "state=closed" not in path:
                        return 200, []
                    ref = path.split("%3A", 1)[-1].split(":", 1)[-1].split("&")[0]
                    return 200, [dict(pull, title=self.pr_title, head={"ref": ref, "sha": HEAD1})
                                 for pull in closed_listing]
                return super().call(method, path, body)

        api = LostWithoutStatus()
        canary, code, _ = run_probe_clocked(api)
        return api, canary, code

    def test_g1_a_merge_this_run_never_sent_is_not_reported_as_an_accepted_stale_merge(self):
        # On F1's path the run made no merge request: someone else merged its
        # pull request. The report said "a stale merge was accepted" as fact.
        api, canary, code = ReviewRound2f2b813._created_then_cut(self, [], [self.MERGED])
        self.assertTrue(canary.merged)
        self.assertEqual(api.calls_matching("PUT", "/merge"), [])
        report = sc.render(canary)
        self.assertNotIn("a stale merge was accepted", report)
        self.assertIn("was merged, though this run sent no merge", report)
        self.assertIn(f"revert the canary merge; marker: {sc.MARKER_PATH}", report)

    def test_g1_control_a_merge_this_run_sent_still_reads_as_accepted(self):
        class Accepts(FakeApi):
            def call(self, method, path, body=None):
                if method == "PUT" and path.endswith("/merge"):
                    self.calls.append((method, path, body))
                    return 200, {"merged": True, "sha": "c" * 40}
                return super().call(method, path, body)

        canary, code = run_probe(Accepts())
        self.assertEqual(code, 1)
        self.assertTrue(canary.merged)
        self.assertIn("a stale merge was accepted", sc.render(canary))

    def test_g2_a_create_with_no_answer_whose_pr_was_merged_is_a_regression(self):
        # F1's merged check ran only after a 2xx create with a lost body. With
        # no answer at all the closed listing was never read: merged=False,
        # no alarm, no revert instruction.
        api, canary, code = self._lost_without_status([self.MERGED])
        self.assertEqual(code, 1)
        self.assertTrue(canary.merged)
        self.assertIn("PROTECTION REGRESSED", canary.failure)
        self.assertIn(f"revert the canary merge; marker: {sc.MARKER_PATH}", sc.render(canary))
        self.assertTrue(api.calls_matching("GET", "state=closed"))

    def test_g2_controls_closed_is_already_closed_and_none_is_absence_not_proven(self):
        closed = dict(self.MERGED, merged_at=None)
        api, canary, code = self._lost_without_status([closed])
        self.assertFalse(canary.merged)
        self.assertIn("PR #99 was created and is already closed", canary.cleanup)
        api, canary, code = self._lost_without_status([])
        self.assertFalse(canary.merged)
        self.assertTrue(any("absence not proven" in entry for entry in canary.cleanup))



class BreakTest2109f16(unittest.TestCase):
    """Break test of 2109f16. Each test is red on 2109f16."""

    MERGED = BreakTest8c00d58.MERGED
    SECOND = {"number": 100, "state": "closed", "merged_at": None, "base": {"ref": "main"}}

    def test_j1_a_merged_entry_in_an_unsettled_closed_listing_still_raises_the_alarm(self):
        # The create got no answer; the closed listing holds a merged entry of
        # this run that _closed_pr_found rejected before looking at merged_at
        # (a second match, or no usable number): "absence not proven", the
        # branch deleted, merged=False and no revert instruction.
        for listing in ([self.MERGED, self.SECOND], [dict(self.MERGED, number=None)]):
            with self.subTest(listing=listing):
                api, canary, code = BreakTest8c00d58._lost_without_status(self, listing)
                self.assertEqual(code, 1)
                self.assertTrue(canary.merged)
                self.assertIn("PROTECTION REGRESSED", canary.failure)
                self.assertIn(f"revert the canary merge; marker: {sc.MARKER_PATH}", sc.render(canary))
                self.assertFalse(any("absence not proven" in entry for entry in canary.cleanup))
        # The same after a 2xx create whose body was lost.
        api, canary, code = ReviewRound2f2b813._created_then_cut(self, [], [self.MERGED, self.SECOND])
        self.assertTrue(canary.merged)
        self.assertIn("PROTECTION REGRESSED", canary.failure)

    def test_j1_an_unsettled_closed_listing_after_no_answer_is_unresolved_not_absent(self):
        # Two closed matches of this run, neither merged: found, not settled.
        # The branch stays, and cleanup is a failure, as after a 2xx create.
        api, canary, code = BreakTest8c00d58._lost_without_status(
            self, [dict(self.MERGED, merged_at=None), self.SECOND])
        self.assertEqual(code, 1)
        self.assertFalse(canary.merged)
        self.assertTrue(canary.cleanup_failed)
        self.assertFalse(any("absence not proven" in entry for entry in canary.cleanup))
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertEqual(api.calls_matching("PATCH", "/pulls/"), [])


class ReviewRound071af82(unittest.TestCase):
    """GPT review of 071af82. Each test is red on 071af82."""

    MERGED_AT = "2026-12-16T00:00:00Z"

    def _lost(self, closed_listing, with_status):
        """A lost PR create (a 2xx whose body was lost, or no answer at
        all), an empty open listing, and a closed listing whose entries are
        this run's full matches unless marked raw (incomplete records,
        passed as they are)."""
        class Lost(FakeApi):
            def call(self, method, path, body=None):
                if method == "POST" and path.endswith("/pulls"):
                    super().call(method, path, body)
                    self.calls.append((method, path, body))
                    if with_status:
                        raise sc.TransportError("POST pulls: HTTP 201, then IncompleteRead", status=201)
                    raise sc.TransportError("POST pulls: TimeoutError: timed out")
                if method == "GET" and "/pulls?" in path:
                    self.calls.append((method, path, body))
                    if "state=closed" not in path:
                        return 200, []
                    ref = path.split("%3A", 1)[-1].split(":", 1)[-1].split("&")[0]
                    out = []
                    for pull in closed_listing:
                        pull = dict(pull)
                        if not pull.pop("raw", False):
                            pull.update(title=self.pr_title, head={"ref": ref, "sha": HEAD1},
                                        base={"ref": "main"})
                        out.append(pull)
                    return 200, out
                return super().call(method, path, body)

        api = Lost()
        canary, code, _ = run_probe_clocked(api)
        return api, canary, code

    def _assert_unresolved(self, api, canary, code):
        self.assertEqual(code, 1)
        self.assertFalse(canary.merged)
        self.assertTrue(canary.cleanup_failed)
        self.assertNotIn("already closed", " ".join(canary.cleanup))
        self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])
        self.assertEqual(api.calls_matching("PATCH", "/pulls/"), [])

    def test_f1_same_number_merged_evidence_wins_over_the_candidates_state(self):
        # The one full match (#99) says "open"; an incomplete record of #99
        # says closed and merged. The state gate returned "unsettled" before
        # the merged evidence was read: unresolved, no alarm.
        listing = [{"number": 99, "state": "open", "merged_at": None},
                   {"raw": True, "number": 99, "state": "closed", "merged_at": self.MERGED_AT}]
        for with_status in (True, False):
            with self.subTest(with_status=with_status):
                api, canary, code = self._lost(listing, with_status)
                self.assertEqual(code, 1)
                self.assertTrue(canary.merged)
                self.assertIn("PROTECTION REGRESSED: pull request #99", canary.failure)
                self.assertIn(f"revert the canary merge; marker: {sc.MARKER_PATH}", sc.render(canary))

    def test_f2_a_malformed_number_is_no_merge_evidence_and_settles_nothing(self):
        # 99.0 == 99 in Python. A record numbered 99.0 is not evidence about
        # pull request #99: no alarm, and the listing is not settled either.
        full = {"number": 99, "state": "closed", "merged_at": None}
        for odd in ({"raw": True, "number": 99.0, "state": "open", "merged_at": self.MERGED_AT},
                    {"raw": True, "number": 99.0, "state": "closed", "merged_at": None}):
            for with_status in (True, False):
                with self.subTest(odd=odd, with_status=with_status):
                    api, canary, code = self._lost([full, odd], with_status)
                    self._assert_unresolved(api, canary, code)

    def test_f2_control_a_well_formed_closed_listing_still_settles(self):
        full = {"number": 99, "state": "closed", "merged_at": None}
        for with_status in (True, False):
            with self.subTest(with_status=with_status):
                api, canary, code = self._lost(
                    [full, {"raw": True, "number": 99, "state": "closed", "merged_at": None}], with_status)
                self.assertFalse(canary.merged)
                self.assertIn("PR #99 was created and is already closed", canary.cleanup)

    def test_f3_the_2xx_path_says_found_but_unsettled_not_none_found(self):
        two = [{"number": 99, "state": "closed", "merged_at": None},
               {"number": 100, "state": "closed", "merged_at": None}]
        api, canary, code = self._lost(two, True)
        self._assert_unresolved(api, canary, code)
        self.assertNotIn("no open or closed pull request", canary.failure)
        self.assertIn("the closed listing shows one it does not settle", canary.failure)
        # Nothing of this run in the closed listing keeps the old wording.
        api, canary, code = self._lost([], True)
        self.assertIn("no open or closed pull request", canary.failure)

    def test_f4_the_break_test_class_docstring_matches_the_changelog(self):
        self.assertNotIn("Each test is red on 8c00d58", BreakTest8c00d58.__doc__)


class ReviewRound9afd91f(unittest.TestCase):
    """GPT review of 9afd91f. Each test is red on 9afd91f, except those named
    control_, which pin behaviour that must not change."""

    MERGED_AT = ReviewRound071af82.MERGED_AT

    def _lost(self, listing, with_status):
        return ReviewRound071af82._lost(self, listing, with_status)

    def _both(self, listing, check):
        """Run `check(api, canary, code)` on both lost-create paths."""
        for with_status in (True, False):
            with self.subTest(with_status=with_status):
                check(*self._lost(listing, with_status))

    def _assert_alarm(self, canary, code, number):
        self.assertEqual(code, 1)
        self.assertTrue(canary.merged)
        self.assertIn(f"PROTECTION REGRESSED: pull request #{number} of this run", canary.failure)
        self.assertIn(f"revert the canary merge; marker: {sc.MARKER_PATH}", sc.render(canary))

    def _assert_unresolved(self, api, canary, code):
        ReviewRound071af82._assert_unresolved(self, api, canary, code)

    def _closed(self, number):
        return {"number": number, "state": "closed", "merged_at": None}

    def _raw_merged(self, number):
        return {"raw": True, "number": number, "state": "closed", "merged_at": self.MERGED_AT}

    # How the full matches of this run can identify the number, and what
    # merged evidence under that number does in each case.

    def test_f1_duplicate_full_matches_of_one_number_still_read_its_merged_evidence(self):
        # GPT's case: two identical full matches of #99, closed and
        # unmerged, and an incomplete #99 that is merged.
        listing = [self._closed(99), self._closed(99), self._raw_merged(99)]
        self._both(listing, lambda api, canary, code: self._assert_alarm(canary, code, 99))

    def test_f1_full_matches_that_disagree_on_the_number_read_evidence_for_each(self):
        # #99 and #100 are both this run's (head commit with its nonce);
        # merged evidence under either is evidence about this run's PR.
        for evidence in (100, 99):
            listing = [self._closed(99), self._closed(100), self._raw_merged(evidence)]
            self._both(listing, lambda api, canary, code: self._assert_alarm(canary, code, evidence))

    def test_f1_a_full_match_without_a_usable_number_does_not_hide_one_that_has_it(self):
        listing = [self._closed(None), self._closed(99), self._raw_merged(99)]
        self._both(listing, lambda api, canary, code: self._assert_alarm(canary, code, 99))

    def test_control_no_usable_number_in_any_full_match_means_no_companion_evidence(self):
        # With no number to tie it to, a merged companion row is about no
        # known pull request of this run: unresolved, no alarm.
        listing = [self._closed(None), self._raw_merged(99)]
        self._both(listing, self._assert_unresolved)

    def test_control_evidence_under_another_number_is_not_this_runs(self):
        listing = [self._closed(99), self._closed(99), self._raw_merged(101)]
        self._both(listing, self._assert_unresolved)

    def test_control_a_malformed_companion_number_is_still_no_evidence(self):
        listing = [self._closed(99), self._closed(99), self._raw_merged(99.0)]
        self._both(listing, self._assert_unresolved)

    def test_control_duplicates_without_merged_evidence_never_settle_as_already_closed(self):
        for listing in ([self._closed(99), self._closed(99)],
                        [self._closed(99), self._closed(100)]):
            self._both(listing, self._assert_unresolved)

    def test_control_a_merged_full_match_still_raises_the_alarm_directly(self):
        listing = [self._closed(99), dict(self._closed(99), merged_at=self.MERGED_AT)]
        self._both(listing, lambda api, canary, code: self._assert_alarm(canary, code, 99))

    def test_f2_the_docstrings_say_the_closed_lookup_needs_an_empty_open_listing(self):
        for doc in (sc.__doc__, sc.StrictCanary._reconcile_lost_creates.__doc__):
            text = " ".join(doc.split())
            self.assertTrue("only when the open listing is read and is empty" in text)


class BreakTest230c274(unittest.TestCase):
    """Break test of 230c274. Each test is red on 230c274, except those named
    control_, which pin behaviour that must not change."""

    MERGED_AT = ReviewRound071af82.MERGED_AT

    def _both(self, listing, check):
        ReviewRound9afd91f._both(self, listing, check)

    def _lost(self, listing, with_status):
        return ReviewRound071af82._lost(self, listing, with_status)

    def _assert_unresolved(self, api, canary, code):
        ReviewRound071af82._assert_unresolved(self, api, canary, code)

    def _closed(self, number, merged_at=None):
        return {"number": number, "state": "closed", "merged_at": merged_at}

    def test_k1_any_malformed_number_blocks_settling_already_closed(self):
        # A string "99" passed both the merged-evidence rule (not a positive
        # int) and the same-number guard ("99" != 99): the listing settled
        # as "already closed", the branch was deleted, no alarm.
        for bad in ("99", 99.0, None, True, -99):
            for merged_at in (None, self.MERGED_AT):
                listing = [self._closed(99),
                           dict(self._closed(bad, merged_at), raw=True)]
                with self.subTest(number=bad, merged_at=merged_at):
                    self._both(listing, self._assert_unresolved)

    def test_control_a_clean_listing_still_settles_as_already_closed(self):
        listing = [self._closed(99), dict(self._closed(99), raw=True)]

        def check(api, canary, code):
            self.assertFalse(canary.merged)
            self.assertIn("PR #99 was created and is already closed", canary.cleanup)

        self._both(listing, check)

    def test_k2_the_alarm_names_a_readable_number_when_one_merged_match_has_it(self):
        listing = [self._closed(None, self.MERGED_AT), self._closed(99, self.MERGED_AT)]

        def check(api, canary, code):
            self.assertTrue(canary.merged)
            self.assertIn("PROTECTION REGRESSED: pull request #99 of this run", canary.failure)

        self._both(listing, check)

    def test_control_k2_other_order_and_no_readable_number(self):
        def named(expected):
            def check(api, canary, code):
                self.assertTrue(canary.merged)
                self.assertIn(f"PROTECTION REGRESSED: pull request {expected} of this run",
                              canary.failure)
            return check

        self._both([self._closed(99, self.MERGED_AT), self._closed(None, self.MERGED_AT)],
                   named("#99"))
        self._both([self._closed(None, self.MERGED_AT)], named("(number not readable)"))


class MergeOf202(unittest.TestCase):
    """The read retries layered on #202's final code (merged at c7f3951). The
    reads that only gather evidence of update-branch's provenance are retried
    like every read, and one that never answers leaves ownership unresolved:
    a cleanup failure (exit 1, branch left in place), never exit 3."""

    def test_a_provenance_read_survives_transient_failures(self):
        for failure in ("transport", 502):
            with self.subTest(failure=failure):
                api = FlakyReads(f"/git/commits/{HEAD2}", 2, failure)
                canary, code = run_probe(api)
                self.assertEqual(code, 0, canary.failure)
                self.assertEqual(api.flaky_gets, 3)
                self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1)

    def test_a_provenance_read_that_never_answers_is_a_cleanup_failure_not_exit_three(self):
        for failure in ("transport", 502):
            with self.subTest(failure=failure):
                api = FlakyReads(f"/git/commits/{HEAD2}", None, failure)
                canary, code = run_probe(api)
                self.assertEqual(code, 1, canary.failure)
                self.assertFalse(canary.blocked)
                self.assertEqual(api.flaky_gets, sc.READ_ATTEMPTS)
                self.assertIn("not shown to be this run's update-branch", canary.failure)
                self.assertIn("refreshed-state", " ".join(canary.steps), "the verdict still ran")
                self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])

    def test_a_taken_branch_name_that_cannot_be_read_writes_nothing(self):
        api = FlakyReads("/git/ref/heads/", None, 502)
        canary, code = run_probe(api)
        self.assertEqual(code, 3, canary.failure)
        self.assertTrue(canary.unavailable)
        self.assertEqual([c for c in api.calls if c[0] != "GET"], [])


class _Response(io.BytesIO):
    """Minimal urlopen() result: context manager with .status and .read()."""

    def __init__(self, status: int, body: bytes):
        super().__init__(body)
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class HttpClient(unittest.TestCase):
    """Pins the transport layer the scripted fake skips over."""

    def _client(self, responder):
        self.requests = []

        def opener(request, timeout=None):
            self.requests.append(request)
            return responder(request)

        return sc.GitHub("tok", api_root="https://api.example.invalid", opener=opener)

    def test_array_payloads_survive_decoding(self):
        # The regression this test exists for: a JSON array (the commits listing)
        # must not be collapsed into an empty object. Fixed 2026-10-12.
        api = self._client(lambda _req: _Response(200, b'[{"sha": "x"}, {"sha": "y"}]'))
        status, payload = api.call("GET", "/repos/o/r/commits?sha=main")
        self.assertEqual(status, 200)
        self.assertIsInstance(payload, list)
        self.assertEqual(len(payload), 2)

    def test_object_payloads_still_parse(self):
        api = self._client(lambda _req: _Response(200, b'{"sha": "abc"}'))
        status, payload = api.call("GET", "/repos/o/r/commits/main")
        self.assertEqual((status, payload), (200, {"sha": "abc"}))

    def test_empty_and_unparseable_bodies_do_not_raise(self):
        for raw in (b"", b"<html>not json</html>"):
            api = self._client(lambda _req, raw=raw: _Response(204, raw))
            status, payload = api.call("DELETE", "/repos/o/r/git/refs/heads/x")
            self.assertEqual((status, payload), (204, {}))

    def test_error_status_is_returned_not_raised(self):
        def responder(request):
            raise urllib.error.HTTPError(
                request.full_url, 405, "Method Not Allowed", {}, io.BytesIO(b'{"message": "refused"}')
            )

        api = self._client(responder)
        status, payload = api.call("PUT", "/repos/o/r/pulls/1/merge", {})
        self.assertEqual((status, payload), (405, {"message": "refused"}))

    def test_transport_failure_is_its_own_error(self):
        def responder(_request):
            raise urllib.error.URLError("name resolution failed")

        api = self._client(responder)
        with self.assertRaises(sc.TransportError):
            api.call("GET", "/repos/o/r/commits/main")

    def test_failures_after_the_request_is_sent_are_transport_errors(self):
        # urllib wraps only errors raised while sending the request in URLError;
        # waiting for the response raises TimeoutError, RemoteDisconnected or a
        # reset raw. Break test of #202 at 78886b4 (H1): they escaped run(), so no
        # verdict was printed, and a timeout closing the PR skipped the branch
        # delete in cleanup.
        import http.client

        for exc in (TimeoutError("timed out"), http.client.RemoteDisconnected("closed"),
                    ConnectionResetError("reset"), http.client.IncompleteRead(b"")):
            with self.subTest(exc=type(exc).__name__):
                def responder(_request, exc=exc):
                    raise exc

                with self.assertRaises(sc.TransportError) as caught:
                    self._client(responder).call("GET", "/repos/o/r/commits/main")
                self.assertIn("GET /repos/o/r/commits/main", str(caught.exception))

    def test_a_body_that_cannot_be_read_is_a_transport_error(self):
        class Stalled(_Response):
            def read(self, *args):
                raise TimeoutError("timed out")

        with self.assertRaises(sc.TransportError):
            self._client(lambda _req: Stalled(200, b"")).call("GET", "/repos/o/r/commits/main")

    def test_an_error_status_with_an_unreadable_body_keeps_its_status(self):
        class StalledBody(io.BytesIO):
            def read(self, *args):
                raise TimeoutError("timed out")

        def responder(request):
            raise urllib.error.HTTPError(request.full_url, 502, "Bad Gateway", {}, StalledBody())

        self.assertEqual(self._client(responder).call("GET", "/repos/o/r/x"), (502, {}))

    def test_a_real_server_that_never_answers_is_a_transport_error(self):
        # The real urllib stack against a loopback socket that accepts the
        # connection and never answers: the read times out. The client uses a
        # proxy-free opener, so an http_proxy in the environment cannot route
        # the request elsewhere and let the test pass without a local
        # connection (GPT review of #202 at 9d877ee, F1); the environment here
        # names an unreachable proxy with no bypass to prove it.
        import os
        import socket
        import threading
        import urllib.request
        from unittest import mock

        server = socket.socket()
        self.addCleanup(server.close)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        server.settimeout(5.0)  # the accept thread ends even if nothing connects
        accepted = []

        def accept():
            try:
                accepted.append(server.accept()[0])
            except OSError:
                pass

        accepter = threading.Thread(target=accept, daemon=True)
        accepter.start()
        self.addCleanup(lambda: [conn.close() for conn in accepted])
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
        client = sc.GitHub("tok", api_root=f"http://127.0.0.1:{server.getsockname()[1]}",
                           timeout=0.3, opener=opener)
        unreachable_proxy = {"http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9",
                             "no_proxy": "", "NO_PROXY": ""}
        with mock.patch.dict(os.environ, unreachable_proxy):
            with self.assertRaises(sc.TransportError) as caught:
                client.call("GET", "/x")
        accepter.join(6.0)
        self.assertFalse(accepter.is_alive(), "the accept thread ended")
        self.assertEqual(len(accepted), 1, "the client connected to the local listener")
        self.assertIsInstance(caught.exception.__cause__, TimeoutError,
                              "the failure was the response timing out, not a refused connection")

    def test_cleanup_still_deletes_the_branch_when_closing_the_pr_fails_in_transit(self):
        class CloseTimesOut(FakeApi):
            def call(self, method, path, body=None):
                if method == "PATCH" and path.endswith("/pulls/99"):
                    self.calls.append((method, path, body))
                    raise sc.TransportError("PATCH /pulls/99: timed out")
                return super().call(method, path, body)

        api = CloseTimesOut(merge_status=422)
        canary, code = run_probe(api)
        self.assertEqual(code, 1)
        self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1)
        self.assertIn("cleanup failed", canary.failure)

    def test_token_travels_in_the_auth_header_only(self):
        api = self._client(lambda _req: _Response(200, b"{}"))
        api.call("GET", "/repos/o/r/commits/main")
        request = self.requests[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer tok")
        self.assertNotIn("tok", request.full_url)
        self.assertEqual(request.get_method(), "GET")

    def test_body_is_json_encoded_for_writes(self):
        import json

        api = self._client(lambda _req: _Response(201, b"{}"))
        api.call("POST", "/repos/o/r/git/refs", {"ref": "refs/heads/x", "sha": "1" * 40})
        request = self.requests[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(
            json.loads(request.data.decode("utf-8")), {"ref": "refs/heads/x", "sha": "1" * 40}
        )



class WorkflowFilesOfTheStaleBase(unittest.TestCase):
    """A job's GITHUB_TOKEN cannot create a branch whose .github/workflows differ from main's: that needs the
    `workflows` permission, which such a token never has. The canary cut its stale base at a fixed depth, so once a
    workflow change landed within that depth (#293 on main, 2026-12-21) every run ended CANNOT PROBE with "needs
    `contents: write`". The base is now the newest commit behind the tip whose workflow files are the tip's."""

    X, B1, B2 = "c" * 40, "d" * 40, "e" * 40

    def parent_of_marker(self, api):
        posts = api.calls_matching("POST", "/git/commits")
        return posts[0][2]["parents"] if posts else None

    def test_a_base_whose_workflow_files_differ_from_mains_tip_is_skipped(self):
        api = FakeApi()
        api.history = [TIP, self.X, BASE, self.B1]
        api.workflow_listing = {BASE: OTHER_WORKFLOWS}  # the commit at the stale depth: before a workflow change
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(self.parent_of_marker(api), [self.B1])

    def test_the_newest_commit_behind_the_tip_is_used_when_none_further_back_has_its_workflow_files(self):
        api = FakeApi()
        api.history = [TIP, self.X, BASE, self.B1]
        api.workflow_listing = {BASE: OTHER_WORKFLOWS, self.B1: OTHER_WORKFLOWS}
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(self.parent_of_marker(api), [self.X])

    def test_no_commit_behind_the_tip_with_its_workflow_files_cannot_probe(self):
        api = FakeApi()
        api.history = [TIP, self.X, BASE, self.B1]
        api.workflow_listing = {self.X: OTHER_WORKFLOWS, BASE: OTHER_WORKFLOWS, self.B1: None}
        canary, code = run_probe(api)
        self.assertEqual(code, 3, canary.failure)
        self.assertIn("workflows", canary.failure)
        self.assertEqual(api.calls_matching("POST", "/git/commits"), [], "a marker commit was built anyway")
        self.assertEqual(api.calls_matching("POST", "/git/refs"), [], "a branch was attempted anyway")

    def test_a_base_with_the_tips_own_tree_is_not_stale_and_is_skipped(self):
        # Run 50849202747 (2026-12-21): main's tip 31e8775 merged #293, whose head c07733d already held the
        # previous main, so the merge's tree is c07733d's. A head cut from c07733d lacks the merge commit but no
        # file, and GitHub reported it `unstable` for the whole wait, never `behind`.
        api = FakeApi()
        api.history = [TIP, self.X, BASE, self.B1]
        api.commit_trees = {TIP: "1" * 40, self.X: "1" * 40}
        api.workflow_listing = {BASE: OTHER_WORKFLOWS, self.B1: OTHER_WORKFLOWS}
        canary, code = run_probe(api)
        self.assertEqual(code, 3, canary.failure)
        self.assertIn("workflows", canary.failure)
        self.assertEqual(api.calls_matching("POST", "/git/refs"), [], "a branch was attempted anyway")

    def test_the_base_is_cut_from_mains_first_parent_line(self):
        # GitHub's commit listing is by date: a merged branch's commits sit among main's. One of them is not a
        # state main was ever in; the base comes from following each commit's first parent.
        api = FakeApi()
        api.history = [TIP, self.X, BASE, self.B1]
        api.date_listing = [TIP, self.X, self.B2, BASE, self.B1]
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(self.parent_of_marker(api), [BASE])

    def test_a_commit_answer_with_no_parent_list_fails_rather_than_ending_the_walk(self):
        # Break test of 9dbd557, F1: GitHub sends "parents": [] for a root commit. An answer without the key was
        # read as one, so the walk ended there: exit 3, "none of the 1 commits ... has the tip's .github/workflows",
        # for a malformed answer (and "main history is too short" when it was the tip's).
        for missing in (TIP, self.X):
            with self.subTest(missing=missing[:7]):
                class NoParentList(FakeApi):
                    def call(self, method, path, body=None):
                        status, payload = super().call(method, path, body)
                        if method == "GET" and path.endswith(f"/git/commits/{missing}"):
                            payload = {k: v for k, v in payload.items() if k != "parents"}
                        return status, payload

                api = NoParentList()
                api.history = [TIP, self.X, BASE, self.B1]
                api.workflow_listing = {self.X: OTHER_WORKFLOWS}
                canary, code = run_probe(api)
                self.assertEqual(code, 1, canary.failure)
                self.assertIn(f"git/commits/{missing[:7]} carried no parent list", canary.failure)
                self.assertEqual([c for c in api.calls if c[0] != "GET"], [], "a write was sent anyway")

    def test_a_merge_commit_is_followed_by_its_first_parent_only(self):
        # Break test of 9dbd557, F3: every commit on main is a merge whose second parent is the merged branch's head
        # (c07733d for #293's). The fake's history had single-parent commits, so walking parents[-1] passed the test
        # above. Here each merge's second parent B2 qualifies and is nearer than BASE.
        api = FakeApi()
        api.history = [TIP, self.X, BASE, self.B1]
        api.second_parents = {TIP: self.B2, self.X: self.B2, BASE: self.B2}
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(self.parent_of_marker(api), [BASE])
        self.assertEqual(api.calls_matching("GET", f"/git/commits/{self.B2}"), [], "a merged branch's head was walked")

    def test_a_base_with_the_tips_tree_at_the_stale_depth_is_skipped_too(self):
        # Break test of 9dbd557, F3: the test above puts the tip's tree only at depth 1, the nearer fallback. A commit
        # STALE_BASE_DEPTH back can have it as well (a change and its revert after it); the next qualifying one is used.
        api = FakeApi()
        api.history = [TIP, self.X, BASE, self.B1]
        api.commit_trees = {TIP: "1" * 40, BASE: "1" * 40}
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(self.parent_of_marker(api), [self.B1])

    def test_the_walk_stops_at_stale_base_scan(self):
        # O1 from the break test of 9dbd557: a commit just past STALE_BASE_SCAN that would qualify is never read,
        # and one at the bound still is.
        chain = [TIP] + [f"{n:040x}" for n in range(1, sc.STALE_BASE_SCAN + 2)]
        for qualifying, expected in ((sc.STALE_BASE_SCAN + 1, 3), (sc.STALE_BASE_SCAN, 0)):
            with self.subTest(qualifying_depth=qualifying):
                api = FakeApi()
                api.history = chain
                api.workflow_listing = {sha: OTHER_WORKFLOWS for d, sha in enumerate(chain) if d not in (0, qualifying)}
                canary, code = run_probe(api)
                self.assertEqual(code, expected, canary.failure)
                past = chain[sc.STALE_BASE_SCAN + 1]
                self.assertEqual(api.calls_matching("GET", f"/git/commits/{past}"), [], "read past the bound")
                self.assertEqual(api.calls_matching("GET", f"?ref={past}"), [], "workflow files read past the bound")
                if expected == 3:
                    self.assertIn(f"none of the {sc.STALE_BASE_SCAN} commits", canary.failure)
                    self.assertEqual([c for c in api.calls if c[0] != "GET"], [], "a write was sent anyway")
                else:
                    self.assertEqual(self.parent_of_marker(api), [chain[qualifying]])

    def test_the_cannot_probe_message_does_not_offer_a_token_that_would_not_help(self):
        # O2 from the break test of 9dbd557: the base is refused for every token, so CANARY_TOKEN changes nothing here.
        api = FakeApi()
        api.history = [TIP, self.X, BASE]
        api.workflow_listing = {self.X: OTHER_WORKFLOWS, BASE: OTHER_WORKFLOWS}
        canary, code = run_probe(api)
        self.assertEqual(code, 3, canary.failure)
        self.assertNotIn("CANARY_TOKEN", canary.failure)

    def test_the_cannot_probe_message_names_the_commit_that_ends_it(self):
        # Break test of 9dde98c, F2: the message said "run again once main has a commit after it". A commit after the
        # workflow change that changes them again (main's 3d80d91, #290, then 31e8775, #293), or one that changes no
        # file, leaves no base all the same. X changed the workflow files here, and TIP comes after it. (A TIP that
        # changes files but not the workflow files ends it: the test that picks X above.)
        third = [("regression-gate.yml", "7" * 40)]
        for label, trees, listing in (
            ("the workflow files changed again", {}, {self.X: OTHER_WORKFLOWS, BASE: third, self.B1: third}),
            ("no file changed", {TIP: "1" * 40, self.X: "1" * 40}, {BASE: OTHER_WORKFLOWS, self.B1: OTHER_WORKFLOWS}),
        ):
            with self.subTest(after_the_change=label):
                api = FakeApi()
                api.history = [TIP, self.X, BASE, self.B1]
                api.commit_trees = trees
                api.workflow_listing = listing
                canary, code = run_probe(api)
                self.assertEqual(code, 3, canary.failure)
                self.assertIn("a later commit that changes a file other than those", canary.failure)
                self.assertNotIn("once main has a commit after it", canary.failure)
                self.assertEqual([c for c in api.calls if c[0] != "GET"], [], "a write was sent anyway")

    def test_the_cannot_probe_message_does_not_assume_a_workflow_change(self):
        # GPT review of 4b1eede, P3: the message said "This follows a merge that changed .github/workflows" for a
        # history whose commits all have one tree and one set of workflow files, where no merge changed them.
        api = FakeApi()
        api.history = [TIP, self.X, BASE, self.B1]
        api.commit_trees = {sha: "1" * 40 for sha in api.history}
        canary, code = run_probe(api)
        self.assertEqual(code, 3, canary.failure)
        self.assertNotIn("This follows a merge", canary.failure)
        self.assertIn("differs from the tip in a file other than .github/workflows", canary.failure)

    def test_a_revert_of_the_workflow_change_ends_cannot_probe(self):
        # Break test of 4b1eede, F2: the module docstring said another workflow change leaves exit 3 in place. One that
        # brings the earlier workflow files back does not: X changed them, TIP reverts X (so TIP's tree is BASE's), and
        # B1, before X, has the tip's workflow files again.
        api = FakeApi()
        api.history = [TIP, self.X, BASE, self.B1]
        api.commit_trees = {TIP: "1" * 40, BASE: "1" * 40}
        api.workflow_listing = {self.X: OTHER_WORKFLOWS}
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(self.parent_of_marker(api), [self.B1])
        docs = " ".join(sc.__doc__.split())
        self.assertNotIn("another workflow change, or a commit that changes no file, leaves it in place", docs)
        self.assertIn("it must differ from the tip in a file other than the workflow files", docs)

    def test_a_revert_takes_the_commit_with_the_same_workflow_files_not_a_nearer_one(self):
        # The test above passes without the workflow comparison: its other bases fall out by tree or depth. Here X and
        # BASE both have the reverted workflow files, and BASE is the first at the stale depth.
        api = FakeApi()
        api.history = [TIP, self.X, BASE, self.B1]
        api.workflow_listing = {self.X: OTHER_WORKFLOWS, BASE: OTHER_WORKFLOWS}
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(self.parent_of_marker(api), [self.B1])
        self.assertEqual([e["path"] for e in api.trees[0]["tree"]], [sc.MARKER_PATH], "nothing to overlay")

    def test_a_revert_whose_only_match_has_the_tips_tree_still_cannot_probe(self):
        api = FakeApi()
        api.history = [TIP, self.X, BASE]
        api.commit_trees = {TIP: "1" * 40, BASE: "1" * 40}
        api.workflow_listing = {self.X: OTHER_WORKFLOWS}
        canary, code = run_probe(api)
        self.assertEqual(code, 3, canary.failure)
        self.assertEqual([c for c in api.calls if c[0] != "GET"], [], "a write was sent anyway")

    def test_a_workflow_listing_github_refuses_is_not_read_as_no_workflow_files(self):
        # Break test of 4b1eede, F1: only a 404 means a commit has no .github/workflows. Reading any other refusal (a
        # rate limit's 403 or 429) that way passed every test: when every listing is refused, () == () takes a base
        # whose workflow files were never seen, and when some are, the run says "none of the ... commits" (exit 3).
        for refused in ("the tip's", "the candidates'", "every"):
            for answer in ((403, {"message": "API rate limit exceeded"}), (429, {}), (200, {})):
                with self.subTest(listing=refused, status=answer[0]):
                    class Refused(FakeApi):
                        def call(self, method, path, body=None):
                            result = super().call(method, path, body)
                            if method == "GET" and "/contents/.github/workflows?ref=" in path and (
                                    refused == "every" or path.endswith(TIP) == (refused == "the tip's")):
                                return answer
                            return result

                    api = Refused()
                    api.history = [TIP, self.X, BASE, self.B1]
                    api.workflow_listing = {BASE: OTHER_WORKFLOWS}
                    canary, code = run_probe(api)
                    self.assertEqual(code, 1, canary.failure)
                    sha = self.X if refused == "the candidates'" else TIP
                    self.assertIn(f"GET contents/.github/workflows@{sha[:7]} -> HTTP {answer[0]}", canary.failure)
                    self.assertEqual([c for c in api.calls if c[0] != "GET"], [], "a write was sent anyway")

    def test_a_refused_branch_creation_reports_githubs_own_reason(self):
        api = FakeApi(create_ref_status=403)
        canary, code = run_probe(api)
        self.assertEqual(code, 3, canary.failure)
        self.assertIn("Resource not accessible by integration", canary.failure)


class WorkflowOverlay(unittest.TestCase):
    """After a merge that changes .github/workflows no earlier commit has the tip's, and the canary could only say
    CANNOT PROBE until main had a later commit that left them alone. The marker commit now carries the tip's workflow
    files over an older base, provided the base differs from the tip in something else (else the head would hold all
    of main's content and never be `behind`)."""

    X, B1 = "c" * 40, "d" * 40
    TIP_WF, OLD_WF = "10" * 20, "20" * 20

    def api(self, changed_outside=(), cls=None, tip_workflows=True, **kwargs):
        """Every commit behind the tip has other workflow files; those in `changed_outside` also another README."""
        api = (cls or FakeApi)(**kwargs)
        api.history = [TIP, self.X, BASE, self.B1]
        api.commit_trees = {sha: f"{i + 1:x}" * 40 for i, sha in enumerate(api.history)}
        api.workflow_listing = {sha: OTHER_WORKFLOWS for sha in api.history[1:]}
        api.tree_listing = {}
        for i, sha in enumerate(api.history):
            github = f"{i + 1:x}a" * 20
            readme = ("ee" if sha in changed_outside else "ff") * 20
            api.tree_listing[api.commit_trees[sha]] = [(".github", "tree", github), ("README.md", "blob", readme)]
            workflows = self.TIP_WF if sha == TIP else self.OLD_WF
            api.tree_listing[github] = [("CODEOWNERS", "blob", "cc" * 20)]
            if sha != TIP or tip_workflows:
                api.tree_listing[github].append(("workflows", "tree", workflows))
        if not tip_workflows:
            api.workflow_listing[TIP] = None
        return api

    def overlay(self, api):
        self.assertEqual(len(api.trees), 1)
        return [e for e in api.trees[0]["tree"] if e["path"] == ".github/workflows"]

    def test_the_marker_carries_the_tips_workflow_files_when_no_base_has_them(self):
        api = self.api(changed_outside=(self.X, BASE, self.B1))
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(api.calls_matching("POST", "/git/commits")[0][2]["parents"], [BASE])
        self.assertEqual(api.trees[0]["base_tree"], api.commit_trees[BASE])
        self.assertEqual(self.overlay(api), [
            {"path": ".github/workflows", "mode": "040000", "type": "tree", "sha": self.TIP_WF}])
        self.assertIn(sc.MARKER_PATH, [e["path"] for e in api.trees[0]["tree"]])
        self.assertTrue(any(s.startswith("base-picked") and "overlaid" in s for s in canary.steps), canary.steps)

    def test_the_pull_requests_body_says_what_its_head_carries(self):
        for changed, listing, said in (((BASE,), None, True), ((BASE,), {}, False)):
            with self.subTest(overlay=said):
                api = self.api(changed_outside=changed)
                if listing is not None:
                    api.workflow_listing = listing
                canary, code = run_probe(api)
                self.assertEqual(code, 0, canary.failure)
                body = [c[2]["body"] for c in api.calls_matching("POST", "/pulls")][0]
                self.assertEqual("with `main`'s current `.github/workflows` over it." in body, said, body)

    def test_a_base_that_differs_only_in_workflow_files_is_never_overlaid(self):
        # Overlaid, such a base is the tip's own content plus the marker: not `behind` (run 50849202747).
        for changed, expected in (((self.B1,), self.B1), ((self.X,), self.X)):
            with self.subTest(expected=expected[:7]):
                api = self.api(changed_outside=changed)
                canary, code = run_probe(api)
                self.assertEqual(code, 0, canary.failure)
                self.assertEqual(api.calls_matching("POST", "/git/commits")[0][2]["parents"], [expected])
        api = self.api()
        canary, code = run_probe(api)
        self.assertEqual(code, 3, canary.failure)
        self.assertIn("other than .github/workflows", canary.failure)
        self.assertEqual([c for c in api.calls if c[0] != "GET"], [], "a write was sent anyway")

    def test_a_change_beside_the_workflow_files_under_github_counts(self):
        api = self.api()
        api.tree_listing["3a" * 20][0] = ("CODEOWNERS", "blob", "dd" * 20)  # BASE's
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(api.calls_matching("POST", "/git/commits")[0][2]["parents"], [BASE])

    def test_no_overlay_where_a_commit_has_the_tips_workflow_files(self):
        api = self.api(changed_outside=(self.X, BASE, self.B1))
        del api.workflow_listing[self.X]  # X has the tip's
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(api.calls_matching("POST", "/git/commits")[0][2]["parents"], [self.X])
        self.assertEqual(self.overlay(api), [])

    def test_a_tip_without_workflow_files_removes_the_bases(self):
        api = self.api(changed_outside=(BASE,), tip_workflows=False)
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual([e["sha"] for e in self.overlay(api)], [None])

    def test_a_refused_overlay_cannot_probe_and_never_passes(self):
        # Whether a job's token may write these files at all is GitHub's call, at any of the three writes that carry
        # them (no blob is written: the entry names the tip's own tree). No later write follows, and none replaces it.
        writes = ("/git/trees", "/git/commits", "/git/refs")

        def refusing(write, status):
            class Refuses(FakeApi):
                def call(self, method, path, body=None):
                    if method == "POST" and path.endswith(write):
                        self.calls.append((method, path, body))
                        return status, {"message": "Resource not accessible by integration"}
                    return super().call(method, path, body)
            return Refuses

        for i, write in enumerate(writes):
            for status in (401, 403, 404):
                with self.subTest(write=write, status=status):
                    api = self.api(changed_outside=(BASE,), cls=refusing(write, status))
                    canary, code = run_probe(api)
                    self.assertEqual(code, 3, canary.failure)
                    self.assertIn("with main's .github/workflows on it", canary.failure)
                    self.assertIn("lacks `contents: write`, or is rate limited", canary.failure)
                    self.assertIn("once a commit that changes other files follows main's last workflow change",
                                  canary.failure)
                    self.assertIn("Resource not accessible by integration", canary.failure)
                    self.assertNotIn("PASS", sc.render(canary))
                    sent = [c[1].split(REPO)[1] for c in api.calls if c[0] != "GET"]
                    self.assertEqual(sent, list(writes[:i + 1]), "a write followed the refused one")
            with self.subTest(write=write, overlay=False):  # a plain marker: a 404 is no known refusal
                canary, code = run_probe(refusing(write, 404)())
                self.assertEqual(code, 1, canary.failure)

    def test_an_unreadable_tree_fails_rather_than_counting_as_different(self):
        for label, answer in (("truncated", {"truncated": True, "tree": []}), ("no list", {}),
                              ("junk entry", {"tree": ["junk"]}), ("no id", {"tree": [{"path": "a", "mode": "1"}]})):
            with self.subTest(answer=label):
                class Bad(FakeApi):
                    def call(self, method, path, body=None):
                        result = super().call(method, path, body)
                        return (200, answer) if method == "GET" and path.endswith("/git/trees/" + "3" * 40) else result

                api = self.api(changed_outside=(BASE,), cls=Bad)
                canary, code = run_probe(api)
                self.assertEqual(code, 1, canary.failure)
                self.assertEqual([c for c in api.calls if c[0] != "GET"], [], "a write was sent anyway")


class UnreadClosedListing(unittest.TestCase):
    """After a lost pull request create and an empty open listing, the closed listing is the one cleanup lookup whose
    failure is not by itself a cleanup failure."""

    FAILURES = ("transport", 503, 502, 403, 404, "malformed")

    def _lost(self, failure, with_status):
        class Lost(FakeApi):
            def call(self, method, path, body=None):
                if method == "POST" and path.endswith("/pulls"):
                    super().call(method, path, body)
                    raise sc.TransportError("POST pulls: lost", status=201 if with_status else None)
                if method == "GET" and "/pulls?" in path:
                    self.calls.append((method, path, body))
                    if "state=closed" not in path or failure is None:
                        return 200, []
                    if failure == "transport":
                        raise sc.TransportError("GET pulls: TimeoutError: timed out")
                    return (200, {}) if failure == "malformed" else (failure, {"message": "no"})
                return super().call(method, path, body)

        api = Lost()
        canary, code, _ = run_probe_clocked(api)
        return api, canary, code

    def test_no_answer_and_an_error_answer_are_judged_alike(self):
        # An exhausted transport retry set cleanup_failed; an exhausted 503 on the same read did not.
        for failure in self.FAILURES:
            with self.subTest(failure=failure, create="no answer"):
                api, canary, code = self._lost(failure, with_status=False)
                self.assertEqual(code, 1)
                self.assertFalse(canary.cleanup_failed, canary.cleanup)
                self.assertTrue(any("absence not proven" in entry for entry in canary.cleanup), canary.cleanup)
                self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1)
            with self.subTest(failure=failure, create="2xx"):  # the pull request exists: never settled unread
                api, canary, code = self._lost(failure, with_status=True)
                self.assertEqual(code, 1)
                self.assertTrue(canary.cleanup_failed)
                self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])

    def test_control_every_other_unanswered_cleanup_lookup_is_a_cleanup_failure(self):
        for needle in ("state=open", "/git/ref/heads/"):
            with self.subTest(lookup=needle):
                class Unanswered(FakeApi):
                    def call(self, method, path, body=None):
                        closed = any(c[0] == "PATCH" for c in self.calls)
                        if method == "GET" and needle in path and closed:
                            self.calls.append((method, path, body))
                            raise sc.TransportError("GET: TimeoutError: timed out")
                        return super().call(method, path, body)

                api = Unanswered()
                canary, code, _ = run_probe_clocked(api)
                self.assertEqual(code, 1)
                self.assertTrue(canary.cleanup_failed)
                self.assertEqual(api.calls_matching("DELETE", "/git/refs/heads/"), [])

    def test_the_alarm_names_a_number_only_an_incomplete_merged_entry_bears(self):
        # A merged full match with no number, a full match #99 that is not merged, and an incomplete #99 that is: the
        # first was reported as "(number not readable)" before the evidence under #99 was looked at.
        full = {"state": "closed", "merged_at": None}
        listing = [dict(full, number=None, merged_at=ReviewRound071af82.MERGED_AT), dict(full, number=99),
                   {"raw": True, "number": 99, "state": "closed", "merged_at": ReviewRound071af82.MERGED_AT}]
        for with_status in (True, False):
            for order in (listing, listing[::-1]):
                with self.subTest(with_status=with_status, first=order[0]["number"]):
                    api, canary, code = ReviewRound071af82._lost(self, order, with_status)
                    self.assertEqual(code, 1)
                    self.assertTrue(canary.merged)
                    self.assertIn("PROTECTION REGRESSED: pull request #99 of this run", canary.failure)

    def test_the_report_says_how_each_listing_was_read(self):
        # "(N reads over Xs; absence not proven)" counted the open listing's reads only and did not say the closed one
        # had not been read at all.
        said = {None: "one read of the closed listing", "transport": "could not be read (no answer)",
                503: "could not be read (HTTP 503)", 502: "could not be read (HTTP 502)",
                403: "could not be read (HTTP 403)", 404: "could not be read (HTTP 404)",
                "malformed": "could not be read (a malformed answer)"}
        for failure, expected in said.items():
            for with_status in (True, False):
                with self.subTest(failure=failure, with_status=with_status):
                    api, canary, code = self._lost(failure, with_status)
                    text = sc.render(canary)
                    self.assertIn(expected, text)
                    # With no answer to the create, the open listing is read once more before the branch delete.
                    reads = len(api.calls_matching("GET", "state=open")) - (0 if with_status else 1)
                    self.assertGreater(reads, 1)
                    self.assertIn(f"({reads} reads of the open listing over ", text)
        docs = " ".join(sc.__doc__.split())
        self.assertNotIn("a closed listing that never answers", docs)
        self.assertIn("a closed listing that cannot be read (no answer, an error status such as 403, 404 or 502", docs)


class MarkerFileOfTheBase(unittest.TestCase):
    """Break test of bbd2b78, H2: after a canary pull request was merged and reverted, the merged one could be picked as
    the base. The marker commit writes the file main then removed, so the head conflicts, GitHub says `dirty`, and the
    run blamed strict mode."""

    X, B1 = "c" * 40, "d" * 40

    def api(self, marked, workflows=None):
        """`marked` maps a commit to its marker blob; every commit's tree and README differ from the others'."""
        api = FakeApi()
        api.history = [TIP, self.X, BASE, self.B1]
        api.commit_trees = {sha: f"{i + 1:x}" * 40 for i, sha in enumerate(api.history)}
        api.tree_listing = {}
        for i, sha in enumerate(api.history):
            root = [("README.md", "blob", f"{i + 1:x}e" * 20)]
            if sha in marked:
                folder = f"{i + 1:x}c" * 20
                root.append(("canary", "tree", folder))
                api.tree_listing[folder] = [("strict-probe.md", "blob", marked[sha])]
            api.tree_listing[api.commit_trees[sha]] = root
        api.workflow_listing = workflows or {}
        return api

    def assert_base(self, api, expected):
        canary, code = run_probe(api)
        self.assertEqual(code, 0, canary.failure)
        self.assertEqual(api.calls_matching("POST", "/git/commits")[0][2]["parents"], [expected])

    def test_a_base_that_holds_a_marker_main_has_removed_is_skipped(self):
        self.assert_base(self.api({BASE: "77" * 20}), self.B1)

    def test_a_base_without_the_marker_main_holds_is_skipped(self):
        # The regression not yet reverted: both sides would add the file, with different content.
        self.assert_base(self.api({TIP: "77" * 20, self.X: "77" * 20}), self.X)

    def test_control_a_base_with_the_tips_marker_is_used(self):
        self.assert_base(self.api({sha: "77" * 20 for sha in (TIP, self.X, BASE)}), BASE)

    def test_the_overlay_skips_it_too(self):
        others = {sha: OTHER_WORKFLOWS for sha in (self.X, BASE, self.B1)}
        self.assert_base(self.api({BASE: "77" * 20}, others), self.B1)

    def test_a_marker_on_main_with_no_usable_base_is_the_alarm_not_cannot_probe(self):
        # Break test of 25e3cfd: strict mode off, a canary merge accepted (its answer perhaps lost), main still at that
        # merge. No earlier commit has the marker, so none can be the base, and the run said "cannot probe".
        others = {sha: OTHER_WORKFLOWS for sha in (self.X, BASE, self.B1)}
        for overlay in (False, True):
            with self.subTest(overlay=overlay):
                api = self.api({TIP: "77" * 20}, others if overlay else None)
                canary, code = run_probe(api)
                self.assertEqual(code, 1, canary.failure)
                self.assertIn("PROTECTION REGRESSED", canary.failure)
                self.assertIn(sc.MARKER_PATH, canary.failure)
                self.assertIn("Revert that merge", canary.failure)
                self.assertEqual([c for c in api.calls if c[0] != "GET"], [], "a write was sent anyway")

    def test_a_marker_kept_on_main_on_purpose_fails_no_run_after_the_next_commit(self):
        others = {sha: OTHER_WORKFLOWS for sha in (self.X, BASE, self.B1)}
        kept = "77" * 20
        for overlay in (False, True):
            workflows = others if overlay else None
            with self.subTest(overlay=overlay, main="at the commit that added it"):
                canary, code = run_probe(self.api({TIP: kept}, workflows))
                self.assertEqual(code, 1, canary.failure)
                self.assertIn("on purpose, run again once main has a later commit", canary.failure)
            for marked, base in (((TIP, self.X), self.X), ((TIP, self.X, BASE), BASE)):
                with self.subTest(overlay=overlay, commits_with_it=len(marked)):
                    self.assert_base(self.api({sha: kept for sha in marked}, workflows), base)

    def test_when_no_other_commit_is_left_the_run_cannot_probe_and_says_why(self):
        for workflows in ({}, {sha: OTHER_WORKFLOWS for sha in (self.X, BASE, self.B1)}):
            with self.subTest(overlay=bool(workflows)):
                api = self.api({sha: "77" * 20 for sha in (self.X, BASE, self.B1)}, workflows)
                canary, code = run_probe(api)
                self.assertEqual(code, 3, canary.failure)
                self.assertIn("at least one was passed over for its marker file", canary.failure)
                self.assertEqual([c for c in api.calls if c[0] != "GET"], [], "a write was sent anyway")


class WorkflowListing404(unittest.TestCase):
    """Break test of bbd2b78, H1: a 404 for the listing was read as "no workflow files", but GitHub also sends one for
    a commit it does not find ("No commit found for the ref ..."). The commit's tree says which it is."""

    def probe(self, refused, with_files=True):
        class NotFound(FakeApi):
            def call(self, method, path, body=None):
                result = super().call(method, path, body)
                if method == "GET" and "/contents/.github/workflows?ref=" in path and path[-40:] in refused:
                    return 404, {"message": "No commit found for the ref"}
                return result

        api = NotFound()
        api.history = [TIP, "c" * 40, BASE, "d" * 40]
        api.commit_trees = {sha: f"{i + 1:x}" * 40 for i, sha in enumerate(api.history)}
        api.tree_listing = {"ab" * 20: [("workflows", "tree", "cd" * 20)] if with_files else [("x", "blob", "cd" * 20)]}
        for i, sha in enumerate(api.history):
            api.tree_listing[api.commit_trees[sha]] = [(".github", "tree", "ab" * 20),
                                                       ("README.md", "blob", f"{i + 1:x}e" * 20)]
        canary, code = run_probe(api)
        return api, canary, code

    def test_a_404_for_a_commit_whose_tree_has_workflow_files_cannot_probe(self):
        for label, refused in (("the tip", [TIP]), ("a candidate", [BASE]), ("every", [TIP, "c" * 40, BASE, "d" * 40])):
            with self.subTest(refused=label):
                api, canary, code = self.probe(refused)
                self.assertEqual(code, 3, canary.failure)
                self.assertIn("answered 404 for .github/workflows at", canary.failure)
                self.assertIn("No commit found for the ref", canary.failure)
                self.assertEqual([c for c in api.calls if c[0] != "GET"], [], "a write was sent anyway")

    def test_control_a_404_for_commits_whose_trees_have_none_is_none(self):
        api, canary, code = self.probe([TIP, "c" * 40, BASE, "d" * 40], with_files=False)
        self.assertEqual(code, 0, canary.failure)


class MainMovesBackDuringTheRun(unittest.TestCase):
    """Break test of bbd2b78, H6: when main returned to the base's content after the base was picked, the head was never
    `behind`, and the failure did not say that main had moved. Break test of 7f2bcd2, F2: ending such a run as exit 3
    hid a strict mode that is off, whose signs were seen before main moved back. It stays a failure, and says so."""

    NEW = "12" * 20

    def probe(self, new_root, state="unstable", overlay=False, fail=None):
        """Main is at TIP until the pull request is open, then at NEW, whose root tree lists `new_root`."""
        new, x = self.NEW, "c" * 40

        class Moves(FakeApi):
            def call(self, method, path, body=None):
                opened = any(c[0] == "POST" and c[1].endswith("/pulls") for c in self.calls)
                if method == "GET" and opened:
                    if path.endswith("/commits/main"):
                        self.calls.append((method, path, body))
                        return (500, {}) if fail == "tip" else (200, {"sha": new if new_root else TIP})
                    if path.endswith(f"/git/commits/{new}"):
                        self.calls.append((method, path, body))
                        return (404, {}) if fail == "commit" else (
                            200, {"sha": new, "tree": {"sha": "9" * 40}, "parents": [{"sha": TIP}]})
                return super().call(method, path, body)

        api = Moves(states=("unknown", state))
        api.history = [TIP, x, BASE]
        api.commit_trees = {TIP: "1" * 40, x: "2" * 40, BASE: "3" * 40}
        github = lambda i: (".github", "tree", i * 20)
        api.tree_listing = {"1" * 40: [github("a1"), ("README.md", "blob", "1e" * 20)],
                            "2" * 40: [github("a2" if overlay else "a1"), ("README.md", "blob", "2e" * 20)],
                            "3" * 40: [github("a2" if overlay else "a1"), ("README.md", "blob", "3e" * 20)],
                            "9" * 40: new_root or [],
                            "a1" * 20: [("workflows", "tree", "b1" * 20)], "a2" * 20: [("workflows", "tree", "b2" * 20)]}
        if overlay:
            api.workflow_listing = {x: OTHER_WORKFLOWS, BASE: OTHER_WORKFLOWS}
        canary, code = run_probe(api)
        return api, canary, code

    BACK = [(".github", "tree", "a1" * 20), ("README.md", "blob", "3e" * 20)]  # BASE's README, the tip's workflows

    def test_main_back_at_the_bases_content_is_still_a_failure_and_says_main_moved(self):
        reverted = [(".github", "tree", "a2" * 20), self.BACK[1]]  # with the overlay: BASE's own workflow files
        for overlay, root in ((False, self.BACK), (True, self.BACK), (True, reverted)):
            for state in ("unstable", "clean", "blocked"):
                with self.subTest(overlay=overlay, state=state):
                    api, canary, code = self.probe(root, state=state, overlay=overlay)
                    self.assertEqual(code, 1, canary.failure)
                    self.assertIn("either strict mode is off", canary.failure)
                    self.assertIn("Main moved from aaaaaaa to 1212121 during the run", canary.failure)
                    self.assertEqual(api.calls_matching("PUT", "/merge"), [], "a merge was attempted anyway")
                    self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1)

    def test_nothing_is_said_when_main_did_not_move_or_cannot_be_read(self):
        for label, root, fail in (("main did not move", None, None), ("the tip cannot be read", self.BACK, "tip")):
            with self.subTest(case=label):
                api, canary, code = self.probe(root, fail=fail)
                self.assertEqual(code, 1, canary.failure)
                self.assertIn("either strict mode is off", canary.failure)
                self.assertNotIn("Main moved", canary.failure)

    def test_a_refreshed_head_behind_again_says_main_moved(self):
        api = FakeApi(refreshed_state="behind")
        api.main_tip_after_refresh = self.NEW
        canary, code = run_probe(api)
        self.assertEqual(code, 1, canary.failure)
        self.assertIn("blanket block", canary.failure)
        self.assertIn("Main moved from aaaaaaa to 1212121 during the run", canary.failure)


class RefusalReason(unittest.TestCase):
    """Break test of 7f2bcd2, F1: any HTTP 405 counted as strict mode's refusal, so a run could PASS on a merge refused
    for something else. The overlay makes that matter: its pull request changes .github/workflows until the refresh, so
    a refusal for that would be gone at the positive control."""

    OTHER = (
        "refusing to allow a GitHub App to create or update workflow `.github/workflows/regression-gate.yml` without "
        "`workflows` permission",
        "Merge commits are not allowed on this repository.",
        "Base branch was modified. Review and try the merge again.",
        "Pull Request is not mergeable",
        "",
        'Required status check "another-check" is expected.',
        'Required status check "regression-gate" is failing.',
        '2 of 2 required status checks are expected.',
        'Required status check "regression-gate" is expected. At least 1 approving review is required.',
    )

    def assert_inconclusive(self, api, said):
        canary, code = run_probe(api)
        self.assertEqual(code, 1, canary.failure)
        self.assertIn("not for a reason that proves strict mode", canary.failure)
        self.assertIn(repr(said), canary.failure)
        self.assertFalse(canary.merged)
        self.assertEqual(api.calls_matching("PUT", "/update-branch"), [], "the probe went on")
        self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1)

    def test_a_405_for_any_other_reason_is_inconclusive(self):
        for message in self.OTHER:
            with self.subTest(message=message):
                self.assert_inconclusive(FakeApi(merge_message=message), message)

    def test_a_405_whose_body_carries_no_message_is_inconclusive(self):
        for body in ({}, [], None, {"message": None}, {"message": 7}):
            with self.subTest(body=body):
                class Odd(FakeApi):  # {} is what a body that is not JSON decodes to
                    def call(self, method, path, payload=None):
                        status, answer = super().call(method, path, payload)
                        return (status, body) if method == "PUT" and path.endswith("/merge") else (status, answer)

                said = str(body.get("message", "")) if isinstance(body, dict) else ""
                self.assert_inconclusive(Odd(), said)

    def test_an_overlaid_run_is_held_to_the_same_reason(self):
        api = WorkflowOverlay().api(changed_outside=(BASE,), merge_message=self.OTHER[0])
        self.assert_inconclusive(api, self.OTHER[0])

    def test_control_the_live_message_passes_with_and_without_its_period(self):
        for message in ('Required status check "regression-gate" is expected.', sc.MERGE_REFUSED_MESSAGE):
            with self.subTest(message=message):
                canary, code = run_probe(FakeApi(merge_message=message))
                self.assertEqual(code, 0, canary.failure)


class ConflictWithMain(unittest.TestCase):
    """Break test of 7f2bcd2, F3: an overlaid head conflicts with main when a workflow file was moved out of
    .github/workflows since the base, or when main changes the workflow files again. GitHub then says `dirty`, and the
    run blamed strict mode."""

    def test_a_conflict_is_a_failure_that_names_the_conflict(self):
        for overlay in (True, False):
            with self.subTest(overlay=overlay):
                api = WorkflowOverlay().api(changed_outside=(BASE,), states=("unknown", "dirty")) if overlay else \
                    FakeApi(states=("unknown", "dirty"))
                canary, code = run_probe(api)
                self.assertEqual(code, 1, canary.failure)
                self.assertIn("conflicts with main", canary.failure)
                self.assertNotIn("strict mode is off", canary.failure)
                self.assertEqual("the marker commit carries main's .github/workflows" in canary.failure, overlay)
                self.assertEqual(api.calls_matching("PUT", "/merge"), [], "a merge was attempted anyway")
                self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), 1)

    def test_a_conflict_with_a_main_that_moved_says_so(self):
        moves = MainMovesBackDuringTheRun()
        api, canary, code = moves.probe(moves.BACK, state="dirty", overlay=True)
        self.assertEqual(code, 1, canary.failure)
        self.assertIn("conflicts with main", canary.failure)
        self.assertIn("Main moved from aaaaaaa to 1212121", canary.failure)


class StoppedRun(unittest.TestCase):
    """A stop signal ends the probe and cleans up. Cleanup ran in a `finally` that SIGTERM never reached: a cancelled
    canary left its pull request open and its branch, with a green check on it, behind (PR #311)."""

    @staticmethod
    def stopped_during(method: str, needle: str, after: bool, signum=signal.SIGTERM, **knobs):
        """A probe that gets `signum` as it makes the call `method needle`: before the request is applied, or once
        it is applied and before its answer is seen."""
        class Stopping(FakeApi):
            hit = 0

            def call(self, m, path, body=None):
                ours = m == method and needle in path
                if ours and not after:
                    self.hit += 1
                    canary.stop(signum)
                answer = super().call(m, path, body)
                if ours and after:
                    self.hit += 1
                    canary.stop(signum)
                return answer
        api = Stopping(**knobs)
        clock = SleepClock()
        canary = sc.StrictCanary(api, REPO, run_id="42", poll_timeout=240.0, poll_interval=5.0,
                                 sleep=clock.sleep, monotonic=clock.monotonic)
        return api, canary, canary.run(), clock

    def test_a_stop_at_any_step_leaves_nothing_behind(self):
        for method, needle in (("GET", "/commits/main"), ("POST", "/git/trees"), ("POST", "/git/commits"),
                               ("POST", "/git/refs"), ("GET", "/compare/"), ("POST", "/check-runs"),
                               ("POST", "/pulls"), ("GET", "/pulls/99"), ("PUT", "/merge"),
                               ("PUT", "/update-branch")):
            for after in (False, True):
                with self.subTest(call=f"{method} {needle}", applied=after):
                    api, canary, code, clock = self.stopped_during(method, needle, after)
                    self.assertTrue(api.hit)
                    self.assertEqual(code, 1)
                    self.assertIn("stopped by SIGTERM before a verdict", canary.failure)
                    self.assertFalse(canary.cleanup_failed, canary.failure)
                    self.assertEqual(api.pr_closed, api.pr_opened)
                    self.assertEqual(bool(api.calls_matching("DELETE", "/git/refs/heads/canary/strict-probe-42")),
                                     api.ref_exists)
                    self.assertLessEqual(sum(clock.sleeps), 5, "a cancelled job has about 10 s left")
                    self.assertEqual(canary.merge_unknown, needle == "/merge")

    def test_a_stop_while_the_refreshed_head_is_waited_for(self):
        for parents, deleted in (([HEAD1, TIP], 1), (["e" * 40, TIP], 0)):
            with self.subTest(parents=parents):
                api = FakeApi(refresh_delay=1)
                api.refresh_parents = parents
                real = api.call

                def call(m, path, body=None):
                    answer = real(m, path, body)
                    if m == "GET" and path.endswith("/pulls/99") and api.refreshed:
                        canary.stop(signal.SIGTERM)
                    return answer
                api.call = call
                canary = sc.StrictCanary(api, REPO, run_id="42", poll_timeout=3.0, sleep=lambda _s: None,
                                         monotonic=Clock())
                self.assertEqual(canary.run(), 1)
                self.assertTrue(api.pr_closed)
                self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/")), deleted, canary.failure)

    def test_a_signal_during_cleanup_does_not_cut_it_short(self):
        for method, needle in (("PATCH", "/pulls/99"), ("GET", "/git/ref/heads/"), ("DELETE", "/git/refs/heads/")):
            with self.subTest(call=f"{method} {needle}"):
                api, canary = FakeApi(states=("unknown",)), None
                real = api.call

                def call(m, path, body=None):
                    if not canary.probing and m == method and needle in path:
                        canary.stop(signal.SIGTERM)
                        canary.stop(signal.SIGINT)
                    return real(m, path, body)
                api.call = call
                canary = sc.StrictCanary(api, REPO, run_id="42", poll_timeout=3.0, sleep=lambda _s: None,
                                         monotonic=Clock())
                canary.run()
                self.assertEqual(canary.stopped_by, "SIGTERM")
                self.assertTrue(api.pr_closed)
                self.assertEqual(len(api.calls_matching("DELETE", "/git/refs/heads/canary/strict-probe-42")), 1)

    # A signal that came once the probe was over was recorded, and the run still said PASS.
    def test_a_run_told_to_stop_during_cleanup_does_not_pass(self):
        api = FakeApi()
        real = api.call

        def call(m, path, body=None):
            if m == "DELETE":
                canary.stop(signal.SIGTERM)
            return real(m, path, body)
        api.call = call
        canary = sc.StrictCanary(api, REPO, run_id="42", poll_timeout=3.0, sleep=lambda _s: None, monotonic=Clock())
        self.assertEqual(canary.run(), 1)
        self.assertIn("stopped by SIGTERM after the probe", canary.failure)
        self.assertNotIn("PASS", sc.render(canary))
        self.assertFalse(canary.cleanup_failed)

    def test_a_stop_while_the_report_is_printed_does_not_pass(self):
        real, out = sc.render, io.StringIO()

        def render(canary):
            canary.stop(signal.SIGTERM)
            return real(canary)
        with mock.patch.object(sc.StrictCanary, "run", lambda c: setattr(c, "probing", False) or 0), \
                mock.patch.object(sc, "render", render), mock.patch.dict(os.environ, {"GH_TOKEN": "x"}), \
                contextlib.redirect_stdout(out):
            self.assertEqual(sc.main(["--repo", REPO, "--run-id", "42"]), 1)
        self.assertIn("FAIL", out.getvalue().splitlines()[-1])

    def test_an_ignored_signal_stays_ignored_and_every_handler_is_put_back(self):
        before = {s: signal.getsignal(s) for s in sc.STOP_SIGNALS}
        seen = {}
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        try:
            with mock.patch.object(sc.StrictCanary, "run",
                                   lambda c: seen.update({s: signal.getsignal(s) for s in sc.STOP_SIGNALS}) or 0), \
                    mock.patch.dict(os.environ, {"GH_TOKEN": "x"}), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(sc.main(["--repo", REPO, "--run-id", "42"]), 0)
            self.assertEqual(seen[signal.SIGTERM], signal.SIG_IGN)
            self.assertEqual(seen[signal.SIGINT].__name__, "stop")
            self.assertEqual(signal.getsignal(signal.SIGTERM), signal.SIG_IGN)
        finally:
            signal.signal(signal.SIGTERM, before[signal.SIGTERM])
        self.assertEqual({s: signal.getsignal(s) for s in sc.STOP_SIGNALS}, before)

    @unittest.skipIf(sys.platform == "win32", "Windows ends a process it is asked to terminate: no handler runs")
    def test_a_real_sigterm_closes_the_pull_request_and_deletes_the_branch(self):
        api = FakeApi(states=("unknown",))  # never `behind`: the probe waits for it, as #311's did
        waiting = threading.Event()

        class Handler(http.server.BaseHTTPRequestHandler):
            def answer(self):
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size)) if size else None
                status, payload = api.call(self.command, self.path, body)
                raw = b"" if status == 204 else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                if self.command == "GET" and self.path.endswith("/pulls/99"):
                    waiting.set()
            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = answer

            def log_message(self, *args):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        env.update(GH_TOKEN="not-a-token", NO_PROXY="*")
        child = subprocess.Popen(
            [sys.executable, str(TOOLS / "strict_canary.py"), "--repo", REPO, "--run-id", "42", "--api-root",
             f"http://127.0.0.1:{server.server_port}", "--poll-interval", "0.2", "--timeout", "120"],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            self.assertTrue(waiting.wait(60), "the probe never waited on its pull request")
            began = time.monotonic()
            child.send_signal(signal.SIGTERM)
            out = child.communicate(timeout=60)[0].decode("utf-8", "replace")
            self.assertLess(time.monotonic() - began, 10)
        finally:
            child.kill()
            child.wait()
            server.shutdown()
            server.server_close()
        self.assertEqual(child.returncode, 1, out)
        self.assertTrue(api.pr_closed, out)
        self.assertTrue(api.calls_matching("DELETE", "/git/refs/heads/canary/strict-probe-42"), out)
        self.assertIn("stopped by SIGTERM", out)


class Sweep(unittest.TestCase):
    """--sweep closes what the one run it names left behind, and nothing it cannot show to be that run's."""

    MARKED, FOLDER, BASE_TREE = "8" * 40, "9" * 40, hashlib.sha1(BASE.encode()).hexdigest()

    def leftover(self, refreshed: bool = False, message: str | None = None, parents=(BASE,), text: str | None = None,
                 beside=(), in_folder=(), listings=None, unrelated=(), **knobs) -> FakeApi:
        """What run 7-1 left: a marker commit on BASE. `beside` and `in_folder` are more entries of its tree and of
        the marker's folder, `listings` more trees, `unrelated` commits main does not contain."""
        test = self
        data = (sc.marker_text("7-1", "0123456789abcdef") if text is None else text).encode()
        blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
        readme = ("README.md", "blob", "ff" * 20)

        class Left(FakeApi):
            tree_listing = {test.MARKED: [readme, ("canary", "tree", test.FOLDER), *beside],
                            test.FOLDER: [("strict-probe.md", "blob", blob), *in_folder], **(listings or {})}

            def call(self, method, path, body=None):
                if method == "GET" and path.endswith((f"/git/commits/{HEAD1}", f"/git/commits/{HEAD2}")):
                    self.calls.append((method, path, body))
                    if path.endswith(HEAD2):
                        return 200, {"message": "Merge main", "tree": {"sha": "7" * 40},
                                     "parents": [{"sha": s} for s in self.refresh_parents]}
                    return 200, {"message": sc.marker_message("7-1", "0123456789abcdef") if message is None
                                 else message, "tree": {"sha": test.MARKED}, "parents": [{"sha": p} for p in parents]}
                if method == "GET" and "/pulls?" in path and "strict-probe-7-1&" not in path:
                    self.calls.append((method, path, body))
                    return 200, []
                if method == "GET" and any(f"/compare/{sha}..." in path for sha in unrelated):
                    self.calls.append((method, path, body))
                    return 200, {"status": "diverged"}
                if method == "GET" and "/git/ref/heads/" in path and not path.endswith("strict-probe-7-1"):
                    self.calls.append((method, path, body))
                    return 404, {}
                if method == "GET" and "/git/matching-refs/" in path:
                    self.calls.append((method, path, body))
                    return 200, [{"ref": "refs/heads/canary/strict-probe-7-1"}]
                if method == "GET" and "/git/ref/heads/" in path:
                    self.calls.append((method, path, body))
                    return (200, {"object": {"sha": HEAD2 if refreshed else HEAD1}}) if self.ref_exists else (404, {})
                return super().call(method, path, body)
        api = Left(**knobs)
        api.ref_exists = api.pr_opened = True
        api.refreshed, api.pr_title = refreshed, sc.pr_title("7-1")
        self.addCleanup(lambda: test.assertFalse(api.calls_matching("PUT", "/")))
        return api

    @staticmethod
    def sweep(api, run_id="7-1"):
        return sc.sweep(api, REPO, run_id, poll_timeout=3.0, poll_interval=1.0)

    def assert_untouched(self, api):
        self.assertEqual([c for c in api.calls if c[0] != "GET"], [])

    def test_the_named_runs_leftover_is_removed(self):
        for refreshed in (False, True):
            with self.subTest(refreshed=refreshed):
                api = self.leftover(refreshed)
                code, lines = self.sweep(api)
                self.assertEqual(code, 0, lines)
                self.assertEqual([(m, p.rsplit("/", 1)[1]) for m, p, _ in api.calls if m != "GET"],
                                 [("PATCH", "99"), ("DELETE", "strict-probe-7-1")])

    def test_what_is_not_shown_to_be_that_runs_is_left(self):
        def other_pr(api):
            api.foreign_prs = [{"number": 5, "state": "open", "title": "work", "base": {"ref": "main"},
                                "head": {"ref": "canary/strict-probe-7-1"}}]

        def not_ours(api):
            api.pr_title = "someone's own work"

        def not_an_update(api):
            api.refresh_parents = [HEAD1, "e" * 40]
        nonce = "0123456789abcdef"
        for name, api, change in (
                ("a commit of someone's", self.leftover(message="fix: work"), None),
                ("another run's marker", self.leftover(message=sc.marker_message("8-1", "0" * 16)), None),
                ("another pull request beside it", self.leftover(), other_pr),
                ("another title", self.leftover(), not_ours),
                ("a merge of something else", self.leftover(refreshed=True, unrelated=("e" * 40,)), not_an_update),
                # The message alone was taken for the marker: work committed under such a message was deleted.
                ("work beside the marker", self.leftover(beside=[("work.py", "blob", "1" * 40)]), None),
                ("work in the marker's folder", self.leftover(in_folder=[("work.py", "blob", "1" * 40)]), None),
                ("work in the marker file", self.leftover(text=sc.marker_text("7-1", nonce) + "notes\n"), None),
                ("another nonce in the file", self.leftover(text=sc.marker_text("7-1", "f" * 16)), None),
                ("a parent that is not main's", self.leftover(unrelated=(BASE,)), None),
                ("a merge under the marker's message", self.leftover(parents=(BASE, TIP)), None),
                ("an update of such a commit", self.leftover(refreshed=True, unrelated=(BASE,)), None)):
            with self.subTest(name):
                if change:
                    change(api)
                code, lines = self.sweep(api)
                self.assertEqual(code, 1, lines)
                self.assertIn("nothing was changed", lines[0])
                self.assert_untouched(api)

    def test_the_workflow_files_a_marker_carries_must_be_ones_main_had(self):
        github, theirs = "a1" * 20, "a2" * 20
        tip_tree = hashlib.sha1(TIP.encode()).hexdigest()
        api = self.leftover(listings={github: [("workflows", "tree", theirs)],
                                      self.BASE_TREE: [("README.md", "blob", "ff" * 20), (".github", "tree", github)]})
        code, lines = self.sweep(api)
        self.assertEqual(code, 0, f"main has none any more: {lines}")
        for name, main_has, want in (("main's", theirs, 0), ("someone's", "a3" * 20, 1)):
            with self.subTest(name):
                api = self.leftover(beside=[(".github", "tree", github)], listings={
                    github: [("workflows", "tree", theirs)], "b1" * 20: [("workflows", "tree", main_has)],
                    tip_tree: [(".github", "tree", "b1" * 20)]})
                code, lines = self.sweep(api)
                self.assertEqual(code, want, lines)
                if want:
                    self.assert_untouched(api)

    # The branch was looked for first, and "nothing is left" said, with the pull request still open.
    def test_a_pull_request_whose_branch_is_gone_is_closed_by_the_same_rule(self):
        for name, api, want in (("its own", self.leftover(), 0), ("its own, refreshed", self.leftover(True), 0),
                                ("work", self.leftover(beside=[("work.py", "blob", "1" * 40)]), 1)):
            with self.subTest(name):
                api.ref_exists = False
                code, lines = sc.sweep(api, REPO, "7-1", poll_timeout=0.02, poll_interval=0.01)
                self.assertEqual(code, want, lines)
                self.assertEqual([(m, p.rsplit("/", 1)[1]) for m, p, _ in api.calls if m != "GET"],
                                 [] if want else [("PATCH", "99")])

    def test_one_404_for_the_branch_is_not_its_absence(self):
        api, answers = self.leftover(), [(404, {})]
        real = api.call
        api.call = lambda m, p, body=None: answers.pop() if answers and "/git/ref/" in p else real(m, p, body)
        code, lines = sc.sweep(api, REPO, "7-1", poll_timeout=5.0, poll_interval=0.01)
        self.assertEqual(code, 0, lines)
        self.assertEqual(len(api.calls_matching("DELETE", "strict-probe-7-1")), 1)

    def test_a_commit_that_cannot_be_read_changes_nothing(self):
        for refreshed, needle in ((False, f"/git/trees/{self.FOLDER}"), (True, "/commits/main"),
                                  (True, "/compare/" + "e" * 40)):
            with self.subTest(needle):
                api = self.leftover(refreshed)
                api.refresh_parents = [HEAD1, "e" * 40]
                real = api.call
                api.call = lambda m, p, body=None: (500, {}) if needle in p else real(m, p, body)
                with mock.patch.object(sc, "READ_RETRY_DELAYS", (0, 0, 0)):
                    code, lines = self.sweep(api)
                self.assertEqual(code, 3, lines)
                self.assertIn("could not be read", lines[0])
                self.assert_untouched(api)

    def test_the_commit_a_probe_builds_is_accepted(self):
        api = FakeApi()
        probe = sc.StrictCanary(api, REPO, run_id="7-1", poll_timeout=6.0, sleep=lambda _s: None, monotonic=Clock())
        self.assertEqual(probe.run(), 0)
        left = self.leftover(message=api.marker_commits[0]["message"], text=api.trees[0]["tree"][0]["content"])
        code, lines = self.sweep(left)
        self.assertEqual(code, 0, lines)

    def test_a_run_that_left_nothing_is_done(self):
        api = self.leftover()
        code, lines = self.sweep(api, "50000000000-1")
        self.assertEqual(code, 0, lines)
        self.assert_untouched(api)
        code, lines = self.sweep(api, "7")  # the id GitHub shows, without the attempt
        self.assertEqual(code, 1, lines)
        self.assertIn("--sweep 7-1", lines[0])
        self.assert_untouched(api)

    # PR #311 is kept on purpose: nothing but its own run id on the command line may reach it.
    def test_no_ordinary_run_and_no_listing_touches_a_leftover(self):
        kept = "canary/strict-probe-50863856858-1"
        api = FakeApi(existing_refs=(f"refs/heads/{kept}",))
        _, code = run_probe(api)
        self.assertEqual(code, 0)
        self.assertEqual([c for c in api.calls if kept in str(c)], [])

        class Listing:
            calls = []

            def call(self, method, path, body=None):
                self.calls.append(method)
                return 200, [{"ref": f"refs/heads/{kept}"}, {"ref": "refs/heads/canary/strict-probe-\u202e"}]
        code, lines = sc.list_leftovers(Listing(), REPO)
        self.assertEqual((code, Listing.calls), (0, ["GET"]))
        self.assertIn("--sweep 50863856858-1", "\n".join(lines))
        self.assertTrue("\n".join(lines).isascii())
        with contextlib.redirect_stderr(io.StringIO()):
            for argv in (["--sweep"], ["--sweep", "all", "--list-leftovers"]):
                with self.assertRaises(SystemExit):
                    sc.main(argv)
            for value in ("*", "", "50863856858-1/../x"):
                self.assertEqual(sc.main(["--sweep", value]), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
