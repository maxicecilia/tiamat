"""PR Queue: open PRs across tracked repos, sorted into what needs your attention.

Live from GitHub GraphQL in two passes: a slim pass over every repo (grouped by token,
in chunks), then review details for your own PRs only. "You" is the GITHUB_TOKEN user.
"""

import logging
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from api.models import Project
from api.pulls import is_release_flow
from services import github_api as gh

log = logging.getLogger("tiamat.queue")

CHUNK = 15  # repos per pass-1 query; lower it if chunks time out
DETAILS_CHUNK = 100  # PR ids per pass-2 query (GitHub's `nodes` limit)
DEPENDABOT_LOGINS = {"dependabot", "dependabot[bot]", "app/dependabot"}


def is_dependabot(author: dict | None) -> bool:
    login = (author or {}).get("login") or ""
    return login in DEPENDABOT_LOGINS or (
        bool((author or {}).get("bot")) and login.startswith("dependabot")
    )


def allowed_methods(release_flow: bool, repo_allowed: dict) -> tuple[list[str], str | None]:
    """Merge methods offered for a PR, and why none are when the list is empty."""
    candidates = ["merge"] if release_flow else list(gh.MERGE_METHODS)
    methods = [m for m in candidates if repo_allowed.get(m)]
    if methods:
        return methods, None
    return [], "Repo disallows merge commits" if release_flow else "Repo allows no merge method"


def classify(pr: dict, me: str) -> str | None:
    """Which section a PR belongs to: "pending", "mine_commented", "mine_approved" or None.
    Your PRs need their pass-2 details (reviews, unresolved_threads, issue_comment_authors)."""
    if pr.get("draft"):
        return None
    author = pr.get("author")
    if (author or {}).get("login") != me:  # a deleted (ghost) author is someone else
        return None if is_dependabot(author) else "pending"

    reviews = pr.get("reviews") or []
    summary = gh.summarize_reviews(reviews)
    if summary["approved"]:
        return "mine_approved"
    commented = any(
        r.get("state") == "COMMENTED"
        and (login := (r.get("user") or {}).get("login"))
        and login != me
        for r in reviews
    )
    others_commented = any(a and a != me for a in pr.get("issue_comment_authors") or [])
    if (
        summary["changes_requested_by"]
        or (pr.get("unresolved_threads") or 0) > 0
        or commented
        or others_commented
    ):
        return "mine_commented"
    return None


def _snapshot(project: Project) -> dict:
    # Plain values only: these go to worker threads.
    return {
        "project_id": project.id,
        "project_name": project.name,
        "repo": project.repo,
        "base": project.base_branch,
        "head": project.head_branch,
        "teams": [t.name for t in project.teams],
    }


def _open_pulls(chunk: list[str]) -> tuple[list[str], dict | None, Exception | None]:
    try:
        return chunk, gh.list_open_pulls(chunk), None
    except gh.GitHubError as exc:
        return chunk, None, exc


def _details(job: tuple[str, list[str]]) -> tuple[list[str], dict | None, Exception | None]:
    repo, ids = job
    try:
        return ids, gh.pull_details(ids, repo), None
    except gh.GitHubError as exc:
        return ids, None, exc


def _row(target: dict, pr: dict, repo_allowed: dict) -> dict:
    release_flow = is_release_flow(pr["base"], pr["head"], target["base"], target["head"])
    methods, reason = allowed_methods(release_flow, repo_allowed)
    author = pr["author"]
    return {
        "project_id": target["project_id"],
        "project_name": target["project_name"],
        "repo": target["repo"],
        "teams": target["teams"],
        "number": pr["number"],
        "title": pr["title"],
        "url": pr["url"],
        "author": author if author.get("login") else None,
        "base": pr["base"],
        "head": pr["head"],
        "created_at": pr["created_at"],
        "head_sha": pr["head_sha"],
        "review_decision": pr.get("review_decision"),
        "last_activity": pr.get("last_activity"),
        "mergeable_state": None,
        "approved_by": [],
        "changes_requested_by": [],
        "unresolved_threads": 0,
        "details_truncated": False,
        "details_error": False,
        "release_flow": release_flow,
        "allowed_methods": methods,
        "merge_disabled_reason": reason,
    }


