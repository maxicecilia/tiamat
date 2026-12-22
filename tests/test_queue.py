from types import SimpleNamespace

import pytest
import requests

from api import pulls, queue
from services import github_api as gh

ME = "me"
ALL = {"merge": True, "squash": True, "rebase": True}


def _pr(login=ME, bot=False, **over):
    return {
        "id": "PR_1",
        "number": 1,
        "title": "Add thing",
        "url": "https://github.com/acme/api/pull/1",
        "draft": False,
        "created_at": "2026-11-01T10:00:00Z",
        "base": "main",
        "head": "feature/x",
        "head_sha": "sha1",
        "review_decision": "review_required",
        "last_activity": {"login": "bob", "at": "2026-11-02T10:00:00Z", "kind": "comment"},
        "author": {"login": login, "bot": bot},
    } | over


def _caused_by(exc, cause):
    exc.__cause__ = cause
    return exc


def _review(login, state):
    return {"user": {"login": login}, "state": state}


# --- classify ---------------------------------------------------------------------------


def test_others_prs_are_other_open_prs():
    assert queue.classify(_pr("ann"), ME) == "others"


def test_ghost_author_is_someone_else():
    assert queue.classify(_pr(author={"login": None, "bot": False}), ME) == "others"
    assert queue.classify(_pr(author=None), ME) == "others"


def test_review_requested_from_me_needs_my_review():
    pr = _pr("ann", requested_reviewers=["bob", ME], participants=[ME])
    assert queue.classify(pr, ME) == "needs_review"
    # A team request doesn't say whether I'm in that team.
    assert queue.classify(_pr("ann", requested_teams=[ME]), ME) == "others"


def test_others_pr_i_took_part_in_is_reviewed_by_me():
    assert queue.classify(_pr("ann", participants=["bob", ME]), ME) == "reviewed"


def test_drafts_are_classified_like_any_pr():
    assert queue.classify(_pr("ann", draft=True), ME) == "others"
    pr = _pr(draft=True, reviews=[], unresolved_threads=0, issue_comment_authors=[])
    assert queue.classify(pr, ME) == "mine_waiting"


def test_approved_draft_needs_my_action_not_a_merge():
    assert queue.classify(_pr(draft=True, review_decision="approved"), ME) == "mine_action"


@pytest.mark.parametrize(
    "login, bot",
    [
        ("dependabot", False),
        ("dependabot[bot]", True),
        ("app/dependabot", False),
        ("dependabot-preview", True),
    ],
)
def test_dependabot_is_a_bot(login, bot):
    assert queue.is_dependabot({"login": login, "bot": bot})
    assert queue.is_bot({"login": login, "bot": bot})
    assert queue.classify(_pr(login, bot), ME) == "others"


def test_non_bot_dependabot_lookalike_is_a_person():
    assert not queue.is_bot({"login": "dependabot-fan", "bot": False})
    assert queue.is_bot({"login": "renovate", "bot": True})


def test_mine_means_the_default_token_user_not_the_org_viewer():
    # A PR by an org token's service account is someone else's.
    assert queue.classify(_pr("acme-bot-svc"), ME) == "others"


def test_my_pr_without_feedback_is_waiting():
    assert (
        queue.classify(_pr(reviews=[], unresolved_threads=0, issue_comment_authors=[]), ME)
        == "mine_waiting"
    )


@pytest.mark.parametrize(
    "details",
    [
        {"reviews": [_review("bob", "CHANGES_REQUESTED")]},
        {"unresolved_threads": 1},
        {"reviews": [_review("bob", "COMMENTED")]},
        {"issue_comment_authors": ["bob"]},
    ],
    ids=["changes-requested", "unresolved-thread", "comment-only-review", "issue-comment"],
)
def test_my_pr_with_feedback_needs_my_action(details):
    assert queue.classify(_pr(**details), ME) == "mine_action"


def test_ghost_commenters_do_not_count():
    pr = _pr(reviews=[_review(None, "COMMENTED")], issue_comment_authors=[None])
    assert queue.classify(pr, ME) == "mine_waiting"


