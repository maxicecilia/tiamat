import csv
import io
from datetime import date

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query
from fastapi.responses import Response
from sqlmodel import Session

from api import bugs
from api.db import SessionDep, engine
from api.labels import normalize
from api.models import SyncRun
from api.releases import fail_run
from api.schemas import SyncRunRead
from services import jira_api as jira

router = APIRouter(prefix="/bugs", tags=["bugs"])


def _team(team: str | None) -> str | None:
    return normalize(team) if team and team.strip() else None


@router.get("")
def get_bugs(
    session: SessionDep,
    days: int = Query(90, ge=1, le=365),
    team: str | None = None,
    start: date | None = None,
    end: date | None = None,
):
    """Created vs resolved bugs per day, with totals per team and Jira project.

    `start`/`end` (UTC days, end capped at today) pick a calendar window instead of `days`."""
    return bugs.compute(session, days, _team(team), start, end)


@router.get("/daily.csv")
def daily_csv(
    session: SessionDep,
    days: int = Query(90, ge=1, le=365),
    team: str | None = None,
    start: date | None = None,
    end: date | None = None,
):
    """One row per day and team (or "all"): date, team, created, resolved, discarded, open."""
    team = _team(team)
    teams = [team] if team else [None, *sorted(bugs.team_projects(session))]
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["date", "team", "created", "resolved", "discarded", "open"])
    for name in teams:
        for row in bugs.compute(session, days, name, start, end)["daily"]:
            writer.writerow(
                [row["date"], name or "all"]
                + [row[k] for k in ("created", "resolved", "discarded", "open")]
            )
    return Response(
        out.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="bugs-daily.csv"'},
    )


def _run_sync(run_id: int, days: int) -> None:
    with Session(engine) as session:
        run = session.get(SyncRun, run_id)
        if run is None:
            return
        try:
            bugs.sync_bugs(session, days, run=run)
        except Exception as exc:  # noqa: BLE001 - never leave the run "running"
            session.rollback()
            fail_run(session, run, f"Sync failed to start: {exc}")


@router.post("/sync", response_model=SyncRunRead, status_code=202)
def sync(session: SessionDep, background: BackgroundTasks, days: int = Query(365, ge=1, le=730)):
    """Start a Jira bug sync in the background; poll /bugs/sync/latest for the result."""
    if not jira.is_configured():
        raise HTTPException(503, "JIRA_URL, JIRA_USER and JIRA_TOKEN must be set")
    run, created = bugs.start_run(session, days)
    if created:
        background.add_task(_run_sync, run.id, days)
    return run


@router.get("/sync/latest", response_model=SyncRunRead | None)
def latest_sync(session: SessionDep):
    return bugs.latest_run(session)
