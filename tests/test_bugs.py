from datetime import UTC, datetime

import pytest
from sqlmodel import Session, delete, select

from api import bugs
from api.db import engine
from api.models import JiraIssue, SyncRun, Team

NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)


def _issue(
    id_,
    key,
    created,
    *,
    category="new",
    status="To Do",
    resolved=None,
    resolution=None,
    status_changed=None,
    type_="Bug",
):
    return {
        "id": str(id_),
        "key": key,
        "fields": {
            "summary": f"bug {key}",
            "issuetype": {"name": type_},
            "project": {"key": key.split("-")[0]},
            "status": {"name": status, "statusCategory": {"key": category}},
            "resolution": {"name": resolution} if resolution else None,
            "resolutiondate": resolved,
            "statuscategorychangedate": status_changed or created,
            "priority": {"name": "Medium"},
            "labels": ["x"],
            "created": created,
            "updated": resolved or created,
        },
    }


ISSUES = [
    # Created before the window, resolved inside it.
    _issue(
        1,
        "S3-1",
        "2026-11-01T10:00:00.000+0000",
        category="done",
        status="Deployed",
        resolved="2026-11-18T09:00:00.000+0000",
        resolution="Done",
    ),
    # Created and still open.
    _issue(2, "S3-2", "2026-11-18T23:30:00.000-0300"),  # = Nov 19 02:30 UTC
    # Done without a resolution: the status-category change is the resolution time.
    _issue(
        3,
        "CMP-1",
        "2026-11-18T08:00:00.000+0000",
        category="done",
        status="Done",
        status_changed="2026-11-19T08:00:00.000+0000",
    ),
    # Has a stale resolution date but was reopened: open.
    _issue(
        4,
        "ML-1",
        "2026-11-19T08:00:00.000+0000",
        category="indeterminate",
        status="QA",
        resolved="2026-11-19T09:00:00.000+0000",
    ),
    # Not a bug type: ignored by metrics.
    _issue(5, "S3-3", "2026-11-19T08:00:00.000+0000", type_="Task"),
    # Closed as duplicate (still counts as resolved, broken down by resolution).
    _issue(
        6,
        "S3-4",
        "2026-11-19T08:00:00.000+0000",
        category="done",
        status="Closed",
        resolved="2026-11-20T08:00:00.000+0000",
        resolution="Duplicate",
    ),
]


@pytest.fixture
def jira(client, monkeypatch):
    monkeypatch.setattr(bugs, "utcnow", lambda: NOW)
    monkeypatch.setenv("JIRA_URL", "https://example.atlassian.net")
    monkeypatch.setenv("JIRA_USER", "me@example.com")
    monkeypatch.setenv("JIRA_TOKEN", "t")
    calls = []

    def search(jql):
        calls.append(jql)
        return iter(ISSUES)

    monkeypatch.setattr(bugs.jira, "search", search)
    with Session(engine) as s:
        for team in s.exec(select(Team)):
            team.jira_projects = bugs_seed().get(team.name, [])
            s.add(team)
        s.commit()
    yield calls
    with Session(engine) as s:
        s.exec(delete(JiraIssue))
        s.exec(delete(SyncRun).where(SyncRun.kind == bugs.SYNC_KIND))
        s.commit()


def bugs_seed():
    from api.seed import DEFAULT_JIRA_PROJECTS

    return DEFAULT_JIRA_PROJECTS


def test_seed_assigns_default_jira_projects(client):
    teams = {t["name"]: t["jira_projects"] for t in client.get("/api/teams").json()}
    assert teams["fnd"] == ["S3", "FND", "CMP"]
    assert teams["ml"] == ["ML"]


def test_team_jira_projects_are_normalized(client):
    team = client.post(
        "/api/teams", json={"name": "jira-test", "jira_projects": [" ab ", "AB", ""]}
    )
    assert team.status_code == 201
    assert team.json()["jira_projects"] == ["AB"]
    updated = client.patch(f"/api/teams/{team.json()['id']}", json={"jira_projects": ["xy", "zz"]})
    assert updated.json() == {
        "id": team.json()["id"],
        "name": "jira-test",
        "jira_projects": ["XY", "ZZ"],
    }
    renamed = client.patch(f"/api/teams/{team.json()['id']}", json={"name": "jira-test-2"})
    assert renamed.json()["jira_projects"] == ["XY", "ZZ"]
    client.delete(f"/api/teams/{team.json()['id']}")