def test_my_own_comments_do_not_count():
    pr = _pr(reviews=[_review(ME, "COMMENTED")], issue_comment_authors=[ME])
    assert queue.classify(pr, ME) == "mine_waiting"


def test_ready_follows_review_decision_even_with_open_threads():
    pr = _pr(
        review_decision="approved",
        reviews=[_review("ann", "APPROVED")],
        unresolved_threads=2,
        issue_comment_authors=["bob"],
    )
    assert queue.classify(pr, ME) == "mine_ready"


def test_one_approval_is_not_ready_when_more_reviews_are_required():
    # E.g. two approvals or a code owner required: GitHub still says REVIEW_REQUIRED.
    pr = _pr(review_decision="review_required", reviews=[_review("ann", "APPROVED")])
    assert queue.classify(pr, ME) == "mine_waiting"


def test_without_a_review_decision_one_approval_is_ready():
    pr = _pr(review_decision=None, reviews=[_review("ann", "APPROVED")])
    assert queue.classify(pr, ME) == "mine_ready"


def test_without_a_review_decision_changes_requested_undoes_approval():
    pr = _pr(
        review_decision=None,
        reviews=[_review("ann", "APPROVED"), _review("bob", "CHANGES_REQUESTED")],
    )
    assert queue.classify(pr, ME) == "mine_action"


# --- allowed methods --------------------------------------------------------------------


def test_release_flow_allows_merge_commit_only():
    assert queue.allowed_methods(True, ALL) == (["merge"], None)
    assert queue.allowed_methods(True, ALL | {"merge": False}) == (
        [],
        "Repo disallows merge commits",
    )


def test_other_prs_get_the_repo_subset():
    assert queue.allowed_methods(False, ALL) == (["merge", "squash", "rebase"], None)
    assert queue.allowed_methods(False, {"merge": False, "squash": True, "rebase": False}) == (
        ["squash"],
        None,
    )
    assert queue.allowed_methods(False, {}) == ([], "Repo allows no merge method")


# --- build_queue ------------------------------------------------------------------------


def _project(pid, repo, base="main", head="release", teams=()):
    return SimpleNamespace(
        id=pid,
        name=repo.split("/")[1],
        repo=repo,
        base_branch=base,
        head_branch=head,
        teams=[SimpleNamespace(name=t) for t in teams],
    )


def _listing(*pulls, allowed=ALL, cursor=None, error=None):
    out = {"allowed": allowed, "pulls": list(pulls), "cursor": cursor}
    return out | {"error": error} if error else out


@pytest.fixture
def github(monkeypatch):
    """Fake pass 1 / pass 2. `state["repos"]` maps repo -> first page and `state["pages"]`
    (repo, cursor) -> a later one (a listing, or an exception for that query);
    `state["fail"]` maps repo -> exception raised by any first-page chunk containing it."""
    state = {"repos": {}, "pages": {}, "details": {}, "fail": {}, "details_fail": None, "calls": []}
    monkeypatch.setattr(gh, "is_configured", lambda: True)
    monkeypatch.setattr(gh, "token_login", lambda repo: ME)

    def list_open_pulls(repos, cursors=None):
        state["calls"].append(list(repos))
        if cursors:
            pages = {r: state["pages"][(r, cursors[r])] for r in repos}
            for page in pages.values():
                if isinstance(page, Exception):
                    raise page
            return {"viewer": "svc", "repos": pages}
        for repo in repos:
            if repo in state["fail"]:
                raise state["fail"][repo]
        return {"viewer": "svc", "repos": {r: state["repos"].get(r, _listing()) for r in repos}}

    def pull_details(ids, repo):
        if state["details_fail"]:
            raise state["details_fail"]
        return {i: state["details"][i] for i in ids if i in state["details"]}

    monkeypatch.setattr(gh, "list_open_pulls", list_open_pulls)
    monkeypatch.setattr(gh, "pull_details", pull_details)
    return state


def _details(reviews=(), threads=0, comments=(), state="clean", feedback=None, commit_at=None):
    return {
        "mergeable_state": state,
        "reviews": list(reviews),
        "unresolved_threads": threads,
        "issue_comment_authors": list(comments),
        "latest_feedback_by": feedback or {},
        "last_commit_at": commit_at,
        "details_truncated": False,
    }


