import pytest

from api import pulls
from services import github_api as gh
from services.slack import SlackService


@pytest.fixture
def fake(client, monkeypatch):
    """Fake GitHub compare/PR calls and Slack (never post for real)."""
    state = {"ahead": {}, "open": {}, "created": [], "slack": [], "fail": {}}
    monkeypatch.setattr(gh, "is_configured", lambda: True)

    def compare(repo, base, head, max_commits=50):
        if repo in state["fail"]:
            raise gh.GitHubError(state["fail"][repo], 404)
        n = state["ahead"].get(repo, 0)
        commits = [
            {"sha": f"c{i}", "message": f"commit {i}", "author": "dev", "date": None, "url": None}
            for i in range(n)
        ][:max_commits]
        return {"ahead_by": n, "behind_by": 0, "compare_url": f"cmp/{repo}", "commits": commits}

    def create(repo, base, head):
        if repo in state["open"]:
            return state["open"][repo], False
        url = f"https://github.com/{repo}/pull/1"
        state["created"].append((repo, base, head))
        return url, True

    def send(message, **kw):
        state["slack"].append((message, kw))
        return True

    monkeypatch.setattr(gh, "compare_branches", compare)
    monkeypatch.setattr(gh, "find_open_pull_request", lambda repo, b, h: state["open"].get(repo))

    def open_pr(repo, base, head):
        url = state["open"].get(repo)
        return {"number": int(url.rsplit("/", 1)[1]), "html_url": url} if url else None

    def status(repo, number):
        return _status(number) | state["status"].get(repo, {})

    monkeypatch.setattr(gh, "open_pull_request", open_pr)
    monkeypatch.setattr(gh, "pull_request_status", status)
    state["status"] = {}
    monkeypatch.setattr(gh, "create_pull_request", create)
    monkeypatch.setattr(SlackService, "send_message", staticmethod(send))
    monkeypatch.setattr(SlackService, "is_configured", staticmethod(lambda: True))
    return state


def _status(number, **over):
    return {
        "number": number,
        "url": f"https://github.com/acme/api/pull/{number}",
        "title": "Merge release into main",
        "state": "open",
        "draft": False,
        "base": "main",
        "head": "release",
        "head_sha": "abc123",
        "mergeable": True,
        "mergeable_state": "clean",
        "approved": False,
        "approved_by": [],
        "changes_requested_by": [],
    } | over


def _t(ids, base="main", head="release"):
    return [{"project_id": i, "base": base, "head": head} for i in ids]


def _ids(client, *repos):
    by_repo = {p["repo"]: p for p in client.get("/api/projects").json()}
    return [by_repo[r]["id"] for r in repos]


def test_check_reports_pending_commits_and_open_prs(client, fake):
    fake["ahead"] = {"acme/api": 3}
    fake["open"] = {"acme/api": "https://github.com/acme/api/pull/9"}
    fake["fail"] = {"acme/worker": "Not Found"}
    rows = {r["repo"]: r for r in client.post("/api/pending", json={}).json()}
    assert rows["acme/api"]["ahead_by"] == 3
    assert len(rows["acme/api"]["commits"]) == 3
    assert rows["acme/api"]["open_pr_url"].endswith("/pull/9")
    assert rows["acme/api"]["base"] == "main" and rows["acme/api"]["head"] == "release"
    assert rows["acme/web"]["ahead_by"] == 0
    assert rows["acme/web"]["open_pr_url"] is None
    assert rows["acme/worker"]["error"].startswith("Branch 'release' or 'main' not found")


def test_check_with_branch_override(client, fake):
    [pid] = _ids(client, "acme/api")
    [row] = client.post(
        "/api/pending", json={"project_ids": [pid], "base": "release", "head": "develop"}
    ).json()
    assert (row["base"], row["head"]) == ("release", "develop")


