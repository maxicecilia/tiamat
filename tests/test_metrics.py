from datetime import UTC, datetime

import pytest
from sqlmodel import Session, select

from api import metrics
from api.db import engine
from api.models import Project, Release

NOW = datetime(2026, 11, 18, 12, tzinfo=UTC)


def _rel(project_id, tag, when, lead_hours=None, failed=False, tickets=()):
    return Release(
        project_id=project_id,
        tag=tag,
        published_at=when,
        created_at=when,
        lead_time_hours=lead_hours,
        is_failed=failed,
        tickets=list(tickets),
    )


@pytest.fixture
def releases(client, monkeypatch):
    monkeypatch.setattr(metrics, "utcnow", lambda: NOW)
    with Session(engine) as s:
        ids = {p.repo: p.id for p in s.exec(select(Project))}
    # Earlier tests edit these projects; pin the teams this module relies on.
    for repo, teams in {
        "acme/api": ["fnd"],
        "acme/web": ["beta", "fnd"],
        "acme/worker": ["fnd"],
    }.items():
        client.patch(f"/api/projects/{ids[repo]}", json={"teams": teams, "archived": False})
    with Session(engine) as s:
        rows = [
            _rel(
                ids["acme/api"], "a2", datetime(2026, 11, 10, tzinfo=UTC), 48, True, ["T-1", "T-2"]
            ),
            _rel(ids["acme/api"], "a1", datetime(2026, 11, 2, tzinfo=UTC), 24, False, ["T-3"]),
            _rel(ids["acme/web"], "w1", datetime(2026, 10, 15, tzinfo=UTC), 72),
            _rel(ids["acme/worker"], "k1", datetime(2026, 9, 1, tzinfo=UTC)),
            _rel(ids["acme/api"], "old", datetime(2026, 1, 1, tzinfo=UTC), 999, True),
        ]
        s.add_all(rows)
        s.commit()
    yield ids
    with Session(engine) as s:
        for r in s.exec(select(Release)):
            s.delete(r)
        s.commit()


def test_month_starts_crosses_year():
    starts = metrics.month_starts(3, datetime(2026, 2, 5, tzinfo=UTC))
    assert [d.strftime("%Y-%m") for d in starts] == ["2025-12", "2026-01", "2026-02"]


def test_overall_metrics(client, releases):
    m = client.get("/api/metrics", params={"months": 6}).json()
    assert [row["month"] for row in m["monthly"]] == [
        "2026-06",
        "2026-07",
        "2026-08",
        "2026-09",
        "2026-10",
        "2026-11",
    ]
    assert m["monthly"][-1]["partial"] is True
    nov = m["monthly"][-1]
    assert nov["deploys"] == 2
    assert nov["failures"] == 1
    assert nov["change_failure_rate"] == 50.0
    assert nov["avg_lead_time_days"] == 1.5
    assert nov["tickets"] == 3

    s = m["summary"]
    assert s["deploys"] == 4  # the January release is outside the window
    # Jun-Oct are complete; Nov 1 -> Nov 18 12:00 is 17.5 of 30 days.
    assert m["elapsed_months"] == round(5 + 17.5 / 30, 2)
    assert s["deploys_per_month"] == round(4 / (5 + 17.5 / 30), 2)
    assert s["change_failure_rate"] == 25.0
    assert s["avg_lead_time_days"] == 2.0  # (2 + 1 + 3) / 3
    assert s["median_lead_time_days"] == 2.0
    assert s["deploys_last_30_days"] == 2


def test_projects_in_several_teams_count_for_each(client, releases):
    m = client.get("/api/metrics").json()
    teams = {t["team"]: t for t in m["teams"]}
    # acme/web is in beta and fnd; acme/api and acme/worker only fnd.
    assert teams["beta"]["deploys"] == 1
    assert teams["fnd"]["deploys"] == 4
    assert m["summary"]["deploys"] == 4  # overall counts each release once


