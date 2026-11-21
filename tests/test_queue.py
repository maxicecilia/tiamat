from types import SimpleNamespace

import pytest

from api import queue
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


def _review(login, state):
    return {"user": {"login": login}, "state": state}


# --- classify ---------------------------------------------------------------------------


def test_others_prs_are_pending():
    assert queue.classify(_pr("ann"), ME) == "pending"


def test_ghost_author_is_someone_else():
    assert queue.classify(_pr(author={"login": None, "bot": False}), ME) == "pending"
    assert queue.classify(_pr(author=None), ME) == "pending"


@pytest.mark.parametrize("login", ["ann", ME])
def test_drafts_never_show(login):
    assert queue.classify(_pr(login, draft=True), ME) is None


@pytest.mark.parametrize(
    "login, bot",
    [
        ("dependabot", False),
        ("dependabot[bot]", True),
        ("app/dependabot", False),
        ("dependabot-preview", True),
    ],
)
def test_dependabot_is_excluded(login, bot):
    assert queue.is_dependabot({"login": login, "bot": bot})
    assert queue.classify(_pr(login, bot), ME) is None


def test_non_bot_dependabot_lookalike_is_a_person():
    assert queue.classify(_pr("dependabot-fan"), ME) == "pending"


def test_mine_means_the_default_token_user_not_the_org_viewer():
    # A PR by an org token's service account is someone else's.
    assert queue.classify(_pr("acme-bot-svc"), ME) == "pending"


