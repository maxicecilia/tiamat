"""PR Queue: open PRs across tracked repos, sorted into what needs your attention.

Live from GitHub GraphQL in two passes: a slim pass over every repo (grouped by token,
in chunks, paged up to MAX_PAGES), then review details for your own PRs and for others'
PRs you commented on. "You" is the GITHUB_TOKEN user. Drafts and bot PRs are returned
flagged (`draft`, `is_bot`); the UI hides them by default.

`cached_queue` keeps the last result for CACHE_TTL seconds (one build at a time, shared by
concurrent requests); `fetched_at` stays the time it was built.
"""

import logging
import os
import threading
import time
from collections import defaultdict
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime

import requests

from api.models import Project
from api.pulls import is_release_flow
from services import github_api as gh

log = logging.getLogger("tiamat.queue")

CHUNK = 10  # repos per pass-1 query; a chunk that times out is split in half and retried
MAX_PAGES = 10  # pass-1 pages per repo (of gh.OPEN_PULLS_PAGE); beyond that it is "truncated"
DETAILS_CHUNK = 100  # PR ids per pass-2 query (GitHub's `nodes` limit)
DEPENDABOT_LOGINS = {"dependabot", "dependabot[bot]", "app/dependabot"}
CACHE_TTL = 90  # seconds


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


def has_commits_since_my_feedback(pr: dict, me: str) -> bool:
    """Someone else's PR, not approved, with commits newer than your last comment or review.
    Needs pass-2 details; without them it is False."""
    mine = (pr.get("latest_feedback_by") or {}).get(me)
    last_commit = pr.get("last_commit_at")
    return bool(
        mine
        and last_commit
        and last_commit > mine
        and not gh.summarize_reviews(pr.get("reviews") or [])["approved"]
    )


def is_bot(author: dict | None) -> bool:
    return bool((author or {}).get("bot")) or is_dependabot(author)


def is_ready(pr: dict) -> bool:
    """GitHub's review decision says it is approved; a repo that doesn't require reviews has
    no decision, so then at least one approval and nobody still requesting changes."""
    decision = pr.get("review_decision")
    if decision is not None:
        return decision == "approved"
    return gh.summarize_reviews(pr.get("reviews") or [])["approved"]


def classify(pr: dict, me: str) -> str:
    """Which section a PR belongs to: "mine_ready", "mine_action", "mine_waiting",
    "needs_review", "reviewed" or "others". Drafts and bots are classified like any PR.
    Your PRs need their pass-2 details (reviews, unresolved_threads, issue_comment_authors);
    others' PRs you commented on need them to spot commits pushed since."""
    author = pr.get("author")
    if (author or {}).get("login") != me:  # a deleted (ghost) author is someone else
        if me in (pr.get("requested_reviewers") or []) or has_commits_since_my_feedback(pr, me):
            return "needs_review"
        return "reviewed" if me in (pr.get("participants") or []) else "others"

    ready = is_ready(pr)
    if ready and not pr.get("draft"):
        return "mine_ready"
    reviews = pr.get("reviews") or []
    commented = any(
        r.get("state") == "COMMENTED"
        and (login := (r.get("user") or {}).get("login"))
        and login != me
        for r in reviews
    )
    others_commented = any(a and a != me for a in pr.get("issue_comment_authors") or [])
    if (
        gh.summarize_reviews(reviews)["changes_requested_by"]
        or (pr.get("unresolved_threads") or 0) > 0
        or commented
        or others_commented
        or ready  # an approved draft: only you can mark it ready for review
    ):
        return "mine_action"
    return "mine_waiting"


SECTIONS = ("mine_ready", "mine_action", "mine_waiting", "needs_review", "reviewed", "others")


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


def _too_heavy(exc: gh.GitHubError) -> bool:
    """GitHub gave up on the query (gateway error, or it answered too slowly); a smaller one
    may pass. Not when GitHub is unreachable: splitting would only multiply the timeouts."""
    if isinstance(exc, gh.GitHubRateLimited):
        return False
    if isinstance(exc.__cause__, requests.ReadTimeout):
        return True
    message = str(exc).lower()
    return exc.status in (502, 504) or (
        message.startswith("graphql:") and ("timeout" in message or "something went wrong" in message)
    )


