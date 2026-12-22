"""Created vs resolved bugs per day, from Jira.

Each team lists the Jira projects whose bugs count for it (`Team.jira_projects`); a Jira
project in several teams counts toward each. Bugs are issues of the JIRA_BUG_TYPES types.

- created: bugs whose Jira `created` falls on the day.
- resolved: bugs fixed on the day: they reached a done status (Jira's resolution date, or
  the status-category change for workflows that close without a resolution) with a
  resolution that is not in JIRA_NOT_FIXED_RESOLUTIONS. Reopened bugs count as open again.
- discarded: bugs closed on the day without a fix ("Won't Do", "Duplicate", "Cannot
  Reproduce" by default). They leave the backlog but are not resolved.
- open: bugs created by the end of the day and not closed by then (the backlog), so
  open changes by created - resolved - discarded. `resolutions` breaks down every closure.

Days are UTC calendar days.

The sync fetches, per run, every bug updated since the previous run plus every open bug,
so the backlog stays right without refetching history. Projects new to the sync get the
whole window, and so does every project when a sync asks for more days than any before.
A stored open bug the search no longer returns was deleted, moved to another
project or retyped: it is fetched by id and updated (so it stops counting) or deleted.
Only bugs of the teams' current Jira projects and JIRA_BUG_TYPES are counted.
"""

import logging
import threading
from datetime import UTC, date, datetime, time, timedelta
from statistics import median

from sqlmodel import Session, col, select

from api.models import JiraIssue, SyncRun, Team, utcnow
from api.releases import STALE_SYNC, fail_run
from services import jira_api as jira

log = logging.getLogger("tiamat.bugs")
SYNC_KIND = "jira"
_sync_lock = threading.Lock()
_start_lock = threading.Lock()
# Re-read a little before the previous run started, for clock skew and slow indexing.
OVERLAP = timedelta(hours=1)


def _aware(dt: datetime | None) -> datetime | None:
    return dt.replace(tzinfo=UTC) if dt and dt.tzinfo is None else dt


def parse_time(value: str | None) -> datetime | None:
    """Jira timestamps ("2026-11-19T21:17:44.973+0100") as aware UTC datetimes."""
    if not value:
        return None
    return datetime.fromisoformat(value).astimezone(UTC)


def team_projects(session: Session) -> dict[str, list[str]]:
    """Team name -> its Jira project keys, for teams that have any."""
    return {t.name: t.jira_projects for t in session.exec(select(Team)) if t.jira_projects}


def all_project_keys(session: Session) -> list[str]:
    return sorted({k for keys in team_projects(session).values() for k in keys})


# --- sync --------------------------------------------------------------------------------


def latest_run(session: Session) -> SyncRun | None:
    run = session.exec(
        select(SyncRun).where(SyncRun.kind == SYNC_KIND).order_by(col(SyncRun.id).desc())
    ).first()
    if run and run.status == "running" and not _is_running(run):
        fail_run(session, run, "Interrupted (Tiamat stopped during the sync)")
    return run


def _is_running(run: SyncRun | None) -> bool:
    return bool(run and run.status == "running" and utcnow() - _aware(run.started_at) < STALE_SYNC)


def start_run(session: Session, days: int) -> tuple[SyncRun, bool]:
    """Create a "running" SyncRun, or return the one already running. -> (run, created)"""
    with _start_lock:
        current = latest_run(session)
        if _is_running(current):
            return current, False
        run = SyncRun(kind=SYNC_KIND, started_at=utcnow(), details={"days": days})
        session.add(run)
        session.commit()
        session.refresh(run)
        return run, True


def _last_success(session: Session) -> SyncRun | None:
    return session.exec(
        select(SyncRun)
        .where(SyncRun.kind == SYNC_KIND, SyncRun.status == "success")
        .order_by(col(SyncRun.id).desc())
    ).first()


