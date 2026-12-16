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
    positive (refused before any call; the CLI exits 2), and no sleep runs past
    the deadline;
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

import importlib.util
import io
import unittest
import urllib.error
import urllib.request
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("strict_canary", TOOLS / "strict_canary.py")
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)

REPO = "o/r"
TIP = "a" * 40
BASE = "b" * 40
HEAD1 = "1" * 40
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
            return 200, [{"sha": TIP}, {"sha": "f" * 40}, {"sha": BASE}]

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
            parents = {HEAD2: self.refresh_parents, HEAD1: [BASE]}.get(sha, [])
            raw = [{"sha": parent} for parent in parents]
            if sha == HEAD2 and self.refresh_parents_raw is not None:
                raw = self.refresh_parents_raw
            return 200, {"sha": sha, "tree": {"sha": "7" * 40}, "parents": raw}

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


def run_probe_clocked(api: FakeApi) -> tuple[sc.StrictCanary, int, SleepClock]:
    clock = SleepClock()
    canary = sc.StrictCanary(
        api,
        REPO,
        run_id="test-run",
        poll_timeout=6.0,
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
        class FailingList(FakeApi):
            def call(self, method, path, body=None):
                if method == "GET" and path.split("?")[0].endswith(f"/commits/{HEAD1}/check-runs"):
                    self.calls.append((method, path, body))
                    return 502, {}
                return super().call(method, path, body)

        api = FailingList()
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn(f"GET commits/{HEAD1[:7]}/check-runs -> HTTP 502", canary.failure)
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

        # 127.0.0.1:9 refuses connections, so a probe that did start would end in
        # a transport error (exit 1), never touch a real API, and never hang.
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
        api = FakeApi(ref_lag=None, ref_lag_status=500)
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertTrue(canary.failure.startswith(
            "GET git/ref/heads/canary/strict-probe-test-run -> HTTP 500"), canary.failure)
        self.assertEqual(clock.sleeps, [], "no retry in the probe, and cleanup's read stops at once on a 500")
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
                    return 502, {}
                return super().call(method, path, body)

        api = Broken()
        canary, code, clock = run_probe_clocked(api)
        self.assertEqual(code, 1)
        self.assertIn("HTTP 502", canary.failure)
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