def test_sync_stores_issues_and_resolution_times(jira):
    with Session(engine) as s:
        run = bugs.sync_bugs(s, days=30)
        assert run.status == "success", run.details
        assert run.details["added"] == len(ISSUES)
        assert run.details["projects"] == ["CMP", "FND", "ML", "S3"]
        rows = {i.key: i for i in s.exec(select(JiraIssue))}
    assert rows["S3-1"].resolved_at.replace(tzinfo=UTC) == datetime(2026, 11, 18, 9, tzinfo=UTC)
    assert rows["S3-2"].created_at.replace(tzinfo=UTC) == datetime(2026, 11, 19, 2, 30, tzinfo=UTC)
    assert rows["CMP-1"].resolved_at.replace(tzinfo=UTC) == datetime(2026, 11, 19, 8, tzinfo=UTC)
    assert rows["ML-1"].resolved_at is None
    # One query over the whole window, including every open bug.
    assert len(jira) == 1
    assert 'project in ("CMP", "FND", "ML", "S3")' in jira[0]
    assert 'issuetype in ("Bug")' in jira[0]
    assert 'updated >= "-43201m" OR statusCategory != Done' in jira[0]


def test_second_sync_is_incremental_and_new_projects_get_the_window(jira, monkeypatch):
    with Session(engine) as s:
        first = bugs.sync_bugs(s, days=30)
        ml = s.exec(select(Team).where(Team.name == "ml")).one()
        ml.jira_projects = ["ML", "NEW"]
        s.add(ml)
        s.commit()
        later = datetime(2026, 11, 20, 18, tzinfo=UTC)
        first.started_at = NOW
        s.add(first)
        s.commit()
        monkeypatch.setattr(bugs, "utcnow", lambda: later)
        run = bugs.SyncRun(kind=bugs.SYNC_KIND, started_at=later)
        run = bugs.sync_bugs(s, days=30, run=run)
    assert run.status == "success"
    assert run.details["updated"] == len(ISSUES) * 2
    incremental, full = jira[1:]
    assert 'project in ("CMP", "FND", "ML", "S3")' in incremental
    assert '"-421m"' in incremental  # 6 hours since the last run + 1 hour overlap
    assert 'project in ("NEW")' in full
    assert '"-43201m"' in full


def test_sync_error_is_recorded(jira, monkeypatch):
    def boom(jql):
        raise bugs.jira.JiraError("Jira rejected the credentials")

    monkeypatch.setattr(bugs.jira, "search", boom)
    with Session(engine) as s:
        run = bugs.sync_bugs(s, days=30)
    assert run.status == "error"
    assert run.details["errors"] == {"sync": "Jira rejected the credentials"}


def test_bug_metrics_per_day(jira, client):
    with Session(engine) as s:
        bugs.sync_bugs(s, days=30)
    data = client.get("/api/bugs?days=3").json()
    assert (data["start"], data["end"]) == ("2026-11-18", "2026-11-20")
    assert data["daily"] == [
        # S3-1 open since Nov 1; CMP-1 created Nov 18 -> 2 open, S3-1 resolved -> 1.
        {"date": "2026-11-18", "created": 1, "resolved": 1, "discarded": 0, "open": 1},
        # S3-2, ML-1, S3-4 created; CMP-1 resolved.
        {"date": "2026-11-19", "created": 3, "resolved": 1, "discarded": 0, "open": 3},
        # S3-4 closed as Duplicate: leaves the backlog without counting as resolved.
        {"date": "2026-11-20", "created": 0, "resolved": 0, "discarded": 1, "open": 2},
    ]
    s = data["summary"]
    assert (s["created"], s["resolved"], s["discarded"], s["net"], s["open"]) == (4, 2, 1, 1, 2)
    assert s["resolutions"] == {"Done": 1, "Done (no resolution)": 1, "Duplicate": 1}
    # Fixed bugs only: S3-1 (~17 days) and CMP-1 (1 day).
    assert s["median_days_to_resolve"] == 9.0
    teams = {t["team"]: t for t in data["teams"]}
    assert (teams["fnd"]["created"], teams["fnd"]["resolved"]) == (3, 2)
    assert (teams["ml"]["created"], teams["ml"]["open"]) == (1, 1)

    ml = client.get("/api/bugs?days=3&team=ML").json()
    assert ml["jira_projects"] == ["ML"]
    assert [d["created"] for d in ml["daily"]] == [0, 1, 0]
    assert ml["teams"] == []


def test_not_fixed_resolutions_are_configurable(jira, client, monkeypatch):
    with Session(engine) as s:
        bugs.sync_bugs(s, days=30)
    monkeypatch.setenv("JIRA_NOT_FIXED_RESOLUTIONS", "won't do, DONE")
    s = client.get("/api/bugs?days=3").json()["summary"]
    # "Done" now discards S3-1; Duplicate counts as resolved again.
    assert (s["resolved"], s["discarded"], s["open"]) == (2, 1, 2)


def test_daily_csv(jira, client):
    with Session(engine) as s:
        bugs.sync_bugs(s, days=30)
    response = client.get("/api/bugs/daily.csv?days=2")
    assert response.headers["content-type"].startswith("text/csv")
    lines = response.text.strip().splitlines()
    assert lines[0] == "date,team,created,resolved,discarded,open"
    assert "2026-11-19,all,3,1,0,3" in lines
    assert "2026-11-19,ml,1,0,0,1" in lines


