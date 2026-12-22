"""Pull release data from GitHub into the Release table and enrich it for metrics.

For each release this stores what `stats` computes on the fly:
- tickets and the failed-deployment flag, parsed from the release notes, and
- lead time: from the oldest commit since the previous release to the release, and
- the Jira keys in those commits' messages (splits shared projects between teams).

Both come from one GitHub compare per release (paged), so they are computed once and
kept (`enriched_at`, `commit_tickets`).
"""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from itertools import pairwise

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from api.attribution import jira_keys
from api.models import Project, Release, SyncRun, utcnow
from services import github_api as gh
from services.github import GitHubService

log = logging.getLogger("tiamat.releases")
# One sync at a time.
_sync_lock = threading.Lock()
# A "running" sync older than this was interrupted (e.g. the app restarted).
STALE_SYNC = timedelta(minutes=30)
# Syncs that may find no compare range (404) for a release before it is stored without
# lead time; a tag GitHub has not indexed yet usually shows up on the next one.
MAX_ENRICH_ATTEMPTS = 3


def _aware(dt: datetime | None) -> datetime | None:
    return dt.replace(tzinfo=UTC) if dt and dt.tzinfo is None else dt


def release_time(release: Release) -> datetime:
    """When the release went out: GitHub's published_at. Its `created_at` is the tagged
    commit's date, which can be days earlier (`stats` still uses it)."""
    return _aware(release.published_at or release.created_at)


def sort_key(release: Release):
    """Deterministic chronological order, even for tags created in the same second."""
    return (release_time(release), _aware(release.created_at), release.id or 0)


def _reset(release: Release) -> None:
    release.enriched_at = None
    release.lead_time_hours = None
    release.commit_tickets = None
    release.enrich_attempts = 0


def _next_deploys(releases) -> dict[str, Release]:
    """tag -> the next newer non-prerelease release, whose range starts at that tag."""
    nxt: dict[str, Release] = {}
    following = None
    for release in sorted(releases, key=sort_key, reverse=True):
        if following is not None:
            nxt[release.tag] = following
        if not release.prerelease:
            following = release
    return nxt


def _upsert(session: Session, project_id: int, releases: list[dict]) -> int:
    existing = {
        r.tag: r for r in session.exec(select(Release).where(Release.project_id == project_id))
    }
    before = {tag: r.tag for tag, r in _next_deploys(existing.values()).items()}
    # Tags whose place in the deploy chain changed: the deploy after them is re-paired.
    moved: set[str] = set()
    added = 0
    for data in releases:
        tag = data.get("tag_name")
        created = gh.parse_time(data.get("created_at"))
        published = gh.parse_time(data.get("published_at")) or created
        if not tag or not published:
            continue
        release = existing.get(tag)
        if release is None:
            release = Release(project_id=project_id, tag=tag, published_at=published)
            existing[tag] = release
            moved.add(tag)
            added += 1
        body = data.get("body") or ""
        release.name = data.get("name") or tag
        release.url = data.get("html_url")
        if release.lead_time_hours is not None and _aware(release.published_at) != published:
            # Lead time runs to the release time, so it moves with it.
            shift = (published - _aware(release.published_at)).total_seconds() / 3600
            release.lead_time_hours = round(release.lead_time_hours + shift, 2)
        release.published_at = published
        new_created = created or published
        if release.created_at is not None and _aware(release.created_at) != new_created:
            # Re-created tag: its lead time (and pairing) must be recomputed.
            _reset(release)
            moved.add(tag)
        release.created_at = new_created
        prerelease = bool(data.get("prerelease"))
        if release.prerelease != prerelease:
            release.prerelease = prerelease
            _reset(release)
            moved.add(tag)
        release.tickets = GitHubService.extract_tickets(body)
        release.is_failed = GitHubService.is_failed_deployment(body)
        session.add(release)
    after = _next_deploys(existing.values())
    for tag in moved:
        for neighbour in (existing.get(before.get(tag, "")), after.get(tag)):
            if neighbour is not None:
                _reset(neighbour)
    return added


def _fetch(repo: str, since: datetime):
    try:
        return gh.list_releases_since(repo, since), None
    except Exception as exc:  # noqa: BLE001 - one bad repo must not fail the whole sync
        return [], str(exc)


def _lead_time_jobs(
    session: Session, synced: list[tuple[int, str]]
) -> list[tuple[int, str, str, str]]:
    """(release_id, repo, previous_tag, tag) for releases not enriched yet: no lead time
    or no commit tickets (releases stored before commit tickets existed). Prereleases are
    skipped, so a release's range starts at the previous release, not a prerelease."""
    jobs = []
    for project_id, repo in synced:
        releases = sorted(
            session.exec(
                select(Release).where(Release.project_id == project_id, Release.prerelease.is_(False))
            ),
            key=sort_key,
        )
        for previous, current in pairwise(releases):
            if current.enriched_at is None or current.commit_tickets is None:
                jobs.append((current.id, repo, previous.tag, current.tag))
        # The oldest stored release has no previous one, so it gets no lead time; if an
        # older release is fetched later (a longer window) it is computed then.
    return jobs


def _compute_lead_time(job):
    release_id, repo, previous_tag, tag = job
    try:
        oldest, messages, truncated = gh.release_range(repo, previous_tag, tag)
        return release_id, oldest, jira_keys(messages), truncated, None
    except Exception as exc:  # noqa: BLE001
        return release_id, None, None, False, exc


_start_lock = threading.Lock()