def test_others_prs_with_commits_since_my_feedback_need_my_review(github):
    mine_then_commit = {"feedback": {ME: "2026-11-03T10:00:00Z"}, "commit_at": "2026-11-04T10:00:00Z"}
    github["repos"]["acme/api"] = _listing(
        _pr("ann", id="B1", number=1, participants=[ME]),
        _pr("ann", id="B2", number=2, participants=[ME]),
        _pr("ann", id="B3", number=3, participants=[ME]),
        _pr("ann", id="B4", number=4, participants=["bob"]),
        _pr("dependabot[bot]", True, id="B5", number=5, participants=[ME]),
        _pr("ann", id="B6", number=6, participants=[ME], draft=True),
    )
    github["details"] = {
        "B1": _details(**mine_then_commit),
        "B2": _details(feedback={ME: "2026-11-05T10:00:00Z"}, commit_at="2026-11-04T10:00:00Z"),
        "B3": _details([_review("bob", "APPROVED")], **mine_then_commit),
        "B4": _details(**mine_then_commit),
        "B5": _details(**mine_then_commit),
        "B6": _details(**mine_then_commit),
    }
    out = queue.build_queue([_project(1, "acme/api")])
    assert [r["number"] for r in out["needs_review"]] == [1, 5, 6]
    assert [r["number"] for r in out["reviewed"]] == [2, 3]
    assert [r["number"] for r in out["others"]] == [4]
    flags = {r["number"]: (r["draft"], r["is_bot"]) for r in out["needs_review"]}
    assert flags == {1: (False, False), 5: (False, True), 6: (True, False)}
    assert out["errors"] == []


def test_followed_pr_with_failed_details_stays_reviewed_and_is_reported(github):
    github["repos"]["acme/api"] = _listing(_pr("ann", id="B1", participants=[ME]))
    github["details_fail"] = gh.GitHubError("Bad gateway", 502)
    out = queue.build_queue([_project(1, "acme/api")])
    assert [r["number"] for r in out["reviewed"]] == [1]
    assert out["needs_review"] == []
    assert out["errors"] == [
        {"project_id": 1, "repo": "acme/api", "error": "Could not read reviews: Bad gateway"}
    ]


def test_rows_carry_ci_size_labels_and_review_requests(github):
    github["repos"]["acme/api"] = _listing(
        _pr(
            "ann",
            id="A1",
            ci_state="failure",
            additions=12,
            deletions=3,
            labels=["bug"],
            requested_reviewers=[ME],
            requested_teams=["platform"],
        )
    )
    [row] = queue.build_queue([_project(1, "acme/api")])["needs_review"]
    assert row["ci_state"] == "failure"
    assert (row["additions"], row["deletions"], row["labels"]) == (12, 3, ["bug"])
    assert (row["requested_reviewers"], row["requested_teams"]) == ([ME], ["platform"])


def test_build_queue_sorts_rows_into_sections(github, monkeypatch):
    github["repos"]["acme/api"] = _listing(
        _pr("ann", id="A1", number=1),
        _pr(ME, id="A2", number=2, base="main", head="release", review_decision="approved"),
        _pr(ME, id="A3", number=3),
        _pr("dependabot[bot]", True, id="A4", number=4),
        _pr(ME, id="A5", number=5),
        cursor="next",
    )
    monkeypatch.setattr(queue, "MAX_PAGES", 1)
    github["details"] = {
        "A2": _details([_review("ann", "APPROVED")], threads=2),
        "A3": _details(comments=["bob"], state="blocked"),
        "A5": _details(),
    }
    out = queue.build_queue([_project(1, "acme/api", teams=["platform"])])
    assert out["me"] == ME
    assert [r["number"] for r in out["others"]] == [1, 4]
    assert [r["number"] for r in out["mine_action"]] == [3]
    assert [r["number"] for r in out["mine_waiting"]] == [5]
    [approved] = out["mine_ready"]
    assert approved["number"] == 2
    assert approved["unresolved_threads"] == 2
    assert approved["approved_by"] == ["ann"]
    assert approved["release_flow"] is True
    assert approved["allowed_methods"] == ["merge"]
    assert approved["mergeable_state"] == "clean"
    assert approved["teams"] == ["platform"]
    assert out["mine_action"][0]["allowed_methods"] == ["merge", "squash", "rebase"]
    assert out["truncated"] == [{"project_id": 1, "repo": "acme/api"}]
    assert out["errors"] == []