def test_sync_endpoint_needs_jira_config(client, monkeypatch):
    monkeypatch.delenv("JIRA_TOKEN", raising=False)
    assert client.post("/api/bugs/sync").status_code == 503
    assert client.get("/api/status").json()["jira"] is False


def test_bug_calendar_window_and_daily_by_team(jira, client):
    with Session(engine) as s:
        bugs.sync_bugs(s, days=30)
    # The end is capped at today (Nov 20).
    data = client.get("/api/bugs", params={"start": "2026-11-19", "end": "2026-11-30"}).json()
    assert (data["start"], data["end"], data["days"]) == ("2026-11-19", "2026-11-20", 2)
    assert [d["created"] for d in data["daily"]] == [3, 0]
    by_team = data["daily_by_team"]
    assert [d["created"] for d in by_team["ml"]] == [1, 0]
    assert [d["date"] for d in by_team["fnd"]] == ["2026-11-19", "2026-11-20"]


def test_open_bugs_that_left_the_search_are_rechecked(jira, monkeypatch):
    with Session(engine) as s:
        bugs.sync_bugs(s, days=30)
    moved = _issue(2, "OTHER-9", "2026-11-18T23:30:00.000-0300")  # S3-2 moved away
    retyped = _issue(5, "S3-3", "2026-11-19T08:00:00.000+0000", type_="Task")
    deleted_id = 4  # ML-1
    fetched = []

    def get_issue(issue_id):
        fetched.append(issue_id)
        return {2: moved}.get(issue_id)

    # Only S3-2 and ML-1 are open bugs in scope that the next search leaves out.
    monkeypatch.setattr(bugs.jira, "search", lambda jql: iter([*ISSUES[:1], retyped, *ISSUES[5:]]))
    monkeypatch.setattr(bugs.jira, "get_issue", get_issue)
    with Session(engine) as s:
        run = bugs.sync_bugs(s, days=30)
        assert run.status == "success", run.details
        assert (run.details["rechecked"], run.details["removed"]) == (1, 1)
        assert sorted(fetched) == [2, deleted_id]
        assert s.get(JiraIssue, deleted_id) is None
        assert s.get(JiraIssue, 2).project_key == "OTHER"
        open_now = bugs.compute(s, days=3)["summary"]["open"]
    assert open_now == 0


def test_bugs_of_projects_no_team_has_do_not_count(jira, client):
    with Session(engine) as s:
        bugs.sync_bugs(s, days=30)
        ml = s.exec(select(Team).where(Team.name == "ml")).one()
        ml.jira_projects = []
        s.add(ml)
        s.commit()
        data = bugs.compute(s, days=3)
    assert "ML" not in data["jira_projects"]
    assert data["summary"]["open"] == 1  # S3-2; ML-1 no longer counts


def test_get_issue_returns_none_when_jira_has_no_such_issue(monkeypatch):
    monkeypatch.setenv("JIRA_URL", "https://example.atlassian.net")
    monkeypatch.setenv("JIRA_USER", "me@example.com")
    monkeypatch.setenv("JIRA_TOKEN", "t")

    class Resp:
        def __init__(self, status, body):
            self.status_code, self.ok, self._body, self.text = status, status < 400, body, ""

        def json(self):
            return self._body

    answers = {"1": Resp(200, {"id": "1", "key": "S3-1"}), "2": Resp(404, {})}
    urls = []

    def fake_request(method, url, **kwargs):
        urls.append((method, url, kwargs["params"]))
        return answers[url.rsplit("/", 1)[1]]

    monkeypatch.setattr(bugs.jira.requests, "request", fake_request)
    assert bugs.jira.get_issue(1)["key"] == "S3-1"
    assert bugs.jira.get_issue(2) is None
    assert urls[0][:2] == ("GET", "https://example.atlassian.net/rest/api/3/issue/1")
    assert "resolutiondate" in urls[0][2]["fields"]


def test_longer_window_refetches_every_project(jira, monkeypatch):
    with Session(engine) as s:
        first = bugs.sync_bugs(s, days=30)
        assert first.details["history_days"] == 30
        later = datetime(2026, 11, 20, 18, tzinfo=UTC)
        monkeypatch.setattr(bugs, "utcnow", lambda: later)
        shorter = bugs.sync_bugs(s, days=10, run=bugs.SyncRun(kind=bugs.SYNC_KIND, started_at=later))
        assert shorter.details["history_days"] == 30
        longer = bugs.sync_bugs(s, days=60, run=bugs.SyncRun(kind=bugs.SYNC_KIND, started_at=later))
        assert longer.details["history_days"] == 60
    assert '"-421m"' in jira[1]  # incremental
    assert 'project in ("CMP", "FND", "ML", "S3")' in jira[2]
    assert '"-86401m"' in jira[2]  # the whole 60 days again
