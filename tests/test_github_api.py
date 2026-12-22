import pytest
import requests

from services import github_api as gh


class Resp:
    def __init__(self, status, body=None, headers=None):
        self.status_code = status
        self._body = body
        self.text = str(body)
        self.headers = headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


@pytest.fixture
def calls(monkeypatch):
    log, queue = [], []
    monkeypatch.setattr(gh, "is_configured", lambda: True)

    def fake_request(method, url, **kwargs):
        log.append((method, url, kwargs.get("json"), kwargs.get("params")))
        return queue.pop(0)

    monkeypatch.setattr(requests, "request", fake_request)
    return log, queue


def test_dispatch_returns_run_id(calls):
    log, queue = calls
    queue.append(Resp(200, {"workflow_run_id": 77}))
    assert gh.dispatch_workflow("acme/api", 5, "main", {"a": "b"}) == 77
    assert log[0][2] == {"ref": "main", "inputs": {"a": "b"}, "return_run_details": True}


def test_dispatch_retries_without_run_details_flag(calls):
    log, queue = calls
    queue += [Resp(422, {"message": "'return_run_details' is not a permitted key"}), Resp(204)]
    assert gh.dispatch_workflow("acme/api", 5, "main", {}) is None
    assert "return_run_details" not in log[1][2]


def test_dispatch_error_raises(calls):
    _, queue = calls
    queue.append(Resp(404, {"message": "Not Found"}))
    with pytest.raises(gh.GitHubError, match="Not Found"):
        gh.dispatch_workflow("acme/api", 5, "main", {})


def test_resolve_workflow_id_by_file_name(calls):
    _, queue = calls
    queue.append(
        Resp(
            200,
            {
                "workflows": [
                    {
                        "id": 1,
                        "name": "Release staging",
                        "path": ".github/workflows/release-staging.yml",
                    },
                    {"id": 2, "name": "Release prod", "path": ".github/workflows/release-prod.yml"},
                ]
            },
        )
    )
    assert gh.resolve_workflow_id("acme/api", "release-prod.yml") == 2


def test_resolve_workflow_id_does_not_substring_match(calls):
    _, queue = calls
    queue.append(
        Resp(
            200,
            {
                "workflows": [
                    {"id": 1, "name": "x", "path": ".github/workflows/pre-release-prod.yml"}
                ]
            },
        )
    )
    with pytest.raises(gh.GitHubError):
        gh.resolve_workflow_id("acme/api", "release-prod.yml")


def test_list_releases_skips_drafts(calls):
    _, queue = calls
    queue.append(Resp(200, [{"tag_name": "1", "draft": True}, {"tag_name": "2", "draft": False}]))
    assert [r["tag_name"] for r in gh.list_releases("acme/api")] == ["2"]


def test_read_timeout_is_uncertain(monkeypatch):
    monkeypatch.setattr(gh, "is_configured", lambda: True)

    def timeout(*a, **k):
        raise requests.ReadTimeout("read timed out")

    monkeypatch.setattr(requests, "request", timeout)
    with pytest.raises(gh.GitHubUncertain):
        gh.dispatch_workflow("acme/api", 5, "main", {})


def test_connect_timeout_is_certain_failure(monkeypatch):
    monkeypatch.setattr(gh, "is_configured", lambda: True)

    def no_connect(*a, **k):
        raise requests.ConnectTimeout("connect timed out")

    monkeypatch.setattr(requests, "request", no_connect)
    with pytest.raises(gh.GitHubError) as exc:
        gh.dispatch_workflow("acme/api", 5, "main", {})
    assert not isinstance(exc.value, gh.GitHubUncertain)


def test_bad_json_raises_github_error(calls):
    _, queue = calls
    queue.append(Resp(200, None))
    with pytest.raises(gh.GitHubError, match="Unexpected response"):
        gh.list_releases("acme/api")


