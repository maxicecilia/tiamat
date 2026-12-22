"""DORA-style metrics computed from stored releases (same definitions as `stats`, except
that a release counts when it was published, not at its tagged commit's date).

- Deployment frequency: releases per month (a release is a deploy).
- Lead time for changes: days from the oldest commit since the previous release.
- Change failure rate: share of releases whose notes carry a failure marker
  ([hotfix], [rollback], [revert], ...).
- Tickets: unique [ABC-123] references in release notes.

GitHub prereleases are not deploys: they count for none of these, and the release list
shows them marked.

A project with one team counts toward it. A project shared by several teams splits
its releases by the Jira keys in their commits (see api/attribution.py): a release
with S3 and ML tickets counts for both teams, and in each only that team's tickets.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from statistics import median

from sqlmodel import Session, select

from api.attribution import release_teams, team_tickets
from api.models import Project, Release, Team, utcnow
from api.releases import release_time, sort_key
from services import jira_api as jira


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


def _all_tickets(release: Release) -> int:
    return len(release.tickets)


def summarize(
    releases: list[Release], months: float, tickets_of: Callable[[Release], int] = _all_tickets
) -> dict:
    deploys = len(releases)
    failures = sum(1 for r in releases if r.is_failed)
    tickets = sum(tickets_of(r) for r in releases)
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


def monthly_rows(
    releases: list[Release],
    starts: list[datetime],
    now: datetime,
    tickets_of: Callable[[Release], int] = _all_tickets,
) -> list[dict]:
    rows = []
    for start in starts:
        end = next_month(start)
        bucket = [r for r in releases if start <= release_time(r) < end]
        row = summarize(bucket, 1, tickets_of)
        rows.append(
            {"month": start.strftime("%Y-%m"), "partial": end > now}
            | {k: row[k] for k in MONTHLY_KEYS}
        )
    return rows


class Attribution:
    """Which teams each release counts for, and how many of its tickets are theirs."""

    def __init__(self, projects: list[Project]):
        self.teams_of: dict[int, list[Team]] = {p.id: list(p.teams) for p in projects}
        self._cache: dict[int, list[str]] = {}

    def team_names(self, project_id: int) -> list[str]:
        return sorted(t.name for t in self.teams_of[project_id])

    def teams(self, release: Release) -> list[str]:
        if release.id not in self._cache:
            teams = release_teams(release, self.teams_of[release.project_id])
            self._cache[release.id] = sorted(t.name for t in teams)
        return self._cache[release.id]

    def tickets_for(self, team: str) -> Callable[[Release], int]:
        def count(release: Release) -> int:
            teams = self.teams_of[release.project_id]
            mine = next((t for t in teams if t.name == team), None)
            return team_tickets(release, mine, teams) if mine else len(release.tickets)

        return count


def compute(
    session: Session,
    months: int = 6,
    team: str | None = None,
    offset: int = 0,
    project_id: int | None = None,
) -> dict:
    """Metrics for `months` calendar months ending `offset` months ago (0 = up to now),
    optionally for one team and/or one project."""
    now = utcnow()
    starts = month_starts(months, now, offset)
    window_start, window_end = starts[0], next_month(starts[-1])

    projects = session.exec(select(Project).where(Project.archived.is_(False))).all()
    attribution = Attribution(projects)
    if team:
        projects = [p for p in projects if team in attribution.team_names(p.id)]
    if project_id is not None:
        projects = [p for p in projects if p.id == project_id]
    ids = {p.id for p in projects}

    releases = (
        [
            r
            for r in session.exec(
                select(Release).where(Release.project_id.in_(ids), Release.prerelease.is_(False))
            ).all()
            if window_start <= release_time(r) < window_end
        ]
        if ids
        else []
    )
    tickets_of = _all_tickets
    if team:
        # Releases of shared projects count only when they carry the team's tickets.
        releases = [r for r in releases if team in attribution.teams(r)]
        tickets_of = attribution.tickets_for(team)

    span = elapsed_months(starts, now)
    last_30 = [r for r in releases if release_time(r) >= now - timedelta(days=30)]
    summary = summarize(releases, span, tickets_of) | {
        "deploys_last_30_days": len(last_30),
        "tickets_last_30_days": sum(tickets_of(r) for r in last_30),
    }

    by_project = []
    for p in sorted(projects, key=lambda p: (not p.starred, p.name)):
        mine = [r for r in releases if r.project_id == p.id]
        by_project.append(
            {
                "project_id": p.id,
                "name": p.name,
                "repo": p.repo,
                "teams": attribution.team_names(p.id),
                "starred": p.starred,
            }
            | summarize(mine, span, tickets_of)
        )

    by_team = []
    monthly_by_team = {}
    if not team:
        names = sorted({t for p in projects for t in attribution.team_names(p.id)})
        for name in names:
            member_ids = {p.id for p in projects if name in attribution.team_names(p.id)}
            mine = [r for r in releases if name in attribution.teams(r)]
            counter = attribution.tickets_for(name)
            by_team.append(
                {"team": name, "projects": len(member_ids)} | summarize(mine, span, counter)
            )
            monthly_by_team[name] = monthly_rows(mine, starts, now, counter)

    return {
        "months": months,
        "offset": offset,
        "team": team,
        "project_id": project_id,
        "window_start": window_start,
        "window_end": window_end,
        "elapsed_months": round(span, 2),
        "generated_at": now,
        "projects": len(projects),
        "summary": summary,
        "monthly": monthly_rows(releases, starts, now, tickets_of),
        # A release of a shared project counts for each team whose tickets it carries.
        "monthly_by_team": monthly_by_team,
        "teams": by_team,
        "by_project": by_project,
        "jira_url": jira.base_url(),
    }


def release_rows(
    session: Session,
    months: int,
    team: str | None,
    limit: int,
    offset: int = 0,
    project_id: int | None = None,
    skip: int = 0,
) -> list[dict]:
    """Newest releases in the same calendar window as `compute`, `skip` rows in."""
    starts = month_starts(months, utcnow(), offset)
    window_start, window_end = starts[0], next_month(starts[-1])
    all_projects = session.exec(select(Project).where(Project.archived.is_(False))).all()
    attribution = Attribution(all_projects)
    projects = {
        p.id: p
        for p in all_projects
        if (not team or team in attribution.team_names(p.id))
        and (project_id is None or p.id == project_id)
    }
    rows = (
        [
            r
            for r in session.exec(select(Release).where(Release.project_id.in_(list(projects))))
            if window_start <= release_time(r) < window_end
            and (not team or team in attribution.teams(r))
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
            "prerelease": r.prerelease,
            "tickets": r.tickets,
            # Teams this release counts for (shared projects split by commit tickets).
            "teams": attribution.teams(r),
        }
        for r in rows[skip : skip + limit]
    ]