def _all_pages(chunk: list[str]) -> dict:
    """`gh.list_open_pulls` for `chunk`, following each repo's cursor up to MAX_PAGES.
    Each repo ends with "truncated" instead of "cursor"."""
    repos = gh.list_open_pulls(chunk)["repos"]
    cut_short: set[str] = set()
    for _ in range(MAX_PAGES - 1):
        cursors = {r: info["cursor"] for r, info in repos.items() if info.get("cursor")}
        if not cursors:
            break
        try:
            more = gh.list_open_pulls(list(cursors), cursors)["repos"]
        except gh.GitHubError as exc:
            more = {repo: {"error": str(exc)} for repo in cursors}
        for repo, info in more.items():
            prev = repos[repo]
            if "pulls" not in info:
                cut_short.add(repo)
                error = f"Could not load more open PRs: {info['error']}"
                repos[repo] = prev | {"cursor": None, "error": error}
                continue
            seen = {pr["id"] for pr in prev["pulls"]}
            merged = prev | {
                "pulls": prev["pulls"] + [pr for pr in info["pulls"] if pr["id"] not in seen],
                "cursor": info["cursor"],
            }
            if "error" in info:
                merged["error"] = "; ".join(filter(None, [prev.get("error"), info["error"]]))
            repos[repo] = merged
    for repo, info in repos.items():
        if "pulls" in info:
            info["truncated"] = bool(info.pop("cursor", None)) or repo in cut_short
    return repos


def _open_pulls(chunk: list[str]) -> list[tuple[list[str], dict | None, Exception | None]]:
    try:
        return [(chunk, _all_pages(chunk), None)]
    except gh.GitHubError as exc:
        if len(chunk) > 1 and _too_heavy(exc):
            log.info("PR queue: chunk of %d failed (%s), splitting", len(chunk), exc)
            mid = len(chunk) // 2
            return _open_pulls(chunk[:mid]) + _open_pulls(chunk[mid:])
        return [(chunk, None, exc)]


def _details(job: tuple[str, list[str]]) -> tuple[list[str], dict | None, Exception | None]:
    repo, ids = job
    try:
        return ids, gh.pull_details(ids, repo), None
    except gh.GitHubError as exc:
        return ids, None, exc


def _row(targets: list[dict], pr: dict, repo_allowed: dict) -> dict:
    # Several projects can track one repo: the PR belongs to all of them, and merges through
    # the one whose release flow it is (if any), since that project's branches set the rules.
    target = next(
        (t for t in targets if is_release_flow(pr["base"], pr["head"], t["base"], t["head"])),
        targets[0],
    )
    release_flow = is_release_flow(pr["base"], pr["head"], target["base"], target["head"])
    methods, reason = allowed_methods(release_flow, repo_allowed)
    author = pr["author"]
    return {
        "project_id": target["project_id"],
        "project_name": target["project_name"],
        "project_names": list(dict.fromkeys(t["project_name"] for t in targets)),
        "repo": target["repo"],
        "teams": list(dict.fromkeys(team for t in targets for team in t["teams"])),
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
        "draft": pr["draft"],
        "is_bot": is_bot(author),
        "ci_state": pr.get("ci_state"),
        "additions": pr.get("additions"),
        "deletions": pr.get("deletions"),
        "labels": pr.get("labels") or [],
        "requested_reviewers": pr.get("requested_reviewers") or [],
        "requested_teams": pr.get("requested_teams") or [],
        "release_flow": release_flow,
        "allowed_methods": methods,
        "merge_disabled_reason": reason,
    }