def test_one_failing_chunk_reports_each_of_its_repos(github, monkeypatch):
    monkeypatch.setattr(queue, "CHUNK", 2)
    github["repos"]["acme/c"] = _listing(_pr("ann", id="C1", number=7))
    github["fail"]["acme/a"] = gh.GitHubError("Bad credentials", 401)
    projects = [_project(1, "acme/a"), _project(2, "acme/b"), _project(3, "acme/c")]
    out = queue.build_queue(projects)
    assert sorted(map(sorted, github["calls"])) == [["acme/a", "acme/b"], ["acme/c"]]
    assert out["errors"] == [
        {"project_id": 1, "repo": "acme/a", "error": "Bad credentials"},
        {"project_id": 2, "repo": "acme/b", "error": "Bad credentials"},
    ]
    assert [r["repo"] for r in out["others"]] == ["acme/c"]


@pytest.mark.parametrize(
    "exc",
    [
        gh.GitHubError("Bad gateway", 502),
        _caused_by(gh.GitHubUncertain("No response from GitHub"), requests.ReadTimeout()),
        gh.GitHubError("GraphQL: Something went wrong while executing your query"),
    ],
    ids=["502", "read-timeout", "graphql-timeout"],
)
def test_timed_out_chunk_is_split_until_only_the_bad_repo_fails(github, monkeypatch, exc):
    monkeypatch.setattr(queue, "CHUNK", 4)
    github["repos"]["acme/b"] = _listing(_pr("ann", id="B1", number=1))
    github["repos"]["acme/d"] = _listing(_pr("ann", id="D1", number=2))
    github["fail"]["acme/a"] = exc
    projects = [_project(i, f"acme/{r}") for i, r in enumerate("abcd", 1)]
    out = queue.build_queue(projects)
    assert github["calls"] == [
        ["acme/a", "acme/b", "acme/c", "acme/d"],
        ["acme/a", "acme/b"],
        ["acme/a"],
        ["acme/b"],
        ["acme/c", "acme/d"],
    ]
    assert out["errors"] == [{"project_id": 1, "repo": "acme/a", "error": str(exc)}]
    assert sorted(r["number"] for r in out["others"]) == [1, 2]


@pytest.mark.parametrize(
    "exc",
    [
        gh.GitHubRateLimited("Rate limited by GitHub", 403),
        _caused_by(gh.GitHubUncertain("No response from GitHub"), requests.ConnectionError()),
        _caused_by(gh.GitHubError("Could not reach GitHub: timeout"), requests.ConnectTimeout()),
    ],
    ids=["rate-limited", "connection-error", "connect-timeout"],
)
def test_unreachable_or_rate_limited_chunk_is_not_split(github, monkeypatch, exc):
    monkeypatch.setattr(queue, "CHUNK", 2)
    github["fail"]["acme/a"] = exc
    with pytest.raises(type(exc)):
        queue.build_queue([_project(1, "acme/a"), _project(2, "acme/b")])
    assert github["calls"] == [["acme/a", "acme/b"]]


def test_open_prs_are_paged_past_the_first_page(github):
    github["repos"]["acme/api"] = _listing(_pr("ann", id="P1", number=1), cursor="c1")
    github["repos"]["acme/web"] = _listing(_pr("ann", id="W1", number=9))
    github["pages"][("acme/api", "c1")] = _listing(
        _pr("ann", id="P1", number=1), _pr("bob", id="P2", number=2), cursor="c2"
    )
    github["pages"][("acme/api", "c2")] = _listing(_pr("cat", id="P3", number=3))
    out = queue.build_queue([_project(1, "acme/api"), _project(2, "acme/web")])
    assert github["calls"][1:] == [["acme/api"], ["acme/api"]]
    assert sorted(r["number"] for r in out["others"]) == [1, 2, 3, 9]
    assert out["truncated"] == [] and out["errors"] == []