def start_run(
    session: Session, months: int, project_id: int | None = None
) -> tuple[SyncRun, bool]:
    """Create a "running" SyncRun, or return the one already running. -> (run, created)
    `project_id` marks a one-project run (None = every project)."""
    with _start_lock:
        current = latest_run(session)
        if is_running(current):
            return current, False
        run = SyncRun(kind="releases", details={"months": months, "project_id": project_id})
        session.add(run)
        session.commit()
        session.refresh(run)
        return run, True


def sync_releases(
    session: Session, projects: list[Project], months: int = 6, run: SyncRun | None = None
) -> SyncRun:
    """Fetch releases from the last `months` months for `projects` and enrich them."""
    targets = [(p.id, p.repo) for p in projects]  # plain values for worker threads
    since = utcnow() - timedelta(days=months * 31)
    with _sync_lock:
        if run is None:
            run = SyncRun(kind="releases", details={"months": months})
            session.add(run)
            session.commit()
        try:
            details = _sync(session, targets, since)
            repo_errors = details["errors"]
            if repo_errors and len(repo_errors) >= len(targets):
                run.status = "error"
            elif repo_errors or details["lead_time_errors"]:
                run.status = "partial"
            else:
                run.status = "success"
        except Exception as exc:
            log.exception("Release sync failed")
            session.rollback()
            details = {"errors": {"sync": str(exc)}, "lead_time_errors": 0}
            run.status = "error"
        run.finished_at = utcnow()
        run.details = {
            "project_id": (run.details or {}).get("project_id"),
            "months": months,
            "projects": len(targets),
            **details,
        }
        session.add(run)
        session.commit()
        session.refresh(run)
        return run


def _sync(session: Session, targets: list[tuple[int, str]], since: datetime) -> dict:
    with ThreadPoolExecutor(max_workers=8) as pool:
        fetched = list(pool.map(lambda t: (t, *_fetch(t[1], since)), targets))

    added, errors, synced = 0, {}, []
    for (project_id, repo), releases, error in fetched:
        if error:
            errors[repo] = error
            continue
        try:
            added += _upsert(session, project_id, releases)
            session.commit()
            synced.append((project_id, repo))
        except IntegrityError as exc:
            session.rollback()
            errors[repo] = f"Could not save releases: {exc.orig}"

    jobs = _lead_time_jobs(session, synced)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_compute_lead_time, jobs))

    rows = (
        {
            r.id: r
            for r in session.exec(select(Release).where(col(Release.id).in_([j[0] for j in jobs])))
        }
        if jobs
        else {}
    )
    enriched, lead_errors, first_error, missing, truncated_ranges = 0, 0, None, 0, 0
    for n, (release_id, oldest, keys, truncated, error) in enumerate(results, 1):
        release = rows.get(release_id)
        if release is None:
            continue  # deleted during the sync
        if isinstance(error, gh.GitHubError) and error.status == 404:
            missing += 1
            release.enrich_attempts += 1
            if release.enrich_attempts < MAX_ENRICH_ATTEMPTS:
                session.add(release)
                continue
            log.info("No compare range for %s after %s tries", release.tag, release.enrich_attempts)
            oldest, keys = None, []
        elif error:
            # Leave enriched_at empty so the next sync retries.
            lead_errors += 1
            first_error = first_error or str(error)
            continue
        if oldest is not None:
            release.lead_time_hours = round(
                (release_time(release) - _aware(oldest)).total_seconds() / 3600, 2
            )
        truncated_ranges += truncated
        release.commit_tickets = keys
        release.enriched_at = utcnow()
        session.add(release)
        enriched += 1
        if n % 50 == 0:
            session.commit()  # keep progress if the process stops mid-way
    session.commit()
    if lead_errors:
        errors["lead times"] = f"{lead_errors} could not be computed (will retry): {first_error}"
    return {
        "added": added,
        "lead_times": enriched,
        "lead_time_errors": lead_errors,
        # Releases whose compare range was not found (deleted tag); retried a few times.
        "missing_ranges": missing,
        # Ranges with more commits than were read: oldest commit and Jira keys incomplete.
        "truncated_ranges": truncated_ranges,
        "errors": errors,
    }


def latest_run(session: Session) -> SyncRun | None:
    """The newest release sync; a "running" one that went stale is closed as interrupted."""
    run = session.exec(
        select(SyncRun).where(SyncRun.kind == "releases").order_by(col(SyncRun.id).desc())
    ).first()
    if run and run.status == "running" and not is_running(run):
        fail_run(session, run, "Interrupted (Tiamat stopped during the sync)")
    return run


def last_full_sync(session: Session) -> SyncRun | None:
    """The newest release sync of every project that finished (fully or partly): what the
    stored releases are as fresh as."""
    runs = session.exec(
        select(SyncRun)
        .where(SyncRun.kind == "releases", col(SyncRun.status).in_(("success", "partial")))
        .order_by(col(SyncRun.id).desc())
    )
    return next((r for r in runs if (r.details or {}).get("project_id") is None), None)


def fail_run(session: Session, run: SyncRun, message: str) -> None:
    run.status = "error"
    run.finished_at = utcnow()
    run.details = {**(run.details or {}), "errors": {"sync": message}}
    session.add(run)
    session.commit()
    session.refresh(run)


def close_interrupted_runs(session: Session) -> None:
    """On startup nothing can be running yet: close leftovers from a previous process."""
    for run in session.exec(select(SyncRun).where(SyncRun.status == "running")):
        fail_run(session, run, "Interrupted (Tiamat restarted during the sync)")


def is_running(run: SyncRun | None) -> bool:
    return bool(run and run.status == "running" and utcnow() - _aware(run.started_at) < STALE_SYNC)