def test_team_filter_and_release_rows(client, releases):
    m = client.get("/api/metrics", params={"team": "Beta"}).json()
    assert m["team"] == "beta"
    assert m["summary"]["deploys"] == 1
    assert m["teams"] == []
    assert {p["name"] for p in m["by_project"]} == {"web"}

    rows = client.get("/api/releases", params={"team": "fnd"}).json()
    assert [r["tag"] for r in rows] == ["a2", "a1", "w1", "k1"]
    assert rows[0]["lead_time_days"] == 2.0
    assert rows[0]["is_failed"] is True


def test_empty_metrics(client, monkeypatch):
    monkeypatch.setattr(metrics, "utcnow", lambda: NOW)
    m = client.get("/api/metrics", params={"team": "nobody"}).json()
    assert m["summary"]["deploys"] == 0
    assert m["summary"]["change_failure_rate"] is None
    assert len(m["monthly"]) == 6


def test_offset_picks_a_complete_past_month(client, releases):
    # "Last month" on Nov 18 is all of October: nothing partial, nothing from November.
    m = client.get("/api/metrics", params={"months": 1, "offset": 1}).json()
    assert [row["month"] for row in m["monthly"]] == ["2026-10"]
    assert m["monthly"][0]["partial"] is False
    assert m["elapsed_months"] == 1.0
    assert m["summary"]["deploys"] == 1
    assert m["window_end"].startswith("2026-11-01")


def test_monthly_by_team(client, releases):
    m = client.get("/api/metrics", params={"months": 3}).json()
    by_team = m["monthly_by_team"]
    assert [r["deploys"] for r in by_team["fnd"]] == [1, 1, 2]  # Sep, Oct, Nov
    assert [r["deploys"] for r in by_team["beta"]] == [0, 1, 0]
    assert client.get("/api/metrics", params={"team": "fnd"}).json()["monthly_by_team"] == {}


def test_jira_keys():
    from api.attribution import jira_keys

    text = "S3-12 export (ML-4), utf-8 fix, s3-9, ABC-1x, S3-12 again"
    assert jira_keys([text, "FND-7: cleanup"]) == ["S3-12", "ML-4", "FND-7"]


@pytest.fixture
def shared_repo(client, releases):
    """acme/web is shared by beta (Jira ML) and fnd (Jira S3)."""
    teams = {t["name"]: t for t in client.get("/api/teams").json()}
    saved = {name: teams[name]["jira_projects"] for name in ("beta", "fnd")}
    for name, keys in {"beta": ["ML"], "fnd": ["s3"]}.items():
        client.patch(f"/api/teams/{teams[name]['id']}", json={"jira_projects": keys})
    web = releases["acme/web"]
    with Session(engine) as s:
        for tag, day, commits, tickets in [
            ("w-ml", 3, ["ML-1"], ["ML-1"]),
            ("w-both", 4, ["S3-1", "ML-2"], ["S3-1", "ML-2", "OPS-9"]),
            ("w-other", 5, ["OPS-1"], []),
        ]:
            r = _rel(web, tag, datetime(2026, 11, day, tzinfo=UTC), tickets=tickets)
            r.commit_tickets = commits
            s.add(r)
        s.commit()
    yield releases
    for name, keys in saved.items():
        client.patch(f"/api/teams/{teams[name]['id']}", json={"jira_projects": keys})