def test_paging_stops_at_max_pages_as_truncated(github, monkeypatch):
    monkeypatch.setattr(queue, "MAX_PAGES", 2)
    github["repos"]["acme/api"] = _listing(_pr("ann", id="P1", number=1), cursor="c1")
    github["pages"][("acme/api", "c1")] = _listing(_pr("ann", id="P2", number=2), cursor="c2")
    out = queue.build_queue([_project(1, "acme/api")])
    assert [r["number"] for r in out["others"]] == [1, 2]
    assert out["truncated"] == [{"project_id": 1, "repo": "acme/api"}]


def test_failed_later_page_keeps_earlier_prs_and_reports_both(github):
    github["repos"]["acme/api"] = _listing(_pr("ann", id="P1", number=1), cursor="c1")
    github["pages"][("acme/api", "c1")] = gh.GitHubError("Bad gateway", 502)
    out = queue.build_queue([_project(1, "acme/api")])
    assert [r["number"] for r in out["others"]] == [1]
    assert out["truncated"] == [{"project_id": 1, "repo": "acme/api"}]
    assert out["errors"] == [
        {"project_id": 1, "repo": "acme/api", "error": "Could not load more open PRs: Bad gateway"}
    ]
    assert len(github["calls"]) == 2


def test_partly_readable_repo_shows_its_prs_and_an_error(github):
    github["repos"]["acme/api"] = _listing(
        _pr("ann", id="P1", number=1), error="1 open PR not shown: Timeout"
    )
    out = queue.build_queue([_project(1, "acme/api")])
    assert [r["number"] for r in out["others"]] == [1]
    assert out["errors"] == [
        {"project_id": 1, "repo": "acme/api", "error": "1 open PR not shown: Timeout"}
    ]


def test_projects_sharing_a_repo_share_its_prs(github):
    github["repos"]["acme/mono"] = _listing(
        _pr("ann", id="M1", number=1, base="main", head="feature/x"),
        _pr("ann", id="M2", number=2, base="main", head="release-web"),
    )
    api = _project(1, "acme/mono", head="release-api", teams=["platform"])
    web = _project(2, "acme/mono", head="release-web", teams=["web", "platform"])
    api.name, web.name = "mono-api", "mono-web"
    out = queue.build_queue([api, web])
    assert github["calls"] == [["acme/mono"]]
    plain, release = sorted(out["others"], key=lambda r: r["number"])
    assert plain["project_names"] == release["project_names"] == ["mono-api", "mono-web"]
    assert plain["teams"] == ["platform", "web"]
    assert (plain["project_id"], plain["release_flow"]) == (1, False)
    assert (release["project_id"], release["release_flow"]) == (2, True)
    assert release["allowed_methods"] == ["merge"]


def test_unreadable_repo_is_one_error(github):
    github["repos"]["acme/a"] = {"error": "Could not resolve to a Repository"}
    out = queue.build_queue([_project(1, "acme/a"), _project(2, "acme/b")])
    assert out["errors"] == [
        {"project_id": 1, "repo": "acme/a", "error": "Could not resolve to a Repository"}
    ]


def test_all_chunks_failing_raises(github, monkeypatch):
    monkeypatch.setattr(queue, "CHUNK", 1)
    github["fail"] = {
        "acme/a": gh.GitHubError("Bad gateway", 502),
        "acme/b": gh.GitHubUncertain("No response from GitHub"),
    }
    with pytest.raises(gh.GitHubUncertain):
        queue.build_queue([_project(1, "acme/a"), _project(2, "acme/b")])
    github["fail"] = {"acme/a": gh.GitHubError("Bad gateway", 502)}
    with pytest.raises(gh.GitHubError):
        queue.build_queue([_project(1, "acme/a")])


