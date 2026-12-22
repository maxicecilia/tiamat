from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from alembic import command
from sqlmodel import Session, select

from api import metrics, queue
from api.db import engine
from api.migrate import alembic_config
from api.models import Project, Release, SyncRun
from api.routers import deploys as deploys_router
from api.seed import seed_metrics_only_projects
from services import github_api as gh

NOW = datetime(2026, 11, 18, 12, tzinfo=UTC)
METRICS_ONLY = {"show_in_queue": False, "show_in_deploys": False}


def _repos(rows, key="repo"):
    return {r[key] for r in rows}


@pytest.fixture
def hidden(client):
    """A metrics-only project and one hidden from Metrics (but on the queue and Deploys)."""
    stats = client.post("/api/projects", json={"repo": "acme/stats", **METRICS_ONLY}).json()
    sandbox = client.post(
        "/api/projects", json={"repo": "acme/sandbox", "show_in_metrics": False}
    ).json()
    yield {"stats": stats, "sandbox": sandbox}
    with Session(engine) as s:
        for r in s.exec(select(Release)):
            s.delete(r)
        s.commit()
    for p in (stats, sandbox):
        client.delete(f"/api/projects/{p['id']}")


def test_migration_keeps_existing_projects_visible(tmp_path):
    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = alembic_config(url)
    command.upgrade(cfg, "d4903b344fe6")
    db = sa.create_engine(url)
    with db.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO project (repo, name, workflow_version, base_branch, head_branch,"
                " archived, starred, created_at, updated_at)"
                " VALUES ('acme/old', 'old', 'v1', 'main', 'release', 0, 0, '2026-01-01',"
                " '2026-01-01')"
            )
        )
    command.upgrade(cfg, "head")
    with db.connect() as conn:
        flags = conn.execute(
            sa.text("SELECT show_in_queue, show_in_deploys, show_in_metrics FROM project")
        ).one()
    assert tuple(flags) == (1, 1, 1)
    command.downgrade(cfg, "-1")
    command.upgrade(cfg, "head")
    db.dispose()


def test_metrics_only_project_needs_only_the_repo(client, hidden):
    stats = hidden["stats"]
    assert stats["name"] == "stats"
    assert (stats["show_in_queue"], stats["show_in_deploys"], stats["show_in_metrics"]) == (
        False,
        False,
        True,
    )
    assert stats["base_branch"] == "main" and stats["deploy_environments"] is None
    # Existing clients that don't send the flags get projects shown everywhere.
    plain = client.get("/api/projects").json()[0]
    assert plain["show_in_queue"] and plain["show_in_deploys"] and plain["show_in_metrics"]


def test_projects_surface_filter(client, hidden):
    def listed(surface):
        return _repos(client.get("/api/projects", params={"surface": surface}).json())

    assert "acme/stats" not in listed("queue") and "acme/sandbox" in listed("queue")
    assert "acme/stats" not in listed("deploys") and "acme/sandbox" in listed("deploys")
    assert "acme/stats" in listed("metrics") and "acme/sandbox" not in listed("metrics")
    # Without the filter, Settings still sees every project.
    assert {"acme/stats", "acme/sandbox"} <= _repos(client.get("/api/projects").json())
    assert client.get("/api/projects", params={"surface": "nope"}).status_code == 422

    client.patch(f"/api/projects/{hidden['sandbox']['id']}", json={"archived": True})
    assert "acme/sandbox" not in listed("queue")


def test_deploys_overview_skips_hidden_projects(client, hidden):
    rows = client.get("/api/deploys/overview").json()
    repos = {r["project"]["repo"] for r in rows}
    assert "acme/stats" not in repos and "acme/sandbox" in repos


def test_pending_and_pull_requests_skip_hidden_projects(client, monkeypatch, hidden):
    monkeypatch.setattr(gh, "is_configured", lambda: True)
    checked = []
    monkeypatch.setattr(
        "api.pulls.check", lambda projects, base, head: checked.extend(projects) or []
    )
    client.post("/api/pending", json={})
    assert "acme/stats" not in {p.repo for p in checked}
    assert "acme/sandbox" in {p.repo for p in checked}

    stats_id = hidden["stats"]["id"]
    r = client.post("/api/pending", json={"project_ids": [stats_id]})
    assert r.status_code == 404
    r = client.post(
        "/api/pull-requests",
        json={"targets": [{"project_id": stats_id, "base": "main", "head": "release"}]},
    )
    assert r.status_code == 404