def build_queue(projects: list[Project]) -> dict:
    """The three PR Queue sections for `projects`. A failing repo or chunk is reported in
    `errors`; only when every chunk fails does this raise (GitHubUncertain or GitHubError)."""
    targets = {t["repo"]: t for t in map(_snapshot, projects)}
    me = gh.token_login(None)
    if not me:
        raise gh.GitHubError("Could not determine GITHUB_TOKEN user")

    groups: dict[str, list[str]] = defaultdict(list)
    for repo in targets:
        groups[gh.token_key(repo)].append(repo)
    chunks = [
        repos[i : i + CHUNK] for repos in groups.values() for i in range(0, len(repos), CHUNK)
    ]

    errors: list[dict] = []
    truncated: list[dict] = []
    failures: list[Exception] = []
    prs: list[tuple[dict, dict]] = []  # (raw PR, row)
    with ThreadPoolExecutor(max_workers=8) as pool:
        pass1 = list(pool.map(_open_pulls, chunks))
    for chunk, result, exc in pass1:
        if exc is not None:
            log.warning("PR queue: chunk %s failed: %s", chunk, exc)
            failures.append(exc)
            errors += [_error(targets[r], str(exc)) for r in chunk]
            continue
        for repo in chunk:
            info = result["repos"].get(repo) or {"error": "Missing from GitHub's answer"}
            if "error" in info:
                errors.append(_error(targets[repo], info["error"]))
                continue
            if info["truncated"]:
                truncated.append({"project_id": targets[repo]["project_id"], "repo": repo})
            prs += [(pr, _row(targets[repo], pr, info["allowed"])) for pr in info["pulls"]]
    if chunks and len(failures) == len(chunks):
        uncertain = next((f for f in failures if isinstance(f, gh.GitHubUncertain)), None)
        raise uncertain or failures[0]

    # Pass 2: review details for my own non-draft PRs, with the token of each PR's repo.
    mine = [
        (pr, row) for pr, row in prs if not pr["draft"] and (pr["author"] or {}).get("login") == me
    ]
    by_group: dict[str, list[tuple[dict, dict]]] = defaultdict(list)
    for pr, row in mine:
        by_group[gh.token_key(row["repo"])].append((pr, row))
    jobs = [
        (items[0][1]["repo"], [pr["id"] for pr, _ in items[i : i + DETAILS_CHUNK]])
        for items in by_group.values()
        for i in range(0, len(items), DETAILS_CHUNK)
    ]
    mine_ids = {pr["id"] for pr, _ in mine}
    details: dict[str, dict] = {}
    failed_ids: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for ids, result, exc in pool.map(_details, jobs):
            if exc is not None:
                log.warning("PR queue: details failed: %s", exc)
                failed_ids |= dict.fromkeys(ids, str(exc))
            else:
                details |= result
                missing = [i for i in ids if i not in result]
                failed_ids |= dict.fromkeys(missing, "PR not returned by GitHub")

    sections: dict[str, list[dict]] = {"pending": [], "mine_commented": [], "mine_approved": []}
    reported: set[str] = set()
    for pr, row in prs:
        detail = details.get(pr["id"])
        if pr["id"] in mine_ids:
            if detail is None:
                # Shown (not dropped) so the PR doesn't silently vanish; never approved.
                row |= {"mergeable_state": "unknown", "details_error": True}
                if row["repo"] not in reported:
                    reported.add(row["repo"])
                    reason = failed_ids.get(pr["id"], "PR not returned by GitHub")
                    errors.append(_error(row, f"Could not read reviews: {reason}"))
                sections["mine_commented"].append(row)
                continue
            pr = pr | detail
            summary = gh.summarize_reviews(detail["reviews"])
            row |= {
                "mergeable_state": detail["mergeable_state"],
                "approved_by": summary["approved_by"],
                "changes_requested_by": summary["changes_requested_by"],
                "unresolved_threads": detail["unresolved_threads"],
                "details_truncated": detail["details_truncated"],
            }
        section = classify(pr, me)
        if section:
            sections[section].append(row)

    return {
        "fetched_at": datetime.now(UTC).isoformat(),
        "me": me,
        **sections,
        "errors": errors,
        "truncated": truncated,
    }


def _error(target: dict, message: str) -> dict:
    return {"project_id": target["project_id"], "repo": target["repo"], "error": message}
