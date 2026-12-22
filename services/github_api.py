"""Data-returning GitHub helpers for the dashboard API.

`services/github.py` is built for the CLI (it prints with rich and returns
booleans). These helpers share its auth and URL logic but return data and
raise `GitHubError`, so the API can turn failures into HTTP responses.
"""

import os
import time
from datetime import datetime
from urllib.parse import quote

import requests

from services.github import GITHUB_TOKEN, _get_headers, _get_url, org_token_var

TIMEOUT = 15


class GitHubError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class GitHubUncertain(GitHubError):
    """The request may have reached GitHub but we got no answer (timeout, dropped connection).

    For a dispatch this means the workflow might be running, so it must not be retried blindly.
    """


class GitHubRateLimited(GitHubError):
    """GitHub kept rate-limiting the request, or asked for a longer wait than we allow."""


def is_configured() -> bool:
    return bool(GITHUB_TOKEN)


def _error_message(response: requests.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return response.text
    message = data.get("message") or response.text
    details = [e.get("message") for e in data.get("errors") or [] if isinstance(e, dict)]
    details = [d for d in details if d]
    return f"{message}: {'; '.join(details)}" if details else message


def _ref(branch: str) -> str:
    return quote(branch, safe="/")


def _request(
    method: str, repo: str | None, path: str, extra_headers: dict | None = None, **kwargs
) -> requests.Response:
    if not is_configured():
        raise GitHubError("GITHUB_TOKEN is not set")
    headers = _get_headers(repo) | (extra_headers or {})
    try:
        return requests.request(method, _get_url(path), headers=headers, timeout=TIMEOUT, **kwargs)
    except requests.ConnectTimeout as exc:
        # Never connected, so the request certainly did not reach GitHub.
        raise GitHubError(f"Could not reach GitHub: {exc}") from exc
    except requests.RequestException as exc:
        raise GitHubUncertain(f"No response from GitHub: {exc}") from exc


def _json(response: requests.Response):
    try:
        return response.json()
    except ValueError as exc:
        raise GitHubError(f"Unexpected response from GitHub: {response.text[:200]}") from exc


def _get_json(repo: str | None, path: str, **params):
    response = _request("GET", repo, path, params=params or None)
    if response.status_code != 200:
        raise GitHubError(_error_message(response), response.status_code)
    return _json(response)


_login_cache: dict[str, str | None] = {}


def token_key(repo: str | None) -> str:
    """Which token `repo` uses: its org's env var when set, else "default" (GITHUB_TOKEN)."""
    var = org_token_var(repo)
    return var if var and os.getenv(var) else "default"


def token_login(repo: str | None) -> str | None:
    """GitHub login of the token used for `repo` (cached), or None if unavailable."""
    key = token_key(repo)
    if key not in _login_cache:
        try:
            _login_cache[key] = _get_json(repo, "user").get("login")
        except GitHubError:
            return None
    return _login_cache[key]


def parse_time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def resolve_workflow_id(repo: str, workflow: str) -> int:
    """Find a workflow's numeric id from its file name (e.g. `deploy-prod.yml`) or name."""
    if workflow.isdigit():
        return int(workflow)
    workflows = _get_json(repo, f"repos/{repo}/actions/workflows", per_page=100).get(
        "workflows", []
    )
    for wf in workflows:
        if wf.get("path", "").endswith(f"/{workflow}") or wf.get("name") == workflow:
            return wf["id"]
    raise GitHubError(f"No workflow named '{workflow}' in {repo}", 404)


def dispatch_workflow(repo: str, workflow_id: int, ref: str, inputs: dict) -> int | None:
    """Trigger a workflow_dispatch run. Returns the run id when GitHub reports it."""
    payload = {"ref": ref, "inputs": inputs or {}, "return_run_details": True}
    path = f"repos/{repo}/actions/workflows/{workflow_id}/dispatches"
    response = _request("POST", repo, path, json=payload)
    if response.status_code == 422 and "return_run_details" in _error_message(response):
        # Older API versions reject this flag; retry without it and find the run later.
        payload.pop("return_run_details")
        response = _request("POST", repo, path, json=payload)
    if response.status_code == 204:
        return None
    if response.status_code == 200:
        try:
            return response.json().get("workflow_run_id")
        except ValueError:
            return None  # Accepted, but no run id; the run is matched later.
    raise GitHubError(_error_message(response), response.status_code)


def list_dispatch_runs(repo: str, workflow_id: int, branch: str, created_after: datetime) -> list:
    created = created_after.strftime("%Y-%m-%dT%H:%M:%SZ")
    data = _get_json(
        repo,
        f"repos/{repo}/actions/workflows/{workflow_id}/runs",
        event="workflow_dispatch",
        branch=branch,
        created=f">={created}",
        per_page=50,
    )
    return data.get("workflow_runs", [])


def get_run(repo: str, run_id: int) -> dict:
    return _get_json(repo, f"repos/{repo}/actions/runs/{run_id}")


def list_releases(repo: str, limit: int = 20, include_drafts: bool = False) -> list:
    """Releases, newest first; drafts only when asked for."""
    releases = _get_json(repo, f"repos/{repo}/releases", per_page=limit)
    return releases if include_drafts else [r for r in releases if not r.get("draft")]


def tag_exists(repo: str, tag: str) -> bool:
    try:
        _get_json(repo, f"repos/{repo}/git/ref/tags/{_ref(tag)}")
    except GitHubError as exc:
        if exc.status == 404:
            return False
        raise
    return True


def list_releases_since(repo: str, since: datetime, max_pages: int = 10) -> list:
    """Non-draft releases created at or after `since`, newest first (paginates)."""
    found = []
    for page in range(1, max_pages + 1):
        batch = _get_json(repo, f"repos/{repo}/releases", per_page=100, page=page)
        if not batch:
            break
        for release in batch:
            created = parse_time(release.get("created_at"))
            if created and created < since:
                return found  # GitHub lists newest first, so the rest are older
            if not release.get("draft"):
                found.append(release)
        if len(batch) < 100:
            break
    return found


COMPARE_PAGE = 100
MAX_COMPARE_PAGES = 10


def release_range(repo: str, base: str, head: str) -> tuple[datetime | None, list[str], bool]:
    """Commits in base...head: (author date of the oldest one, every commit message,
    whether more than MAX_COMPARE_PAGES pages of commits were left unread).

    The date is the start of lead time for changes; the messages carry the Jira keys
    that split a shared project between teams. A deleted tag raises GitHubError (404).
    """
    path = f"repos/{repo}/compare/{base}...{head}"
    commits: list[dict] = []
    total = 0
    for page in range(1, MAX_COMPARE_PAGES + 1):
        data = _get_json(repo, path, per_page=COMPARE_PAGE, page=page)
        batch = data.get("commits") or []
        commits += batch
        total = data.get("total_commits", len(commits))
        if len(batch) < COMPARE_PAGE or len(commits) >= total:
            break
    messages = [(c.get("commit") or {}).get("message") or "" for c in commits]
    truncated = len(commits) < total
    if not commits:
        return None, messages, truncated
    # Pages are in chronological order, so the first commit is the oldest.
    oldest = parse_time(commits[0].get("commit", {}).get("author", {}).get("date"))
    return oldest, messages, truncated


def compare_branches(repo: str, base: str, head: str, max_commits: int = 50) -> dict:
    """Commits on `head` that are not on `base` (what a base<-head PR would merge)."""
    data = _get_json(repo, f"repos/{repo}/compare/{_ref(base)}...{_ref(head)}")
    commits = data.get("commits") or []
    return {
        "ahead_by": data.get("ahead_by", len(commits)),
        "behind_by": data.get("behind_by", 0),
        "compare_url": data.get("html_url"),
        # GitHub lists oldest first; show newest first.
        "commits": [
            {
                "sha": c.get("sha", "")[:7],
                "message": (c.get("commit", {}).get("message") or "").split("\n")[0],
                "author": (c.get("commit", {}).get("author") or {}).get("name")
                or (c.get("author") or {}).get("login"),
                "date": (c.get("commit", {}).get("author") or {}).get("date"),
                "url": c.get("html_url"),
            }
            for c in reversed(commits[-max_commits:] if max_commits else [])
        ],
    }


def open_pull_request(repo: str, base: str, head: str) -> dict | None:
    owner = repo.split("/")[0]
    prs = _get_json(repo, f"repos/{repo}/pulls", head=f"{owner}:{head}", base=base, state="open")
    return prs[0] if prs else None


def find_open_pull_request(repo: str, base: str, head: str) -> str | None:
    pr = open_pull_request(repo, base, head)
    return pr["html_url"] if pr else None


def summarize_reviews(reviews: list[dict]) -> dict:
    """Each reviewer's latest decisive review counts (like GitHub's own badge): approved
    means at least one approval and nobody still requesting changes. Comments don't change
    a reviewer's decision; a dismissed review clears it."""
    latest: dict[str, str] = {}
    for review in reviews:  # GitHub lists them oldest first
        user = (review.get("user") or {}).get("login")
        state = review.get("state")
        if user and state in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[user] = state
    approved_by = sorted(u for u, s in latest.items() if s == "APPROVED")
    changes_requested_by = sorted(u for u, s in latest.items() if s == "CHANGES_REQUESTED")
    return {
        "approved": bool(approved_by) and not changes_requested_by,
        "approved_by": approved_by,
        "changes_requested_by": changes_requested_by,
    }


def pull_request_status(repo: str, number: int) -> dict:
    """A PR's state plus its review decision, for deciding whether it can be merged."""
    pr = _get_json(repo, f"repos/{repo}/pulls/{number}")
    reviews = _get_json(repo, f"repos/{repo}/pulls/{number}/reviews", per_page=100)
    return {
        "number": pr["number"],
        "url": pr.get("html_url"),
        "title": pr.get("title"),
        "state": "merged" if pr.get("merged") else pr.get("state"),
        "draft": bool(pr.get("draft")),
        "base": (pr.get("base") or {}).get("ref"),
        "head": (pr.get("head") or {}).get("ref"),
        "head_sha": (pr.get("head") or {}).get("sha"),
        # GitHub computes these lazily: None/"unknown" right after a push.
        "mergeable": pr.get("mergeable"),
        "mergeable_state": pr.get("mergeable_state"),
        **summarize_reviews(reviews),
    }


MERGE_METHODS = ("merge", "squash", "rebase")


def merge_pull_request(repo: str, number: int, sha: str, method: str = "merge") -> dict:
    """Merge with `method` (merge, squash or rebase). `sha` must still be the PR's head,
    so commits pushed after the approval was checked are not merged unseen."""
    if method not in MERGE_METHODS:
        raise ValueError(f"Unknown merge method: {method}")
    payload = {"merge_method": method, "sha": sha}
    response = _request("PUT", repo, f"repos/{repo}/pulls/{number}/merge", json=payload)
    if response.status_code == 200:
        return _json(response)
    raise GitHubError(_error_message(response), response.status_code)


def create_pull_request(repo: str, base: str, head: str) -> tuple[str, bool]:
    """Open a head->base PR (same title/body as the CLI). Returns (url, created);
    `created` is False when an open PR between the branches already existed."""
    payload = {
        "title": f"Merge {head} into {base} - {datetime.now().strftime('%B %Y')}",
        "head": head,
        "base": base,
        "body": "Auto-generated by Tiamat",
    }
    response = _request("POST", repo, f"repos/{repo}/pulls", json=payload)
    if response.status_code == 201:
        return _json(response)["html_url"], True
    if response.status_code == 422:
        existing = find_open_pull_request(repo, base, head)
        if existing:
            return existing, False
    raise GitHubError(_error_message(response), response.status_code)


def create_release(
    repo: str,
    tag: str,
    target: str,
    name: str | None = None,
    draft: bool = False,
    prerelease: bool = False,
) -> dict:
    """Create a release and its tag, with GitHub-generated notes (same as the CLI's `bump`)."""
    payload = {
        "tag_name": tag,
        "target_commitish": target,
        "name": name or tag,
        "body": "",
        "draft": draft,
        "prerelease": prerelease,
        "generate_release_notes": True,
    }
    response = _request("POST", repo, f"repos/{repo}/releases", json=payload)
    if response.status_code == 201:
        return _json(response)
    raise GitHubError(_error_message(response), response.status_code)


# --- GraphQL (PR Queue) -----------------------------------------------------------------

# Needed for `mergeStateStatus` on pull requests.
MERGE_INFO_PREVIEW = "application/vnd.github.merge-info-preview+json"


# A live page load waits at most this long for one rate-limit backoff, and retries this often.
RATE_LIMIT_MAX_WAIT = 20
RATE_LIMIT_RETRIES = 2
_sleep = time.sleep


def _rate_limit_wait(response: requests.Response, body: dict | None) -> float | None:
    """Seconds GitHub asks us to wait when `response` is a rate limit, else None.
    Primary limits come back as 403/429 or as a 200 with a RATE_LIMITED GraphQL error;
    secondary limits as 403/429 with Retry-After, or (per GitHub's docs) "wait a minute"."""
    errors = (body or {}).get("errors") or []
    graphql_limited = any(isinstance(e, dict) and e.get("type") == "RATE_LIMITED" for e in errors)
    if response.status_code not in (403, 429) and not graphql_limited:
        return None
    headers = response.headers or {}
    if retry_after := headers.get("Retry-After"):
        try:
            return max(float(retry_after), 0)
        except ValueError:
            pass
    if headers.get("X-RateLimit-Remaining") == "0" and (reset := headers.get("X-RateLimit-Reset")):
        try:
            return max(float(reset) - time.time(), 0) + 1
        except ValueError:
            pass
    text = str((body or {}).get("message") or "") + " ".join(
        str(e.get("message") or "") for e in errors if isinstance(e, dict)
    )
    if graphql_limited or "rate limit" in text.lower():
        return 60
    return None


def graphql(query: str, variables: dict | None = None, repo: str | None = None) -> dict:
    """Run a GraphQL query with `repo`'s token. Returns {"data", "errors"}: partial results
    (some fields null, with errors) are allowed; no data at all raises. Rate limits are
    retried when GitHub asks for a short enough wait; otherwise they raise GitHubRateLimited."""
    for attempt in range(RATE_LIMIT_RETRIES + 1):
        response = _request(
            "POST",
            repo,
            "graphql",
            extra_headers={"Accept": MERGE_INFO_PREVIEW},
            json={"query": query, "variables": variables or {}},
        )
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            body = None
        wait = _rate_limit_wait(response, body)
        if wait is None:
            break
        if wait > RATE_LIMIT_MAX_WAIT or attempt == RATE_LIMIT_RETRIES:
            message = (
                _error_message(response)
                if response.status_code != 200
                else "API rate limit exceeded"
            )
            raise GitHubRateLimited(
                f"Rate limited by GitHub (retry in {round(wait)}s): {message}", response.status_code
            )
        _sleep(wait)
    if response.status_code != 200:
        raise GitHubError(_error_message(response), response.status_code)
    if body is None:
        raise GitHubError(f"Unexpected response from GitHub: {response.text[:200]}")
    errors = body.get("errors") or []
    if body.get("data") is None:
        messages = "; ".join(e.get("message", "") for e in errors if isinstance(e, dict))
        raise GitHubError(f"GraphQL: {messages or 'no data returned'}")
    return {"data": body["data"], "errors": errors}


def _author(node: dict | None) -> dict:
    # A deleted ("ghost") user comes back as a null author.
    node = node or {}
    return {"login": node.get("login"), "bot": node.get("__typename") == "Bot"}


def _error_for(errors: list, *path) -> str | None:
    for error in errors:
        if isinstance(error, dict) and tuple(error.get("path") or ())[: len(path)] == path:
            return error.get("message")
    return None


OPEN_PULLS_PAGE = 50

_OPEN_PULLS_FIELDS = """
    nameWithOwner mergeCommitAllowed squashMergeAllowed rebaseMergeAllowed
    pullRequests(
      states: OPEN, first: $first, after: $after, orderBy: {field: CREATED_AT, direction: DESC}
    ) {
      totalCount
      pageInfo { hasNextPage endCursor }
      nodes {
        id number title url isDraft createdAt baseRefName headRefName headRefOid
        additions deletions reviewDecision author { login __typename }
        labels(first: 10) { nodes { name } }
        reviewRequests(first: 10) {
          nodes { requestedReviewer { __typename ... on User { login } ... on Team { slug } } }
        }
        commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }
        comments(last: 20) { nodes { createdAt author { login __typename } } }
        reviews(last: 20) { nodes { submittedAt author { login __typename } } }
      }
    }
"""


def _last_activity(pr: dict) -> dict | None:
    """Newest comment or submitted review on `pr` by a human other than its author, as
    {"login", "at", "kind"}; None when nobody else has said anything (among the last 20
    of each). Bots (CI, coverage...) don't count as someone looking at the PR."""
    owner = (pr.get("author") or {}).get("login")
    latest = None
    for kind, conn, when in (("comment", "comments", "createdAt"), ("review", "reviews", "submittedAt")):
        for item in ((pr.get(conn) or {}).get("nodes")) or []:
            who = (item or {}).get("author") or {}
            at = item.get(when) if item else None
            if not at or not who.get("login") or who["login"] == owner or who.get("__typename") == "Bot":
                continue
            if latest is None or at > latest["at"]:
                latest = {"login": who["login"], "at": at, "kind": kind}
    return latest


def _participants(pr: dict) -> list[str]:
    """Logins that commented or reviewed `pr` (among the last 20 of each)."""
    logins = {
        ((item or {}).get("author") or {}).get("login")
        for conn in ("comments", "reviews")
        for item in ((pr.get(conn) or {}).get("nodes")) or []
    }
    return sorted(login for login in logins if login)


def _review_requests(pr: dict) -> dict:
    """Requested reviewers of `pr`: user logins and team slugs."""
    users, teams = [], []
    for item in ((pr.get("reviewRequests") or {}).get("nodes")) or []:
        reviewer = (item or {}).get("requestedReviewer") or {}
        if reviewer.get("__typename") == "Team" and reviewer.get("slug"):
            teams.append(reviewer["slug"])
        elif reviewer.get("login"):
            users.append(reviewer["login"])
    return {"requested_reviewers": users, "requested_teams": teams}


def _ci_state(pr: dict) -> str | None:
    """Combined checks and statuses of the head commit: success, failure, pending, error,
    or None when it has none. EXPECTED (a required status not reported yet) is pending."""
    nodes = [n for n in ((pr.get("commits") or {}).get("nodes")) or [] if n]
    rollup = ((nodes[-1].get("commit") or {}).get("statusCheckRollup") or {}) if nodes else {}
    state = (rollup.get("state") or "").lower()
    return "pending" if state == "expected" else state or None


def list_open_pulls(repos: list[str], cursors: dict[str, str] | None = None) -> dict:
    """One page (newest first) of open PRs and the allowed merge methods of `repos`, in one
    query. All repos must share a token (see `token_key`). `cursors` maps a repo to the
    `cursor` of its previous page. A repo with more pages gets a "cursor". A repo that can't
    be read gets {"error"}; one whose PRs were only partly readable gets "error" and "pulls"."""
    cursors = cursors or {}
    params, fields, variables = ["$first: Int!"], [], {"first": OPEN_PULLS_PAGE}
    for i, repo in enumerate(repos):
        owner, name = repo.split("/", 1)
        params.append(f"$o{i}: String!, $n{i}: String!, $a{i}: String")
        body = _OPEN_PULLS_FIELDS.replace("$after", f"$a{i}")
        fields.append(f"r{i}: repository(owner: $o{i}, name: $n{i}) {{{body}}}")
        variables |= {f"o{i}": owner, f"n{i}": name, f"a{i}": cursors.get(repo)}
    query = f"query({', '.join(params)}) {{ viewer {{ login }} {' '.join(fields)} }}"
    result = graphql(query, variables, repos[0] if repos else None)
    data, errors = result["data"], result["errors"]

    out = {}
    for i, repo in enumerate(repos):
        node = data.get(f"r{i}")
        if node is None:
            out[repo] = {"error": _error_for(errors, f"r{i}") or "Repository not accessible"}
            continue
        prs = node.get("pullRequests")
        if prs is None:
            out[repo] = {
                "error": _error_for(errors, f"r{i}", "pullRequests")
                or "Could not list pull requests"
            }
            continue
        raw = prs.get("nodes") or []
        nodes = [n for n in raw if n]
        page = prs.get("pageInfo") or {}
        info = {
            "allowed": {
                "merge": bool(node.get("mergeCommitAllowed")),
                "squash": bool(node.get("squashMergeAllowed")),
                "rebase": bool(node.get("rebaseMergeAllowed")),
            },
            "cursor": page.get("endCursor") if page.get("hasNextPage") else None,
            "pulls": [
                {
                    "id": n["id"],
                    "number": n["number"],
                    "title": n.get("title"),
                    "url": n.get("url"),
                    "draft": bool(n.get("isDraft")),
                    "created_at": n.get("createdAt"),
                    "base": n.get("baseRefName"),
                    "head": n.get("headRefName"),
                    "head_sha": n.get("headRefOid"),
                    "review_decision": (n.get("reviewDecision") or "").lower() or None,
                    "author": _author(n.get("author")),
                    "last_activity": _last_activity(n),
                    "participants": _participants(n),
                    "additions": n.get("additions"),
                    "deletions": n.get("deletions"),
                    "labels": [
                        label["name"]
                        for label in ((n.get("labels") or {}).get("nodes")) or []
                        if label and label.get("name")
                    ],
                    **_review_requests(n),
                    "ci_state": _ci_state(n),
                }
                for n in nodes
            ],
        }
        if unreadable := len(raw) - len(nodes):
            reason = _error_for(errors, f"r{i}", "pullRequests") or "returned empty by GitHub"
            info["error"] = (
                f"{unreadable} open PR{'s' if unreadable > 1 else ''} not shown: {reason}"
            )
        out[repo] = info
    return {"viewer": (data.get("viewer") or {}).get("login"), "repos": out}


_PULL_DETAILS_QUERY = """
query($ids: [ID!]!) {
  nodes(ids: $ids) {
    ... on PullRequest {
      id
      mergeStateStatus
      reviews(last: 100) { totalCount nodes { state submittedAt author { login __typename } } }
      reviewThreads(last: 100) { totalCount nodes { isResolved } }
      comments(last: 50) { totalCount nodes { createdAt author { login __typename } } }
      commits(last: 1) { nodes { commit { committedDate } } }
    }
  }
}
"""


def pull_details(ids: list[str], repo: str) -> dict[str, dict]:
    """Review state of PRs by node id (up to 100, all readable with `repo`'s token).
    Reviews come back in REST shape, oldest first, ready for `summarize_reviews`.
    `latest_feedback_by` maps each login to its newest comment or submitted review."""
    data = graphql(_PULL_DETAILS_QUERY, {"ids": ids}, repo)["data"]
    out = {}
    for node in data.get("nodes") or []:
        if not node or not node.get("id"):
            continue
        reviews = node.get("reviews") or {}
        threads = node.get("reviewThreads") or {}
        comments = node.get("comments") or {}
        review_nodes = [r for r in reviews.get("nodes") or [] if r]
        thread_nodes = [t for t in threads.get("nodes") or [] if t]
        comment_nodes = [c for c in comments.get("nodes") or [] if c]
        # Bots (CI reports, AI reviewers) aren't feedback you need to act on.
        human_comments = [
            c for c in comment_nodes if (c.get("author") or {}).get("__typename") != "Bot"
        ]
        latest_feedback_by: dict[str, str] = {}
        for item, when in [(r, "submittedAt") for r in review_nodes] + [
            (c, "createdAt") for c in human_comments
        ]:
            login, at = (item.get("author") or {}).get("login"), item.get(when)
            if login and at and at > latest_feedback_by.get(login, ""):
                latest_feedback_by[login] = at
        commit_nodes = [c for c in (node.get("commits") or {}).get("nodes") or [] if c]
        out[node["id"]] = {
            # Lazily computed by GitHub (and a field error when unavailable): "unknown".
            "mergeable_state": (node.get("mergeStateStatus") or "unknown").lower(),
            "reviews": [
                {"user": {"login": (r.get("author") or {}).get("login")}, "state": r.get("state")}
                for r in review_nodes
            ],
            "unresolved_threads": sum(1 for t in thread_nodes if not t.get("isResolved")),
            "issue_comment_authors": [(c.get("author") or {}).get("login") for c in human_comments],
            "latest_feedback_by": latest_feedback_by,
            # Committer date, so a rebase or amend counts as new commits.
            "last_commit_at": (commit_nodes[-1].get("commit") or {}).get("committedDate")
            if commit_nodes
            else None,
            "details_truncated": any(
                (conn.get("totalCount") or 0) > len(nodes)
                for conn, nodes in (
                    (reviews, review_nodes),
                    (threads, thread_nodes),
                    (comments, comment_nodes),
                )
            ),
        }
    return out