def test_list_releases_since_stops_at_cutoff(calls):
    from datetime import UTC, datetime

    log, queue = calls
    page = [
        {"tag_name": "3", "created_at": "2026-11-10T00:00:00Z"},
        {"tag_name": "2", "created_at": "2026-10-10T00:00:00Z", "draft": True},
        {"tag_name": "1", "created_at": "2026-01-10T00:00:00Z"},
    ]
    queue.append(Resp(200, page))
    got = gh.list_releases_since("acme/api", datetime(2026, 6, 1, tzinfo=UTC))
    assert [r["tag_name"] for r in got] == ["3"]
    assert len(log) == 1


def test_release_range(calls):
    log, queue = calls
    commits = [
        {"commit": {"author": {"date": "2026-11-01T09:00:00Z"}, "message": "S3-1 first"}},
        {"commit": {"author": {"date": "2026-11-02T09:00:00Z"}, "message": "ML-2 second"}},
    ]
    queue.append(Resp(200, {"total_commits": 2, "commits": commits}))
    oldest, messages, truncated = gh.release_range("acme/api", "1.0", "1.1")
    assert oldest.day == 1
    assert messages == ["S3-1 first", "ML-2 second"]
    assert truncated is False
    assert log[0][3] == {"per_page": 100, "page": 1}
    queue.append(Resp(404, {"message": "Not Found"}))
    with pytest.raises(gh.GitHubError) as exc:
        gh.release_range("acme/api", "gone", "1.1")
    assert exc.value.status == 404


def _commits(start, n):
    return [
        {"commit": {"author": {"date": "2026-11-01T09:00:00Z"}, "message": f"S3-{i}"}}
        for i in range(start, start + n)
    ]


def test_release_range_reads_every_page(calls):
    log, queue = calls
    queue.append(Resp(200, {"total_commits": 230, "commits": _commits(0, 100)}))
    queue.append(Resp(200, {"total_commits": 230, "commits": _commits(100, 100)}))
    queue.append(Resp(200, {"total_commits": 230, "commits": _commits(200, 30)}))
    _, messages, truncated = gh.release_range("acme/api", "1.0", "2.0")
    assert len(messages) == 230 and messages[-1] == "S3-229"
    assert truncated is False
    assert [params["page"] for *_, params in log] == [1, 2, 3]


def test_release_range_stops_at_max_pages(calls, monkeypatch):
    _, queue = calls
    monkeypatch.setattr(gh, "MAX_COMPARE_PAGES", 2)
    queue += [Resp(200, {"total_commits": 500, "commits": _commits(i * 100, 100)}) for i in (0, 1)]
    _, messages, truncated = gh.release_range("acme/api", "1.0", "2.0")
    assert len(messages) == 200
    assert truncated is True


def test_create_pull_request_falls_back_to_existing(calls):
    log, queue = calls
    queue += [
        Resp(422, {"message": "A pull request already exists"}),
        Resp(200, [{"html_url": "https://github.com/acme/api/pull/3"}]),
    ]
    assert gh.create_pull_request("acme/api", "main", "release") == (
        "https://github.com/acme/api/pull/3",
        False,
    )
    assert log[0][2]["head"] == "release" and log[0][2]["base"] == "main"
    assert log[1][3] == {"head": "acme:release", "base": "main", "state": "open"}


def test_create_pull_request_error(calls):
    _, queue = calls
    queue += [
        Resp(
            422,
            {
                "message": "Validation Failed",
                "errors": [{"message": "No commits between main and release"}],
            },
        ),
        Resp(200, []),
    ]
    with pytest.raises(gh.GitHubError, match="Validation Failed: No commits"):
        gh.create_pull_request("acme/api", "main", "release")


def test_compare_branches_newest_first(calls):
    _, queue = calls
    queue.append(
        Resp(
            200,
            {
                "ahead_by": 2,
                "behind_by": 0,
                "html_url": "cmp",
                "commits": [
                    {
                        "sha": "aaaaaaa1",
                        "commit": {"message": "old\nbody", "author": {"name": "A", "date": "d1"}},
                    },
                    {
                        "sha": "bbbbbbb2",
                        "commit": {"message": "new", "author": {"name": "B", "date": "d2"}},
                    },
                ],
            },
        )
    )
    out = gh.compare_branches("acme/api", "main", "release")
    assert [c["message"] for c in out["commits"]] == ["new", "old"]
    assert out["ahead_by"] == 2