def test_create_prs_groups_slack_by_audience(client, fake):
    # acme/web carries the "frontend" tag from FE_REPOSITORIES.
    fake["ahead"] = {"acme/api": 2, "acme/web": 1, "acme/worker": 4}
    fake["open"] = {"acme/worker": "https://github.com/acme/worker/pull/5"}
    ids = _ids(client, "acme/api", "acme/web", "acme/worker")
    out = client.post("/api/pull-requests", json={"targets": _t(ids), "notify_slack": True}).json()
    status = {r["repo"]: r["status"] for r in out["results"]}
    assert status == {"acme/api": "created", "acme/web": "created", "acme/worker": "exists"}
    assert sorted(c[0] for c in fake["created"]) == ["acme/api", "acme/web"]

    messages = {("fe" if kw["tag_fe_developers"] else "be"): m for m, kw in fake["slack"]}
    assert messages == {
        "fe": "A new PR has been created for acme/web:\nhttps://github.com/acme/web/pull/1",
        "be": "A new PR has been created for acme/api:\nhttps://github.com/acme/api/pull/1",
    }
    assert out["slack"]["sent"] == [
        {"audience": "frontend", "ok": True},
        {"audience": "backend", "ok": True},
    ]


def test_create_prs_skips_repos_without_changes_and_can_skip_slack(client, fake):
    fake["ahead"] = {"acme/api": 1}
    ids = _ids(client, "acme/api", "acme/web")
    out = client.post("/api/pull-requests", json={"targets": _t(ids)}).json()
    assert {r["repo"]: r["status"] for r in out["results"]} == {
        "acme/api": "created",
        "acme/web": "no_changes",
    }
    assert fake["slack"] == []


def test_create_prs_reports_errors(client, fake):
    fake["fail"] = {"acme/api": "Not Found"}
    [pid] = _ids(client, "acme/api")
    [result] = client.post(
        "/api/pull-requests", json={"targets": _t([pid]), "notify_slack": True}
    ).json()["results"]
    assert result["status"] == "error"
    assert "not found" in result["error"]
    assert fake["slack"] == []


def test_validation(client, fake):
    assert client.post("/api/pull-requests", json={"targets": []}).status_code == 422
    assert client.post("/api/pull-requests", json={"targets": _t([99999])}).status_code == 404
    bad = [{"project_id": 1, "base": "", "head": "release"}]
    assert client.post("/api/pull-requests", json={"targets": bad}).status_code == 422


def test_multiple_new_prs_share_one_message():
    results = [
        {"status": "created", "frontend": False, "repo": "a/1", "url": "u1"},
        {"status": "created", "frontend": False, "repo": "a/2", "url": "u2"},
        {"status": "exists", "frontend": False, "repo": "a/3", "url": "u3"},
    ]
    assert pulls.slack_messages(results) == {"be": "New PRs have been created:\nu1\nu2"}


def test_create_prs_with_branch_override(client, fake):
    fake["ahead"] = {"acme/api": 1}
    [pid] = _ids(client, "acme/api")
    client.post(
        "/api/pull-requests",
        json={"targets": [{"project_id": pid, "base": "release", "head": "develop"}]},
    )
    assert fake["created"] == [("acme/api", "release", "develop")]


def test_slack_is_opt_in(client, fake):
    fake["ahead"] = {"acme/api": 1}
    [pid] = _ids(client, "acme/api")
    out = client.post("/api/pull-requests", json={"targets": _t([pid])}).json()
    assert out["results"][0]["status"] == "created"
    assert fake["slack"] == []


def test_uncertain_create_says_pr_may_exist(client, fake, monkeypatch):
    fake["ahead"] = {"acme/api": 1}

    def timeout(repo, base, head):
        raise gh.GitHubUncertain("No response from GitHub: read timed out")

    monkeypatch.setattr(gh, "create_pull_request", timeout)
    [pid] = _ids(client, "acme/api")
    [r] = client.post("/api/pull-requests", json={"targets": _t([pid])}).json()["results"]
    assert r["status"] == "error"
    assert "may have been created" in r["error"]


# --- approval and merge ---------------------------------------------------------------