def _jql(keys: list[str], types: list[str], since: datetime) -> str:
    projects = ", ".join(jira.quote(k) for k in keys)
    issue_types = ", ".join(jira.quote(t) for t in types)
    # JQL dates are in the Jira user's time zone; a relative "-Nm" offset avoids that.
    minutes = max(1, int((utcnow() - since).total_seconds() // 60) + 1)
    return (
        f"project in ({projects}) AND issuetype in ({issue_types}) "
        f'AND (updated >= "-{minutes}m" OR statusCategory != Done) ORDER BY created ASC'
    )


def _resolved_at(fields: dict) -> datetime | None:
    if ((fields.get("status") or {}).get("statusCategory") or {}).get("key") != "done":
        return None
    return parse_time(fields.get("resolutiondate")) or parse_time(
        fields.get("statuscategorychangedate")
    )


def _upsert(session: Session, data: dict, now: datetime) -> bool:
    """Store one Jira issue. -> True if it is new."""
    f = data["fields"]
    issue = session.get(JiraIssue, int(data["id"]))
    created = issue is None
    if created:
        issue = JiraIssue(id=int(data["id"]))
    status = f.get("status") or {}
    issue.key = data["key"]
    issue.project_key = (f.get("project") or {}).get("key") or data["key"].split("-")[0]
    issue.issue_type = (f.get("issuetype") or {}).get("name") or ""
    issue.summary = f.get("summary")
    issue.status = status.get("name") or ""
    issue.status_category = (status.get("statusCategory") or {}).get("key") or ""
    issue.resolution = (f.get("resolution") or {}).get("name")
    issue.priority = (f.get("priority") or {}).get("name")
    issue.labels = list(f.get("labels") or [])
    issue.created_at = parse_time(f.get("created"))
    issue.resolved_at = _resolved_at(f)
    issue.updated_at = parse_time(f.get("updated"))
    issue.synced_at = now
    session.add(issue)
    return created


def _reconcile(
    session: Session, keys: list[str], types: list[str], seen: set[int], now: datetime
) -> dict:
    """Recheck stored open bugs the search did not return (every open bug in scope is in
    it): refetch each by id, so a moved or retyped one is updated out of scope, and delete
    the ones Jira no longer has."""
    stale = [
        issue
        for issue in session.exec(
            select(JiraIssue).where(
                col(JiraIssue.resolved_at).is_(None),
                col(JiraIssue.project_key).in_(keys),
                col(JiraIssue.issue_type).in_(types),
            )
        )
        if issue.id not in seen
    ]
    rechecked = removed = 0
    for issue in stale:
        data = jira.get_issue(issue.id)
        if data is None:
            session.delete(issue)
            removed += 1
        else:
            _upsert(session, data, now)
            rechecked += 1
    session.commit()
    return {"rechecked": rechecked, "removed": removed}


def sync_bugs(session: Session, days: int = 365, run: SyncRun | None = None) -> SyncRun:
    """Fetch bugs for every team's Jira projects (see the module docstring)."""
    with _sync_lock:
        if run is None:
            run = SyncRun(kind=SYNC_KIND, started_at=utcnow(), details={"days": days})
            session.add(run)
            session.commit()
        started = _aware(run.started_at)
        keys = all_project_keys(session)
        types = jira.bug_types()
        details: dict = {"days": days, "projects": keys, "issue_types": types, "errors": {}}
        try:
            if not keys:
                raise jira.JiraError("No team has Jira projects (Settings → Teams & tags)")
            previous = _last_success(session)
            prev = (previous.details or {}) if previous else {}
            known = set(prev.get("projects", []))
            covered = prev.get("history_days", prev.get("days", 0))
            if days > covered:
                known = set()  # a longer window than synced so far: refetch it for every project
            # Days of history every project has (a lower bound, as time passes).
            details["history_days"] = max(days, covered) if known >= set(keys) else days
            window_since = started - timedelta(days=days)
            # Projects already synced only need what changed since; new ones get the window.
            groups: list[tuple[datetime, list[str]]] = []
            if previous and known & set(keys):
                incremental = max(_aware(previous.started_at) - OVERLAP, window_since)
                groups.append((incremental, sorted(known & set(keys))))
            if set(keys) - known or not previous:
                groups.append((window_since, sorted(set(keys) - known) if previous else keys))
            added = updated = 0
            seen: set[int] = set()
            for since, group in groups:
                for n, data in enumerate(jira.search(_jql(group, types, since)), 1):
                    seen.add(int(data["id"]))
                    if _upsert(session, data, started):
                        added += 1
                    else:
                        updated += 1
                    if n % 200 == 0:
                        session.commit()
                session.commit()
            details |= {"added": added, "updated": updated}
            details |= _reconcile(session, keys, types, seen, started)
            run.status = "success"
        except Exception as exc:
            if not isinstance(exc, jira.JiraError):
                log.exception("Jira sync failed")
            session.rollback()
            details["errors"] = {"sync": str(exc)}
            run.status = "error"
        run.finished_at = utcnow()
        run.details = details
        session.add(run)
        session.commit()
        session.refresh(run)
        return run


# --- metrics -----------------------------------------------------------------------------


def _day(dt: datetime) -> date:
    return _aware(dt).astimezone(UTC).date()


def _end_of(day: date) -> datetime:
    return datetime.combine(day + timedelta(days=1), time(), tzinfo=UTC)


def _discarded(issue: JiraIssue, not_fixed: set[str]) -> bool:
    return bool(issue.resolution) and issue.resolution.lower() in not_fixed


def _summary(issues: list[JiraIssue], start: date, end: date) -> dict:
    not_fixed = jira.not_fixed_resolutions()
    created = [i for i in issues if start <= _day(i.created_at) <= end]
    closed = [i for i in issues if i.resolved_at and start <= _day(i.resolved_at) <= end]
    resolved = [i for i in closed if not _discarded(i, not_fixed)]
    discarded = len(closed) - len(resolved)
    days_to_resolve = [
        (_aware(i.resolved_at) - _aware(i.created_at)).total_seconds() / 86400 for i in resolved
    ]
    resolutions: dict[str, int] = {}
    for i in closed:
        name = i.resolution or "Done (no resolution)"
        resolutions[name] = resolutions.get(name, 0) + 1
    span = (end - start).days + 1
    return {
        "created": len(created),
        "resolved": len(resolved),
        "discarded": discarded,
        # Backlog change over the window.
        "net": len(created) - len(resolved) - discarded,
        "created_per_day": round(len(created) / span, 2),
        "resolved_per_day": round(len(resolved) / span, 2),
        "open": sum(1 for i in issues if i.resolved_at is None),
        "median_days_to_resolve": round(median(days_to_resolve), 1) if days_to_resolve else None,
        "resolutions": dict(sorted(resolutions.items(), key=lambda kv: -kv[1])),
    }


def daily_rows(issues: list[JiraIssue], start: date, end: date) -> list[dict]:
    not_fixed = jira.not_fixed_resolutions()
    created: dict[date, int] = {}
    resolved: dict[date, int] = {}
    discarded: dict[date, int] = {}
    for i in issues:
        created[_day(i.created_at)] = created.get(_day(i.created_at), 0) + 1
        if i.resolved_at:
            bucket = discarded if _discarded(i, not_fixed) else resolved
            bucket[_day(i.resolved_at)] = bucket.get(_day(i.resolved_at), 0) + 1
    # Backlog at the end of the day before the window, then rolled forward.
    before = _end_of(start - timedelta(days=1))
    open_ = sum(
        1
        for i in issues
        if _aware(i.created_at) < before
        and (i.resolved_at is None or _aware(i.resolved_at) >= before)
    )
    rows = []
    day = start
    while day <= end:
        c, r, d = created.get(day, 0), resolved.get(day, 0), discarded.get(day, 0)
        open_ += c - r - d
        rows.append(
            {"date": day.isoformat(), "created": c, "resolved": r, "discarded": d, "open": open_}
        )
        day += timedelta(days=1)
    return rows


def _issues(session: Session, keys: list[str]) -> list[JiraIssue]:
    if not keys:
        return []
    types = jira.bug_types()
    return list(
        session.exec(
            select(JiraIssue).where(
                col(JiraIssue.project_key).in_(keys), col(JiraIssue.issue_type).in_(types)
            )
        )
    )


def compute(
    session: Session,
    days: int = 90,
    team: str | None = None,
    start: date | None = None,
    end: date | None = None,
) -> dict:
    """Bugs in the last `days` days, or in [start, end] (calendar days, end capped at today)."""
    now = utcnow()
    today = _day(now)
    if start:
        end = min(end or today, today)
        start = min(start, end)
        days = (end - start).days + 1
    else:
        end = today
        start = end - timedelta(days=days - 1)
    mapping = team_projects(session)
    keys = mapping.get(team, []) if team else sorted({k for ks in mapping.values() for k in ks})
    issues = _issues(session, keys)

    by_team = []
    daily_by_team = {}
    if not team:
        for name, team_keys in sorted(mapping.items()):
            mine = [i for i in issues if i.project_key in team_keys]
            by_team.append({"team": name, "jira_projects": team_keys} | _summary(mine, start, end))
            daily_by_team[name] = daily_rows(mine, start, end)
    by_project = [
        {"project": key} | _summary([i for i in issues if i.project_key == key], start, end)
        for key in keys
    ]
    run = _last_success(session)
    return {
        "days": days,
        "team": team,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "jira_projects": keys,
        "issue_types": jira.bug_types(),
        "not_fixed_resolutions": sorted(jira.not_fixed_resolutions()),
        "synced_at": run.finished_at if run else None,
        "generated_at": now,
        "summary": _summary(issues, start, end),
        "daily": daily_rows(issues, start, end),
        "daily_by_team": daily_by_team,
        "teams": by_team,
        "by_project": by_project,
    }