def test_compare_quotes_branch_names(calls):
    log, queue = calls
    queue.append(Resp(200, {"ahead_by": 0, "commits": []}))
    gh.compare_branches("acme/api", "main", "feat/a#1")
    assert log[0][1].endswith("/compare/main...feat/a%231")


def test_create_release_payload(calls):
    log, queue = calls
    queue.append(Resp(201, {"tag_name": "v1.4.0", "html_url": "u"}))
    assert gh.create_release("acme/api", "v1.4.0", "main")["tag_name"] == "v1.4.0"
    assert log[0][2] == {
        "tag_name": "v1.4.0",
        "target_commitish": "main",
        "name": "v1.4.0",
        "body": "",
        "draft": False,
        "prerelease": False,
        "generate_release_notes": True,
    }


def test_tag_exists(calls):
    log, queue = calls
    queue += [Resp(200, {"ref": "refs/tags/v1.0.0"}), Resp(404, {"message": "Not Found"})]
    assert gh.tag_exists("acme/api", "v1.0.0") is True
    assert gh.tag_exists("acme/api", "v9.9.9") is False
    assert log[0][1].endswith("/git/ref/tags/v1.0.0")


def test_org_specific_token(monkeypatch):
    from services import github

    assert github.org_token_var("my-org/app") == "GITHUB_TOKEN_MY_ORG"
    assert github.org_token_var(None) is None
    monkeypatch.setattr(github, "GITHUB_TOKEN", "default-token")
    monkeypatch.setenv("GITHUB_TOKEN_MY_ORG", "org-token")
    assert github._get_headers("my-org/app")["Authorization"] == "token org-token"
    assert github._get_headers("other/app")["Authorization"] == "token default-token"


# --- GraphQL (PR Queue) -----------------------------------------------------------------


@pytest.fixture
def gql(monkeypatch):
    """Fake GraphQL endpoint: records (url, headers, json) and pops queued responses."""
    from services import github

    log, queue = [], []
    monkeypatch.setattr(gh, "is_configured", lambda: True)
    monkeypatch.setattr(github, "GITHUB_TOKEN", "default-token")
    monkeypatch.setenv("GITHUB_TOKEN_ACME", "acme-token")

    def fake_request(method, url, **kwargs):
        log.append((method, url, kwargs["headers"], kwargs.get("json")))
        return queue.pop(0)

    monkeypatch.setattr(requests, "request", fake_request)
    return log, queue


def test_graphql_posts_with_org_token_and_preview_header(gql):
    log, queue = gql
    queue.append(Resp(200, {"data": {"viewer": {"login": "me"}}}))
    out = gh.graphql("query { viewer { login } }", {"a": 1}, "acme/api")
    assert out == {"data": {"viewer": {"login": "me"}}, "errors": []}
    method, url, headers, body = log[0]
    assert (method, url) == ("POST", "https://api.github.com/graphql")
    assert headers["Authorization"] == "token acme-token"
    assert headers["Accept"] == gh.MERGE_INFO_PREVIEW
    assert body == {"query": "query { viewer { login } }", "variables": {"a": 1}}


def test_graphql_partial_errors_are_returned_but_no_data_raises(gql):
    _, queue = gql
    queue.append(Resp(200, {"data": {"r0": None}, "errors": [{"message": "nope", "path": ["r0"]}]}))
    assert gh.graphql("q")["errors"][0]["message"] == "nope"
    queue.append(Resp(200, {"data": None, "errors": [{"message": "Bad credentials"}]}))
    with pytest.raises(gh.GitHubError, match="Bad credentials"):
        gh.graphql("q")
    queue.append(Resp(502, {"message": "Bad gateway"}))
    with pytest.raises(gh.GitHubError) as exc:
        gh.graphql("q")
    assert exc.value.status == 502