def test_failed_details_stay_visible_as_unknown_and_never_ready(github):
    github["repos"]["acme/api"] = _listing(
        _pr(ME, id="A2", number=2, review_decision="approved"), _pr("ann", id="A1")
    )
    github["details"] = {"A2": _details([_review("ann", "APPROVED")])}
    github["details_fail"] = gh.GitHubError("Something went wrong", 502)
    out = queue.build_queue([_project(1, "acme/api")])
    assert out["mine_ready"] == []
    [row] = out["mine_action"]
    assert row["number"] == 2
    assert row["mergeable_state"] == "unknown" and row["details_error"] is True
    assert out["others"][0]["details_error"] is False
    assert out["errors"] == [
        {
            "project_id": 1,
            "repo": "acme/api",
            "error": "Could not read reviews: Something went wrong",
        }
    ]


def test_details_missing_from_answer_count_as_failed(github):
    # A2 comes back; A3 is a null node in GitHub's partial answer.
    github["repos"]["acme/api"] = _listing(
        _pr(ME, id="A2", number=2, review_decision="approved"), _pr(ME, id="A3", number=3)
    )
    github["details"] = {"A2": _details([_review("ann", "APPROVED")])}
    out = queue.build_queue([_project(1, "acme/api")])
    assert [r["number"] for r in out["mine_ready"]] == [2]
    assert out["mine_ready"][0]["details_error"] is False
    [row] = out["mine_action"]
    assert (row["number"], row["mergeable_state"], row["details_error"]) == (3, "unknown", True)
    assert out["errors"] == [
        {
            "project_id": 1,
            "repo": "acme/api",
            "error": "Could not read reviews: PR not returned by GitHub",
        }
    ]


def test_unknown_token_user_raises(github, monkeypatch):
    monkeypatch.setattr(gh, "token_login", lambda repo: None)
    with pytest.raises(gh.GitHubError, match="GITHUB_TOKEN user"):
        queue.build_queue([_project(1, "acme/api")])


# --- GET /api/pr-queue ------------------------------------------------------------------

ROW_KEYS = {
    "repo",
    "project_name",
    "number",
    "title",
    "url",
    "author",
    "base",
    "head",
    "created_at",
    "approved_by",
    "changes_requested_by",
    "review_decision",
    "last_activity",
    "draft",
    "is_bot",
    "ci_state",
    "additions",
    "deletions",
    "labels",
    "requested_reviewers",
    "requested_teams",
}


def test_pr_queue_endpoint(client, github):
    github["repos"]["acme/api"] = _listing(
        _pr("ann", id="A1", number=1),
        _pr(ME, id="A2", number=2, review_decision="approved"),
        _pr(ME, id="A3", number=3),
    )
    github["repos"]["acme/web"] = _listing(_pr("bob", id="W1", number=5))
    github["details"] = {
        "A2": _details([_review("ann", "APPROVED")]),
        "A3": _details([_review("bob", "CHANGES_REQUESTED")], threads=1),
    }
    web = next(p for p in client.get("/api/projects").json() if p["repo"] == "acme/web")
    client.patch(f"/api/projects/{web['id']}", json={"archived": True})
    try:
        res = client.get("/api/pr-queue")
    finally:
        client.patch(f"/api/projects/{web['id']}", json={"archived": False})
    assert res.status_code == 200
    out = res.json()
    assert not any("acme/web" in call for call in github["calls"])
    [other] = out["others"]
    assert ROW_KEYS <= other.keys()
    assert other["repo"] == "acme/api" and other["author"] == {"login": "ann", "bot": False}
    assert other["review_decision"] == "review_required"
    [commented] = out["mine_action"]
    assert ROW_KEYS | {"unresolved_threads"} <= commented.keys()
    assert commented["changes_requested_by"] == ["bob"] and commented["unresolved_threads"] == 1
    assert [r["number"] for r in out["mine_ready"]] == [2]
    assert out["mine_waiting"] == []
    assert {"fetched_at", "me", "errors", "truncated", *queue.SECTIONS} <= out.keys()


def test_pr_queue_without_token_is_503(client, monkeypatch):
    monkeypatch.setattr(gh, "is_configured", lambda: False)
    assert client.get("/api/pr-queue").status_code == 503