def build_queue(projects: list[Project]) -> dict:
    """The PR Queue sections for `projects`. A failing repo or chunk is reported in
    `errors`; only when every chunk fails does this raise (GitHubUncertain or GitHubError)."""
    targets: dict[str, list[dict]] = defaultdict(list)
    for snapshot in map(_snapshot, projects):
        targets[snapshot["repo"]].append(snapshot)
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
        pass1 = [part for parts in pool.map(_open_pulls, chunks) for part in parts]
    for chunk, result, exc in pass1:
        if exc is not None:
            log.warning("PR queue: chunk %s failed: %s", chunk, exc)
            failures.append(exc)
            errors += [_error(targets[r][0], str(exc)) for r in chunk]
            continue
        for repo in chunk:
            info = result.get(repo) or {"error": "Missing from GitHub's answer"}
            if "error" in info:
                errors.append(_error(targets[repo][0], info["error"]))
            if "pulls" not in info:
                continue
            if info["truncated"]:
                truncated.append({"project_id": targets[repo][0]["project_id"], "repo": repo})
            prs += [(pr, _row(targets[repo], pr, info["allowed"])) for pr in info["pulls"]]
    if pass1 and len(failures) == len(pass1):
        uncertain = next((f for f in failures if isinstance(f, gh.GitHubUncertain)), None)
        raise uncertain or failures[0]

    # Pass 2: review details, with the token of each PR's repo, for my own PRs and for
    # others' PRs I commented on (to spot commits pushed since).
    mine = [(pr, row) for pr, row in prs if (pr["author"] or {}).get("login") == me]
    followed = [
        (pr, row)
        for pr, row in prs
        if (pr["author"] or {}).get("login") != me and me in (pr.get("participants") or [])
    ]
    by_group: dict[str, list[tuple[dict, dict]]] = defaultdict(list)
    for pr, row in mine + followed:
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

    sections: dict[str, list[dict]] = {name: [] for name in SECTIONS}
    reported: set[str] = set()
    for pr, row in prs:
        detail = details.get(pr["id"])
        if detail is None and pr["id"] in failed_ids and row["repo"] not in reported:
            # Also for followed PRs, which can't be checked for new commits without them.
            reported.add(row["repo"])
            errors.append(_error(row, f"Could not read reviews: {failed_ids[pr['id']]}"))
        if pr["id"] in mine_ids or detail is not None:
            if detail is None:
                # Shown (not dropped) so the PR doesn't silently vanish; never ready.
                row |= {"mergeable_state": "unknown", "details_error": True}
                if row["repo"] not in reported:
                    reported.add(row["repo"])
                    errors.append(_error(row, "Could not read reviews: PR not returned by GitHub"))
                sections["mine_action"].append(row)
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
        sections[classify(pr, me)].append(row)

    return {
        "fetched_at": datetime.now(UTC).isoformat(),
        "me": me,
        **sections,
        "errors": errors,
        "truncated": truncated,
    }


def _error(target: dict, message: str) -> dict:
    return {"project_id": target["project_id"], "repo": target["repo"], "error": message}


# --- cache -------------------------------------------------------------------------------

_cache_lock = threading.Lock()
_cache: dict = {}  # "key", "expires", "result" of the last build
_building: dict[tuple, Future] = {}
# Bumped by invalidate_cache/drop_pull: a build started before it is not stored.
_generation = 0


def _cache_key(projects: list[Project]) -> tuple:
    snapshots = sorted(
        (s["project_id"], s["project_name"], s["repo"], s["base"], s["head"], tuple(s["teams"]))
        for s in map(_snapshot, projects)
    )
    return hash(os.getenv("GITHUB_TOKEN", "")), tuple(snapshots)


def cached_queue(projects: list[Project], refresh: bool = False) -> dict:
    """build_queue, served from the cache when it is younger than CACHE_TTL and was built for
    the same projects and token. `refresh` skips the cache, though it still joins a build
    already running for the same projects (that one is fresh too)."""
    key = _cache_key(projects)
    with _cache_lock:
        if not refresh and _cache.get("key") == key and time.monotonic() < _cache["expires"]:
            return _cache["result"]
        generation = _generation
        future = _building.get((key, generation))
        owner = future is None
        if owner:
            future = _building[(key, generation)] = Future()
    if not owner:
        return future.result()
    try:
        result = build_queue(projects)
    except BaseException as exc:
        future.set_exception(exc)
        raise
    finally:
        with _cache_lock:
            _building.pop((key, generation), None)
    with _cache_lock:
        if generation == _generation:
            _cache.update(key=key, expires=time.monotonic() + CACHE_TTL, result=result)
    future.set_result(result)
    return result


def invalidate_cache() -> None:
    global _generation
    with _cache_lock:
        _generation += 1
        _cache.clear()


def drop_pull(repo: str, number: int) -> None:
    """Take a merged PR out of the cached queue so its card goes away at once."""
    global _generation
    with _cache_lock:
        _generation += 1
        result = _cache.get("result")
        if result is None:
            return
        _cache["result"] = {
            name: [r for r in rows if not (r["repo"] == repo and r["number"] == number)]
            if name in SECTIONS
            else rows
            for name, rows in result.items()
        }