def test_pr_queue_skips_hidden_projects(client, monkeypatch, hidden):
    monkeypatch.setattr(gh, "is_configured", lambda: True)
    built = []
    monkeypatch.setattr(queue, "build_queue", lambda projects: built.extend(projects) or {})
    assert client.get("/api/pr-queue").status_code == 200
    assert "acme/stats" not in {p.repo for p in built}
    assert "acme/sandbox" in {p.repo for p in built}


def test_changing_flags_clears_the_pr_queue_cache(client, hidden):
    queue._cache.update(key="k", expires=float("inf"), result={})
    client.patch(f"/api/projects/{hidden['sandbox']['id']}", json={"show_in_queue": False})
    assert queue._cache == {}


def test_metrics_skip_projects_hidden_from_metrics(client, monkeypatch, hidden):
    monkeypatch.setattr(metrics, "utcnow", lambda: NOW)
    when = datetime(2026, 11, 10, tzinfo=UTC)
    with Session(engine) as s:
        for key in ("stats", "sandbox"):
            pid = hidden[key]["id"]
            s.add(Release(project_id=pid, tag=f"{key}-1", published_at=when, created_at=when))
        s.commit()

    m = client.get("/api/metrics").json()
    assert "acme/stats" in _repos(m["by_project"])
    assert "acme/sandbox" not in _repos(m["by_project"])
    rows = client.get("/api/releases").json()
    assert "stats" in _repos(rows, "project_name")
    assert "sandbox" not in _repos(rows, "project_name")
    sandbox = client.get("/api/metrics", params={"project_id": hidden["sandbox"]["id"]}).json()
    assert sandbox["projects"] == 0 and sandbox["summary"]["deploys"] == 0


def test_release_sync_covers_metrics_or_deploys_projects(client, monkeypatch, hidden):
    monkeypatch.setattr(gh, "is_configured", lambda: True)
    synced = []

    def fake_sync(session, projects, months, run):
        synced.append({p.repo for p in projects})
        run.status = "success"
        run.finished_at = NOW
        session.add(run)
        session.commit()
        return run

    monkeypatch.setattr(deploys_router, "sync_releases", fake_sync)
    nowhere = client.post(
        "/api/projects",
        json={"repo": "acme/nowhere", **METRICS_ONLY, "show_in_metrics": False},
    ).json()
    try:
        assert client.post("/api/releases/sync").status_code == 202
        # Metrics-only and Deploys-only projects both need releases; hidden ones don't.
        assert {"acme/stats", "acme/sandbox"} <= synced[0]
        assert "acme/nowhere" not in synced[0]
        r = client.post("/api/releases/sync", params={"project_id": nowhere["id"]})
        assert r.status_code == 404
    finally:
        client.delete(f"/api/projects/{nowhere['id']}")
        with Session(engine) as s:
            for run in s.exec(select(SyncRun).where(SyncRun.kind == "releases")):
                s.delete(run)
            s.commit()


def test_deploy_and_release_refused_when_hidden_from_deploys(client, monkeypatch, hidden):
    monkeypatch.setattr(gh, "is_configured", lambda: True)
    stats_id = hidden["stats"]["id"]
    r = client.post("/api/deployments", json={"project_id": stats_id, "environment": "staging"})
    assert r.status_code == 422
    assert "not shown on Deploys" in r.json()["detail"]
    assert client.get(f"/api/projects/{stats_id}/next-version").status_code == 422
    r = client.post(f"/api/projects/{stats_id}/releases", json={"bump": "patch", "target": "main"})
    assert r.status_code == 422


def test_seed_creates_metrics_only_repos_once(client, monkeypatch):
    monkeypatch.setenv("METRICS_ONLY_REPOSITORIES", "acme/reports, acme/api")
    monkeypatch.setenv("ML_REPOSITORIES", "acme/reports")
    with Session(engine) as s:
        # acme/api already exists: left as the dashboard has it.
        assert seed_metrics_only_projects(s) == 1
    by_repo = {p["repo"]: p for p in client.get("/api/projects").json()}
    reports = by_repo["acme/reports"]
    assert (reports["show_in_queue"], reports["show_in_deploys"], reports["show_in_metrics"]) == (
        False,
        False,
        True,
    )
    assert [t["name"] for t in reports["teams"]] == ["ml"]
    assert by_repo["acme/api"]["show_in_deploys"] is True

    client.delete(f"/api/projects/{reports['id']}")
    with Session(engine) as s:
        assert seed_metrics_only_projects(s) == 0
        assert not s.exec(select(Project).where(Project.repo == "acme/reports")).first()
        for run in s.exec(select(SyncRun).where(SyncRun.kind == "seed-metrics-only")):
            s.delete(run)
        s.commit()