@pytest.mark.parametrize(
    "exc, status",
    [(gh.GitHubUncertain("No response from GitHub"), 504), (gh.GitHubError("Bad", 502), 502)],
)
def test_pr_queue_all_chunks_failed(client, github, monkeypatch, exc, status):
    def fail(repos):
        raise exc

    monkeypatch.setattr(gh, "list_open_pulls", fail)
    assert client.get("/api/pr-queue").status_code == status


# --- cache ------------------------------------------------------------------------------


@pytest.fixture
def builds(monkeypatch):
    calls = []

    def build(projects):
        calls.append([p.repo for p in projects])
        return {"fetched_at": f"build {len(calls)}", "mine_ready": [], "others": []}

    monkeypatch.setattr(queue, "build_queue", build)
    return calls


def test_queue_is_cached_until_refresh_or_expiry(builds, monkeypatch):
    projects = [_project(1, "acme/api")]
    assert queue.cached_queue(projects)["fetched_at"] == "build 1"
    assert queue.cached_queue(projects)["fetched_at"] == "build 1"
    assert queue.cached_queue(projects, refresh=True)["fetched_at"] == "build 2"
    assert queue.cached_queue([_project(1, "acme/api", head="develop")])["fetched_at"] == "build 3"
    clock = queue.time.monotonic() + queue.CACHE_TTL + 1
    monkeypatch.setattr(queue.time, "monotonic", lambda: clock)
    assert queue.cached_queue([_project(1, "acme/api", head="develop")])["fetched_at"] == "build 4"


def test_concurrent_requests_share_one_build(monkeypatch):
    import threading

    started, release, calls = threading.Event(), threading.Event(), []

    def slow_build(projects):
        calls.append(1)
        started.set()
        release.wait(5)
        return {"fetched_at": "once"}

    monkeypatch.setattr(queue, "build_queue", slow_build)
    projects = [_project(1, "acme/api")]
    results = []
    first = threading.Thread(target=lambda: results.append(queue.cached_queue(projects)))
    first.start()
    started.wait(5)
    second = threading.Thread(target=lambda: results.append(queue.cached_queue(projects, True)))
    second.start()
    release.set()
    first.join(5)
    second.join(5)
    assert results == [{"fetched_at": "once"}] * 2
    assert calls == [1]


def test_failed_build_is_not_cached(monkeypatch):
    outcomes = [gh.GitHubError("Bad", 502), {"fetched_at": "ok"}]

    def build(projects):
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(queue, "build_queue", build)
    with pytest.raises(gh.GitHubError):
        queue.cached_queue([_project(1, "acme/api")])
    assert queue.cached_queue([_project(1, "acme/api")]) == {"fetched_at": "ok"}


def test_project_changes_invalidate_the_cache(client, builds):
    client.get("/api/pr-queue")
    client.get("/api/pr-queue")
    assert len(builds) == 1
    api = next(p for p in client.get("/api/projects").json() if p["repo"] == "acme/api")
    client.patch(f"/api/projects/{api['id']}", json={"description": "touched"})
    client.get("/api/pr-queue")
    assert len(builds) == 2
    assert client.get("/api/pr-queue?refresh=1").json()["fetched_at"] == "build 3"


def test_merged_pr_leaves_the_cached_queue_at_once(client, monkeypatch):
    api = next(p for p in client.get("/api/projects").json() if p["repo"] == "acme/api")
    rows = [
        {"repo": "acme/api", "number": 9, "project_id": api["id"]},
        {"repo": "acme/web", "number": 9, "project_id": 0},
    ]
    built = []
    monkeypatch.setattr(
        queue, "build_queue", lambda p: built.append(1) or {"fetched_at": "t", "mine_ready": rows}
    )
    monkeypatch.setattr(gh, "is_configured", lambda: True)
    monkeypatch.setattr(
        pulls, "merge", lambda *a: {"merged": True, "sha": "s", "url": "u", "number": 9}
    )
    assert len(client.get("/api/pr-queue").json()["mine_ready"]) == 2
    res = client.post(f"/api/projects/{api['id']}/pulls/9/merge", json={"sha": "abc"})
    assert res.status_code == 200
    out = client.get("/api/pr-queue").json()
    assert out["mine_ready"] == [rows[1]]
    assert out["fetched_at"] == "t"
    assert len(built) == 1