def test_shared_repo_splits_releases_by_commit_tickets(client, shared_repo):
    m = client.get("/api/metrics", params={"months": 3}).json()
    teams = {t["team"]: t for t in m["teams"]}
    # beta: w1 (no tickets -> every team), w-ml, w-both, w-other (no team's tickets).
    assert teams["beta"]["deploys"] == 4
    # fnd: its own 3 releases (a2, a1, k1) + w1, w-both, w-other.
    assert teams["fnd"]["deploys"] == 6
    assert m["summary"]["deploys"] == 7  # overall still counts each release once
    # Tickets of a split release count only for their team: beta gets ML-1 and ML-2.
    assert teams["beta"]["tickets"] == 2
    assert teams["fnd"]["tickets"] == 3 + 1  # T-1, T-2, T-3 (fnd-only repos) + S3-1
    assert [r["deploys"] for r in m["monthly_by_team"]["beta"]] == [0, 1, 3]

    beta = client.get("/api/metrics", params={"team": "beta", "months": 3}).json()
    assert beta["summary"]["deploys"] == 4
    assert beta["summary"]["tickets"] == 2

    rows = {r["tag"]: r for r in client.get("/api/releases", params={"team": "fnd"}).json()}
    assert "w-ml" not in rows
    assert rows["w-both"]["teams"] == ["beta", "fnd"]
    assert rows["w-other"]["teams"] == ["beta", "fnd"]
    every = {r["tag"]: r for r in client.get("/api/releases").json()}
    assert every["w-ml"]["teams"] == ["beta"]


def test_release_rows_follow_the_metrics_window(client, releases):
    # "Last month" on Nov 18 is October only.
    rows = client.get("/api/releases", params={"months": 1, "offset": 1}).json()
    assert [r["tag"] for r in rows] == ["w1"]
    assert rows[0]["teams"] == ["beta", "fnd"]


def test_project_filter(client, releases):
    m = client.get("/api/metrics", params={"project_id": releases["acme/api"]}).json()
    assert m["project_id"] == releases["acme/api"]
    assert m["projects"] == 1
    assert m["summary"]["deploys"] == 2
    assert [p["name"] for p in m["by_project"]] == ["api"]
    assert [t["team"] for t in m["teams"]] == ["fnd"]
    assert sum(r["deploys"] for r in m["monthly_by_team"]["fnd"]) == 2

    both = client.get(
        "/api/metrics", params={"project_id": releases["acme/web"], "team": "fnd"}
    ).json()
    assert both["summary"]["deploys"] == 1

    rows = client.get("/api/releases", params={"project_id": releases["acme/api"]}).json()
    assert [r["tag"] for r in rows] == ["a2", "a1"]


def test_release_rows_page_with_skip(client, releases):
    first = client.get("/api/releases", params={"limit": 2}).json()
    rest = client.get("/api/releases", params={"limit": 2, "skip": 2}).json()
    assert [r["tag"] for r in first + rest] == ["a2", "a1", "w1", "k1"]
    assert client.get("/api/releases", params={"skip": 4}).json() == []


def test_jira_url_is_exposed_without_credentials(client, monkeypatch):
    monkeypatch.setenv("JIRA_URL", "https://acme.atlassian.net/")
    monkeypatch.setenv("JIRA_USER", "bot@acme.test")
    monkeypatch.setenv("JIRA_TOKEN", "secret-token")
    res = client.get("/api/metrics")
    assert res.json()["jira_url"] == "https://acme.atlassian.net"
    assert "secret-token" not in res.text and "bot@acme.test" not in res.text
    monkeypatch.delenv("JIRA_URL")
    assert client.get("/api/metrics").json()["jira_url"] is None


def test_prereleases_are_listed_but_not_counted(client, releases):
    with Session(engine) as s:
        rc = _rel(releases["acme/api"], "a3-rc1", datetime(2026, 11, 12, tzinfo=UTC), 1, True)
        rc.prerelease = True
        s.add(rc)
        s.commit()
    m = client.get("/api/metrics", params={"project_id": releases["acme/api"]}).json()
    assert m["summary"]["deploys"] == 2
    assert m["summary"]["failures"] == 1
    rows = client.get("/api/releases", params={"project_id": releases["acme/api"]}).json()
    assert [(r["tag"], r["prerelease"]) for r in rows] == [
        ("a3-rc1", True),
        ("a2", False),
        ("a1", False),
    ]