def test_summarize_reviews_uses_each_reviewers_latest_decision():
    def r(user, state):
        return {"user": {"login": user}, "state": state}

    assert gh.summarize_reviews([]) == {
        "approved": False,
        "approved_by": [],
        "changes_requested_by": [],
    }
    # A later comment doesn't undo an approval; a later approval clears requested changes.
    out = gh.summarize_reviews(
        [
            r("ann", "APPROVED"),
            r("ann", "COMMENTED"),
            r("bob", "CHANGES_REQUESTED"),
            r("bob", "APPROVED"),
        ]
    )
    assert out == {"approved": True, "approved_by": ["ann", "bob"], "changes_requested_by": []}
    # One reviewer still asking for changes blocks the approval of another.
    out = gh.summarize_reviews([r("ann", "APPROVED"), r("bob", "CHANGES_REQUESTED")])
    assert out["approved"] is False and out["changes_requested_by"] == ["bob"]
    # A dismissed approval no longer counts.
    assert gh.summarize_reviews([r("ann", "APPROVED"), r("ann", "DISMISSED")])["approved"] is False


def test_check_includes_open_pr_review_state(client, fake):
    fake["ahead"] = {"acme/api": 2}
    fake["open"] = {"acme/api": "https://github.com/acme/api/pull/9"}
    fake["status"] = {"acme/api": {"approved": True, "approved_by": ["ann"]}}
    [pid] = _ids(client, "acme/api")
    [row] = client.post("/api/pending", json={"project_ids": [pid]}).json()
    assert row["open_pr"]["number"] == 9
    assert row["open_pr"]["approved"] is True and row["open_pr"]["approved_by"] == ["ann"]
    assert row["open_pr"]["error"] is None


def test_check_survives_unreadable_reviews(client, fake, monkeypatch):
    fake["ahead"] = {"acme/api": 2}
    fake["open"] = {"acme/api": "https://github.com/acme/api/pull/9"}

    def boom(repo, number):
        raise gh.GitHubError("Resource not accessible", 403)

    monkeypatch.setattr(gh, "pull_request_status", boom)
    [pid] = _ids(client, "acme/api")
    [row] = client.post("/api/pending", json={"project_ids": [pid]}).json()
    assert row["error"] is None and row["ahead_by"] == 2
    assert row["open_pr"] == {
        "number": 9,
        "url": "https://github.com/acme/api/pull/9",
        "error": "Resource not accessible",
    }


@pytest.fixture
def merges(fake, monkeypatch):
    calls = []

    def merge(repo, number, sha, method="merge"):
        calls.append((repo, number, sha, method))
        return {"sha": "merged1", "merged": True}

    monkeypatch.setattr(gh, "merge_pull_request", merge)
    return calls


def test_pr_status_endpoint(client, fake):
    fake["status"] = {"acme/api": {"approved": True, "approved_by": ["ann"]}}
    [pid] = _ids(client, "acme/api")
    out = client.get(f"/api/projects/{pid}/pulls/9").json()
    assert out["approved"] is True and out["number"] == 9


def test_merge_approved_pr_pins_the_checked_head(client, fake, merges):
    fake["status"] = {"acme/api": {"approved": True, "approved_by": ["ann"]}}
    [pid] = _ids(client, "acme/api")
    res = client.post(f"/api/projects/{pid}/pulls/9/merge", json={"sha": "abc123"})
    assert res.status_code == 200
    assert res.json()["merged"] is True
    assert merges == [("acme/api", 9, "abc123", "merge")]


@pytest.mark.parametrize(
    "status, sha, message",
    [
        ({}, "abc123", "not approved yet"),
        ({"changes_requested_by": ["bob"]}, "abc123", "changes requested by bob"),
        ({"approved": True, "draft": True}, "abc123", "is a draft"),
        ({"approved": True, "state": "merged"}, "abc123", "is merged"),
        ({"approved": True}, "old999", "new commits since you checked"),
    ],
)
def test_merge_refuses_unless_approved_and_unchanged(client, fake, merges, status, sha, message):
    fake["status"] = {"acme/api": status}
    [pid] = _ids(client, "acme/api")
    res = client.post(f"/api/projects/{pid}/pulls/9/merge", json={"sha": sha})
    assert res.status_code == 409
    assert message in res.json()["detail"]
    assert merges == []


def test_merge_reports_github_refusal(client, fake, monkeypatch):
    fake["status"] = {"acme/api": {"approved": True, "approved_by": ["ann"]}}

    def refuse(repo, number, sha, method="merge"):
        raise gh.GitHubError('Required status check "ci" is expected.', 405)

    monkeypatch.setattr(gh, "merge_pull_request", refuse)
    [pid] = _ids(client, "acme/api")
    res = client.post(f"/api/projects/{pid}/pulls/9/merge", json={"sha": "abc123"})
    assert res.status_code == 409
    assert "GitHub refused the merge" in res.json()["detail"]