def _pr_node(number, login="ann", typename="User", **over):
    return {
        "id": f"PR_{number}",
        "number": number,
        "title": f"PR {number}",
        "url": f"https://github.com/acme/api/pull/{number}",
        "isDraft": False,
        "createdAt": "2026-11-01T10:00:00Z",
        "baseRefName": "main",
        "headRefName": "feature/x",
        "headRefOid": "sha1",
        "reviewDecision": "CHANGES_REQUESTED",
        "author": {"login": login, "__typename": typename},
    } | over


def test_list_open_pulls_normalizes_repos(gql):
    log, queue = gql
    queue.append(
        Resp(
            200,
            {
                "data": {
                    "viewer": {"login": "svc"},
                    "r0": {
                        "nameWithOwner": "acme/api",
                        "mergeCommitAllowed": True,
                        "squashMergeAllowed": False,
                        "rebaseMergeAllowed": True,
                        "pullRequests": {
                            "totalCount": 51,
                            "pageInfo": {"hasNextPage": True, "endCursor": "c1"},
                            "nodes": [
                                _pr_node(
                                    1,
                                    additions=10,
                                    deletions=2,
                                    labels={"nodes": [{"name": "bug"}, None]},
                                    reviewRequests={
                                        "nodes": [
                                            {"requestedReviewer": {"__typename": "User", "login": "me"}},
                                            {"requestedReviewer": {"__typename": "Team", "slug": "core"}},
                                            {"requestedReviewer": None},
                                        ]
                                    },
                                    commits={
                                        "nodes": [{"commit": {"statusCheckRollup": {"state": "FAILURE"}}}]
                                    },
                                ),
                                _pr_node(2, author=None, reviewDecision=None),
                            ],
                        },
                    },
                    "r1": None,
                },
                "errors": [{"message": "Could not resolve to a Repository", "path": ["r1"]}],
            },
        )
    )
    out = gh.list_open_pulls(["acme/api", "acme/gone"])
    query, variables = log[0][3]["query"], log[0][3]["variables"]
    assert "states: OPEN" in query
    assert variables == {
        "first": gh.OPEN_PULLS_PAGE,
        "o0": "acme",
        "n0": "api",
        "a0": None,
        "o1": "acme",
        "n1": "gone",
        "a1": None,
    }
    assert "after: $a0" in query and "after: $a1" in query
    assert out["viewer"] == "svc"
    api = out["repos"]["acme/api"]
    assert api["allowed"] == {"merge": True, "squash": False, "rebase": True}
    assert api["cursor"] == "c1" and "error" not in api
    first, ghost = api["pulls"]
    assert first["author"] == {"login": "ann", "bot": False}
    assert (first["base"], first["head"], first["head_sha"]) == ("main", "feature/x", "sha1")
    assert first["review_decision"] == "changes_requested"
    assert "reviewDecision" in query
    assert ghost["author"] == {"login": None, "bot": False}
    assert ghost["review_decision"] is None
    assert out["repos"]["acme/gone"] == {"error": "Could not resolve to a Repository"}
    assert first["last_activity"] is None
    assert (first["additions"], first["deletions"], first["labels"]) == (10, 2, ["bug"])
    assert first["requested_reviewers"] == ["me"] and first["requested_teams"] == ["core"]
    assert first["ci_state"] == "failure"
    assert ghost["ci_state"] is None and ghost["labels"] == [] and ghost["requested_reviewers"] == []


@pytest.mark.parametrize(
    "commits, state",
    [
        ({"nodes": [{"commit": {"statusCheckRollup": {"state": "SUCCESS"}}}]}, "success"),
        ({"nodes": [{"commit": {"statusCheckRollup": {"state": "EXPECTED"}}}]}, "pending"),
        ({"nodes": [{"commit": {"statusCheckRollup": {"state": "ERROR"}}}]}, "error"),
        ({"nodes": [{"commit": {"statusCheckRollup": None}}]}, None),
        ({"nodes": []}, None),
        (None, None),
    ],
)
def test_ci_state(commits, state):
    assert gh._ci_state({"commits": commits}) == state


