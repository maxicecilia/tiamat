"""DORA-style metrics computed from stored releases (same definitions as `stats`).

- Deployment frequency: releases per month (a release is a deploy).
- Lead time for changes: days from the oldest commit since the previous release.
- Change failure rate: share of releases whose notes carry a failure marker
  ([hotfix], [rollback], [revert], ...).
- Tickets: unique [ABC-123] references in release notes.

A project in several teams counts toward each of them.
"""

from datetime import UTC, datetime, timedelta
from statistics import median

from sqlmodel import Session, select

from api.models import Project, Release, utcnow
from api.releases import release_time, sort_key


def month_starts(months: int, now: datetime, offset: int = 0) -> list[datetime]:
    """First instant of each of `months` calendar months, oldest first, ending `offset`
    months before the current one (offset 0 includes the current, partial month)."""
    year, month = now.year, now.month
    for _ in range(offset):
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)
    starts = []
    for _ in range(months):
        starts.append(datetime(year, month, 1, tzinfo=UTC))
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)
    return starts[::-1]


def next_month(start: datetime) -> datetime:
    return datetime(start.year + (start.month == 12), start.month % 12 + 1, 1, tzinfo=UTC)


def elapsed_months(starts: list[datetime], now: datetime) -> float:
    """Months actually covered: the full months plus the elapsed part of the current one."""
    current = starts[-1]
    nxt = next_month(current)
    if now >= nxt:  # the window ended before this month: every month is complete
        return float(len(starts))
    return (len(starts) - 1) + (now - current) / (nxt - current)


def summarize(releases: list[Release], months: float) -> dict:
    deploys = len(releases)
    failures = sum(1 for r in releases if r.is_failed)
    tickets = sum(len(r.tickets) for r in releases)
    lead_days = [r.lead_time_hours / 24 for r in releases if r.lead_time_hours is not None]
    return {
        "deploys": deploys,
        "deploys_per_month": round(deploys / months, 2) if months else 0,
        "tickets": tickets,
        "tickets_per_month": round(tickets / months, 2) if months else 0,
        "failures": failures,
        "change_failure_rate": round(failures / deploys * 100, 1) if deploys else None,
        "avg_lead_time_days": round(sum(lead_days) / len(lead_days), 2) if lead_days else None,
        "median_lead_time_days": round(median(lead_days), 2) if lead_days else None,
        "lead_time_samples": len(lead_days),
    }


MONTHLY_KEYS = (
    "deploys",
    "tickets",
    "failures",
    "change_failure_rate",
    "avg_lead_time_days",
    "median_lead_time_days",
)


def monthly_rows(releases: list[Release], starts: list[datetime], now: datetime) -> list[dict]:
    rows = []
    for start in starts:
        end = next_month(start)
        bucket = [r for r in releases if start <= release_time(r) < end]
        row = summarize(bucket, 1)
        rows.append(
            {"month": start.strftime("%Y-%m"), "partial": end > now}
            | {k: row[k] for k in MONTHLY_KEYS}
        )
    return rows


def compute(session: Session, months: int = 6, team: str | None = None, offset: int = 0) -> dict:
    """Metrics for `months` calendar months ending `offset` months ago (0 = up to now)."""
    now = utcnow()
    starts = month_starts(months, now, offset)
    window_start, window_end = starts[0], next_month(starts[-1])

    projects = session.exec(select(Project).where(Project.archived.is_(False))).all()
    teams_of = {p.id: sorted(t.name for t in p.teams) for p in projects}
    if team:
        projects = [p for p in projects if team in teams_of[p.id]]
    ids = {p.id for p in projects}

    releases = (
        [
            r
            for r in session.exec(select(Release).where(Release.project_id.in_(ids))).all()
            if window_start <= release_time(r) < window_end
        ]
        if ids
        else []
    )

    span = elapsed_months(starts, now)
    last_30 = [r for r in releases if release_time(r) >= now - timedelta(days=30)]
    summary = summarize(releases, span) | {
        "deploys_last_30_days": len(last_30),
        "tickets_last_30_days": sum(len(r.tickets) for r in last_30),
    }

    by_project = []
    for p in sorted(projects, key=lambda p: (not p.starred, p.name)):
        mine = [r for r in releases if r.project_id == p.id]
        by_project.append(
            {
                "project_id": p.id,
                "name": p.name,
                "repo": p.repo,
                "teams": teams_of[p.id],
                "starred": p.starred,
            }
            | summarize(mine, span)
        )

    by_team = []
    monthly_by_team = {}
    if not team:
        names = sorted({t for ts in teams_of.values() for t in ts})
        for name in names:
            member_ids = {pid for pid, ts in teams_of.items() if name in ts}
            mine = [r for r in releases if r.project_id in member_ids]
            by_team.append({"team": name, "projects": len(member_ids)} | summarize(mine, span))
            monthly_by_team[name] = monthly_rows(mine, starts, now)

    return {
        "months": months,
        "offset": offset,
        "team": team,
        "window_start": window_start,
        "window_end": window_end,
        "elapsed_months": round(span, 2),
        "generated_at": now,
        "projects": len(projects),
        "summary": summary,
        "monthly": monthly_rows(releases, starts, now),
        # A project in several teams counts toward each of them.
        "monthly_by_team": monthly_by_team,
        "teams": by_team,
        "by_project": by_project,
    }


def release_rows(session: Session, months: int, team: str | None, limit: int) -> list[dict]:
    window_start = month_starts(months, utcnow())[0]
    projects = {p.id: p for p in session.exec(select(Project).where(Project.archived.is_(False)))}
    if team:
        projects = {pid: p for pid, p in projects.items() if team in {t.name for t in p.teams}}
    rows = (
        [
            r
            for r in session.exec(select(Release).where(Release.project_id.in_(list(projects))))
            if release_time(r) >= window_start
        ]
        if projects
        else []
    )
    rows.sort(key=sort_key, reverse=True)
    return [
        {
            "id": r.id,
            "project_id": r.project_id,
            "project_name": projects[r.project_id].name,
            "tag": r.tag,
            "name": r.name,
            "url": r.url,
            "released_at": release_time(r),
            "lead_time_days": round(r.lead_time_hours / 24, 2)
            if r.lead_time_hours is not None
            else None,
            "is_failed": r.is_failed,
            "tickets": r.tickets,
        }
        for r in rows[:limit]
    ]