def test_merge_uses_a_merge_commit(monkeypatch):
    sent = {}

    class Resp:
        status_code = 200

        def json(self):
            return {"sha": "m1", "merged": True}

    def fake_request(method, repo, path, **kwargs):
        sent.update(method=method, path=path, json=kwargs["json"])
        return Resp()

    monkeypatch.setattr(gh, "_request", fake_request)
    gh.merge_pull_request("acme/api", 9, "abc123")
    assert sent == {
        "method": "PUT",
        "path": "repos/acme/api/pulls/9/merge",
        "json": {"merge_method": "merge", "sha": "abc123"},
    }


def test_merge_with_squash_sends_squash(monkeypatch):
    sent = {}

    class Resp:
        status_code = 200

        def json(self):
            return {"sha": "m1", "merged": True}

    def fake_request(method, repo, path, **kwargs):
        sent.update(json=kwargs["json"])
        return Resp()

    monkeypatch.setattr(gh, "_request", fake_request)
    gh.merge_pull_request("acme/api", 9, "abc123", method="squash")
    assert sent["json"] == {"merge_method": "squash", "sha": "abc123"}


# --- merge methods and release flow ----------------------------------------------------


@pytest.mark.parametrize(
    "base, head, expected",
    [
        ("main", "release", True),
        ("release", "develop", True),
        ("prod", "staging", True),  # the project's configured pair
        ("main", "feature/x", False),
        ("develop", "release", False),  # direction matters
    ],
)
def test_is_release_flow(base, head, expected):
    assert pulls.is_release_flow(base, head, "prod", "staging") is expected


def _merge(client, pid, method):
    return client.post(
        f"/api/projects/{pid}/pulls/9/merge", json={"sha": "abc123", "method": method}
    )


def test_squash_on_release_flow_pr_is_rejected(client, fake, merges):
    fake["status"] = {"acme/api": {"approved": True, "approved_by": ["ann"]}}  # main <- release
    [pid] = _ids(client, "acme/api")
    res = _merge(client, pid, "squash")
    assert res.status_code == 422
    assert "merge commit" in res.json()["detail"]
    assert merges == []


def test_squash_on_configured_release_pair_is_rejected(client, fake, merges):
    fake["status"] = {
        "acme/api": {"approved": True, "approved_by": ["ann"], "base": "prod", "head": "staging"}
    }
    [pid] = _ids(client, "acme/api")
    client.patch(f"/api/projects/{pid}", json={"base_branch": "prod", "head_branch": "staging"})
    try:
        res = _merge(client, pid, "rebase")
    finally:
        client.patch(f"/api/projects/{pid}", json={"base_branch": "main", "head_branch": "release"})
    assert res.status_code == 422
    assert merges == []


def test_squash_on_feature_pr_passes_through(client, fake, merges):
    fake["status"] = {"acme/api": {"approved": True, "approved_by": ["ann"], "head": "feature/x"}}
    [pid] = _ids(client, "acme/api")
    res = _merge(client, pid, "squash")
    assert res.status_code == 200
    assert merges == [("acme/api", 9, "abc123", "squash")]


def test_merge_rejects_unknown_method(client, fake, merges):
    fake["status"] = {"acme/api": {"approved": True, "approved_by": ["ann"]}}
    [pid] = _ids(client, "acme/api")
    assert _merge(client, pid, "bogus").status_code == 422
    assert merges == []


def test_merge_enforces_fixed_release_pairs_without_a_configured_pair(fake, merges):
    fake["status"] = {"acme/api": {"approved": True, "head": "develop", "base": "release"}}
    with pytest.raises(pulls.MergeError) as exc:
        pulls.merge("acme/api", 9, "abc123", "squash")
    assert exc.value.status_code == 422
    assert merges == []
    fake["status"] = {"acme/api": {"approved": True, "head": "feature/x"}}
    pulls.merge("acme/api", 9, "abc123", "squash")
    assert merges == [("acme/api", 9, "abc123", "squash")]