def test_my_pr_without_activity_shows_nowhere():
    assert (
        queue.classify(_pr(reviews=[], unresolved_threads=0, issue_comment_authors=[]), ME) is None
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
def test_my_pr_with_feedback_is_commented(details):
    assert queue.classify(_pr(**details), ME) == "mine_commented"


def test_ghost_commenters_do_not_count():
    pr = _pr(reviews=[_review(None, "COMMENTED")], issue_comment_authors=[None])
    assert queue.classify(pr, ME) is None


def test_my_own_comments_do_not_count():
    pr = _pr(reviews=[_review(ME, "COMMENTED")], issue_comment_authors=[ME])
    assert queue.classify(pr, ME) is None


def test_approved_wins_even_with_open_threads():
    pr = _pr(
        reviews=[_review("ann", "APPROVED")], unresolved_threads=2, issue_comment_authors=["bob"]
    )
    assert queue.classify(pr, ME) == "mine_approved"


def test_later_changes_requested_undoes_approval():
    pr = _pr(reviews=[_review("ann", "APPROVED"), _review("bob", "CHANGES_REQUESTED")])
    assert queue.classify(pr, ME) == "mine_commented"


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


def _listing(*pulls, allowed=ALL, truncated=False):
    return {"allowed": allowed, "pulls": list(pulls), "truncated": truncated}


@pytest.fixture
def github(monkeypatch):
    """Fake pass 1 / pass 2. `state["repos"]` maps repo -> listing; `state["fail"]` maps
    repo -> exception raised by any chunk containing it."""
    state = {"repos": {}, "details": {}, "fail": {}, "details_fail": None, "calls": []}
    monkeypatch.setattr(gh, "is_configured", lambda: True)
    monkeypatch.setattr(gh, "token_login", lambda repo: ME)

    def list_open_pulls(repos):
        state["calls"].append(list(repos))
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


def _details(reviews=(), threads=0, comments=(), state="clean"):
    return {
        "mergeable_state": state,
        "reviews": list(reviews),
        "unresolved_threads": threads,
        "issue_comment_authors": list(comments),
        "details_truncated": False,
    }


def test_build_queue_sorts_rows_into_sections(github):
    github["repos"]["acme/api"] = _listing(
        _pr("ann", id="A1", number=1),
        _pr(ME, id="A2", number=2, base="main", head="release"),
        _pr(ME, id="A3", number=3),
        _pr("dependabot[bot]", True, id="A4", number=4),
        truncated=True,
    )
    github["details"] = {
        "A2": _details([_review("ann", "APPROVED")], threads=2),
        "A3": _details(comments=["bob"], state="blocked"),
    }
    out = queue.build_queue([_project(1, "acme/api", teams=["platform"])])
    assert out["me"] == ME
    assert [r["number"] for r in out["pending"]] == [1]
    assert [r["number"] for r in out["mine_commented"]] == [3]
    [approved] = out["mine_approved"]
    assert approved["number"] == 2
    assert approved["unresolved_threads"] == 2
    assert approved["approved_by"] == ["ann"]
    assert approved["release_flow"] is True
    assert approved["allowed_methods"] == ["merge"]
    assert approved["mergeable_state"] == "clean"
    assert approved["teams"] == ["platform"]
    assert out["mine_commented"][0]["allowed_methods"] == ["merge", "squash", "rebase"]
    assert out["truncated"] == [{"project_id": 1, "repo": "acme/api"}]
    assert out["errors"] == []


def test_one_failing_chunk_reports_each_of_its_repos(github, monkeypatch):
    monkeypatch.setattr(queue, "CHUNK", 2)
    github["repos"]["acme/c"] = _listing(_pr("ann", id="C1", number=7))
    github["fail"]["acme/a"] = gh.GitHubError("Bad gateway", 502)
    projects = [_project(1, "acme/a"), _project(2, "acme/b"), _project(3, "acme/c")]
    out = queue.build_queue(projects)
    assert sorted(map(sorted, github["calls"])) == [["acme/a", "acme/b"], ["acme/c"]]
    assert out["errors"] == [
        {"project_id": 1, "repo": "acme/a", "error": "Bad gateway"},
        {"project_id": 2, "repo": "acme/b", "error": "Bad gateway"},
    ]
    assert [r["repo"] for r in out["pending"]] == ["acme/c"]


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


def test_failed_details_stay_visible_as_unknown_and_never_approved(github):
    github["repos"]["acme/api"] = _listing(_pr(ME, id="A2", number=2), _pr("ann", id="A1"))
    github["details"] = {"A2": _details([_review("ann", "APPROVED")])}
    github["details_fail"] = gh.GitHubError("Something went wrong", 502)
    out = queue.build_queue([_project(1, "acme/api")])
    assert out["mine_approved"] == []
    [row] = out["mine_commented"]
    assert row["number"] == 2
    assert row["mergeable_state"] == "unknown" and row["details_error"] is True
    assert out["pending"][0]["details_error"] is False
    assert out["errors"] == [
        {
            "project_id": 1,
            "repo": "acme/api",
            "error": "Could not read reviews: Something went wrong",
        }
    ]


def test_details_missing_from_answer_count_as_failed(github):
    # A2 comes back; A3 is a null node in GitHub's partial answer.
    github["repos"]["acme/api"] = _listing(_pr(ME, id="A2", number=2), _pr(ME, id="A3", number=3))
    github["details"] = {"A2": _details([_review("ann", "APPROVED")])}
    out = queue.build_queue([_project(1, "acme/api")])
    assert [r["number"] for r in out["mine_approved"]] == [2]
    assert out["mine_approved"][0]["details_error"] is False
    [row] = out["mine_commented"]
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

PENDING_KEYS = {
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
}


def test_pr_queue_endpoint(client, github):
    github["repos"]["acme/api"] = _listing(
        _pr("ann", id="A1", number=1),
        _pr(ME, id="A2", number=2),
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
    [pending] = out["pending"]
    assert PENDING_KEYS <= pending.keys()
    assert pending["repo"] == "acme/api" and pending["author"] == {"login": "ann", "bot": False}
    assert pending["review_decision"] == "review_required"
    [commented] = out["mine_commented"]
    assert PENDING_KEYS | {"unresolved_threads"} <= commented.keys()
    assert commented["changes_requested_by"] == ["bob"] and commented["unresolved_threads"] == 1
    assert [r["number"] for r in out["mine_approved"]] == [2]
    assert {"fetched_at", "me", "errors", "truncated"} <= out.keys()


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