def test_list_open_pulls_sends_cursors_and_reports_unreadable_prs(gql):
    log, queue = gql
    repo = {"mergeCommitAllowed": True, "squashMergeAllowed": True, "rebaseMergeAllowed": True}
    queue.append(
        Resp(
            200,
            {
                "data": {
                    "viewer": {"login": "svc"},
                    "r0": repo
                    | {
                        "pullRequests": {
                            "pageInfo": {"hasNextPage": False, "endCursor": "c9"},
                            "nodes": [_pr_node(1), None, None],
                        }
                    },
                    "r1": repo | {"pullRequests": None},
                },
                "errors": [
                    {"message": "Timeout on author", "path": ["r0", "pullRequests", "nodes", 1]},
                    {"message": "Forbidden", "path": ["r1", "pullRequests"]},
                ],
            },
        )
    )
    out = gh.list_open_pulls(["acme/api", "acme/web"], {"acme/api": "c8"})
    assert log[0][3]["variables"]["a0"] == "c8" and log[0][3]["variables"]["a1"] is None
    api = out["repos"]["acme/api"]
    assert [p["number"] for p in api["pulls"]] == [1]
    assert api["cursor"] is None
    assert api["error"] == "2 open PRs not shown: Timeout on author"
    assert out["repos"]["acme/web"] == {"error": "Forbidden"}


@pytest.fixture
def slept(monkeypatch):
    waits = []
    monkeypatch.setattr(gh, "_sleep", waits.append)
    return waits


def test_graphql_retries_after_retry_after(gql, slept):
    log, queue = gql
    queue.append(Resp(403, {"message": "secondary rate limit"}, {"Retry-After": "3"}))
    queue.append(Resp(200, {"data": {"ok": True}}))
    assert gh.graphql("q")["data"] == {"ok": True}
    assert slept == [3.0] and len(log) == 2


def test_graphql_retries_rate_limited_graphql_error_until_reset(gql, slept, monkeypatch):
    _, queue = gql
    monkeypatch.setattr(gh.time, "time", lambda: 1000.0)
    limited = {"data": None, "errors": [{"type": "RATE_LIMITED", "message": "API rate limit"}]}
    queue.append(Resp(200, limited, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1004"}))
    queue.append(Resp(200, {"data": {"ok": True}}))
    assert gh.graphql("q")["data"] == {"ok": True}
    assert slept == [5.0]


def test_graphql_gives_up_on_long_rate_limit_waits(gql, slept):
    _, queue = gql
    queue.append(Resp(429, {"message": "API rate limit exceeded"}, {"Retry-After": "600"}))
    with pytest.raises(gh.GitHubRateLimited, match="retry in 600s") as exc:
        gh.graphql("q")
    assert exc.value.status == 429 and slept == []


def test_graphql_gives_up_after_retries(gql, slept):
    _, queue = gql
    for _ in range(gh.RATE_LIMIT_RETRIES + 1):
        queue.append(Resp(403, {"message": "secondary rate limit"}, {"Retry-After": "1"}))
    with pytest.raises(gh.GitHubRateLimited):
        gh.graphql("q")
    assert slept == [1.0] * gh.RATE_LIMIT_RETRIES


def test_graphql_does_not_retry_a_plain_forbidden(gql, slept):
    _, queue = gql
    queue.append(Resp(403, {"message": "Resource not accessible by integration"}))
    with pytest.raises(gh.GitHubError) as exc:
        gh.graphql("q")
    assert not isinstance(exc.value, gh.GitHubRateLimited) and slept == []


def _who(login, typename="User"):
    return {"login": login, "__typename": typename}


def test_last_activity_is_newest_by_someone_else():
    pr = _pr_node(
        1,
        comments={
            "nodes": [
                {"createdAt": "2026-11-05T10:00:00Z", "author": _who("bob")},
                {"createdAt": "2026-11-09T10:00:00Z", "author": _who("ann")},  # the author
                {"createdAt": "2026-11-10T10:00:00Z", "author": _who("codecov", "Bot")},
                {"createdAt": "2026-11-11T10:00:00Z", "author": None},  # ghost
            ]
        },
        reviews={
            "nodes": [
                {"submittedAt": "2026-11-07T10:00:00Z", "author": _who("cy")},
                {"submittedAt": None, "author": _who("dee")},  # pending, not submitted
            ]
        },
    )
    assert gh._last_activity(pr) == {"login": "cy", "at": "2026-11-07T10:00:00Z", "kind": "review"}
    assert gh._participants(pr) == ["ann", "bob", "codecov", "cy", "dee"]
    only_author = _pr_node(2, comments={"nodes": [{"createdAt": "2026-11-05T10:00:00Z", "author": _who("ann")}]})
    assert gh._last_activity(only_author) is None


def test_pull_details_maps_reviews_threads_and_comments(gql):
    log, queue = gql
    queue.append(
        Resp(
            200,
            {
                "data": {
                    "nodes": [
                        {
                            "id": "PR_1",
                            "mergeStateStatus": "CLEAN",
                            "reviews": {
                                "totalCount": 2,
                                "nodes": [
                                    {
                                        "state": "COMMENTED",
                                        "submittedAt": "2026-11-03T10:00:00Z",
                                        "author": {"login": "bob"},
                                    },
                                    {
                                        "state": "APPROVED",
                                        "submittedAt": "2026-11-02T10:00:00Z",
                                        "author": {"login": "ann"},
                                    },
                                ],
                            },
                            "reviewThreads": {
                                "totalCount": 3,
                                "nodes": [
                                    {"isResolved": False},
                                    {"isResolved": True},
                                    {"isResolved": False},
                                ],
                            },
                            "comments": {
                                "totalCount": 3,
                                "nodes": [
                                    {"createdAt": "2026-11-04T10:00:00Z", "author": None},
                                    {"createdAt": "2026-11-01T10:00:00Z", "author": {"login": "bob"}},
                                    {
                                        "createdAt": "2026-11-06T10:00:00Z",
                                        "author": {"login": "github-actions", "__typename": "Bot"},
                                    },
                                ],
                            },
                            "commits": {
                                "nodes": [{"commit": {"committedDate": "2026-11-05T10:00:00Z"}}]
                            },
                        },
                        {
                            "id": "PR_2",
                            "mergeStateStatus": None,
                            "reviews": {"totalCount": 101, "nodes": []},
                            "reviewThreads": {"totalCount": 0, "nodes": []},
                            "comments": {"totalCount": 0, "nodes": []},
                        },
                    ]
                },
                "errors": [{"message": "preview", "path": ["nodes", 1, "mergeStateStatus"]}],
            },
        )
    )
    out = gh.pull_details(["PR_1", "PR_2"], "acme/api")
    assert log[0][3]["variables"] == {"ids": ["PR_1", "PR_2"]}
    assert out["PR_1"] == {
        "mergeable_state": "clean",
        "reviews": [
            {"user": {"login": "bob"}, "state": "COMMENTED"},
            {"user": {"login": "ann"}, "state": "APPROVED"},
        ],
        "unresolved_threads": 2,
        "issue_comment_authors": [None, "bob"],
        "latest_feedback_by": {"bob": "2026-11-03T10:00:00Z", "ann": "2026-11-02T10:00:00Z"},
        "last_commit_at": "2026-11-05T10:00:00Z",
        "details_truncated": False,
    }
    assert out["PR_2"]["last_commit_at"] is None
    assert out["PR_2"]["mergeable_state"] == "unknown"
    assert out["PR_2"]["details_truncated"] is True


def test_token_key(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN_MY_ORG", "org-token")
    monkeypatch.delenv("GITHUB_TOKEN_OTHER", raising=False)
    assert gh.token_key("my-org/app") == "GITHUB_TOKEN_MY_ORG"
    assert gh.token_key("other/app") == "default"
    assert gh.token_key(None) == "default"


def test_merge_rejects_unknown_method():
    with pytest.raises(ValueError):
        gh.merge_pull_request("acme/api", 9, "abc123", method="fast-forward")
