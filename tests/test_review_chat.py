import json
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlmodel import Session, delete

from api import review_chat
from api.db import engine
from api.models import ReviewChat

FAKE = Path(__file__).parent / "fixtures" / "fake_claude.py"
PR = "https://github.com/acme/api/pull/7"
pr: dict = {}  # what the fake GitHub says about PR, per test


@pytest.fixture(autouse=True)
def fake_claude(monkeypatch, tmp_path):
    script = tmp_path / "claude"
    # claude gets a scrubbed environment, so the fake's mode travels in a file instead.
    mode = tmp_path / "mode"
    script.write_text(
        f'#!/bin/sh\nexport FAKE_MODE="$(cat {mode} 2>/dev/null)"\nexec {sys.executable} {FAKE} "$@"\n'
    )
    script.chmod(0o755)
    monkeypatch.setenv("TIAMAT_CLAUDE_BIN", str(script))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-leak")
    review_chat._chats.clear()
    fake_mode.path = mode
    pr.update(state="open", approved=False, head_sha="sha-1")
    monkeypatch.setattr(review_chat, "pr_status", lambda url: dict(pr))
    monkeypatch.setattr(review_chat.gh, "is_configured", lambda: True)
    with Session(engine) as session:
        session.exec(delete(ReviewChat))
        session.commit()


class fake_mode:
    """How the fake claude behaves this test: hang, fail, stderr, or normal ("")."""

    path: Path

    @classmethod
    def set(cls, mode: str) -> None:
        cls.path.write_text(mode)


def wait_idle(client, chat_id):
    for _ in range(100):
        chat = client.get(f"/api/review-chats/{chat_id}").json()
        if not chat["busy"]:
            return chat
        time.sleep(0.05)
    raise AssertionError("chat never finished")


def test_review_runs_pr_review_skill_then_resumes(client):
    res = client.post("/api/review-chats", json={"pr_url": PR, "title": "Fix it"})
    assert res.status_code == 201
    chat = wait_idle(client, res.json()["id"])

    assert chat["session_id"] == "sess-1"
    assert [i["kind"] for i in chat["items"]] == ["user", "tool", "assistant"]
    assert chat["items"][1]["text"] == "Bash gh pr view 7"
    assert chat["items"][2]["text"] == f"You said: /pr-review {PR}"

    client.post(f"/api/review-chats/{chat['id']}/messages", json={"text": "any risks?"})
    chat = wait_idle(client, chat["id"])
    assert chat["items"][-1]["text"] == "You said: any risks?"


def test_same_pr_reuses_its_chat(client):
    first = client.post("/api/review-chats", json={"pr_url": PR}).json()
    wait_idle(client, first["id"])
    again = client.post("/api/review-chats", json={"pr_url": PR}).json()
    assert again["id"] == first["id"]
    listed = client.get("/api/review-chats").json()
    assert [c["id"] for c in listed] == [first["id"]]
    assert listed[0]["title"] == "acme/api #7"
    assert listed[0]["preview"] == f"You said: /pr-review {PR}"
    assert "items" not in listed[0]


def test_rejects_anything_but_a_github_pr_url(client):
    res = client.post(
        "/api/review-chats", json={"pr_url": "https://github.com/acme/api/pull/7; rm -rf ~"}
    )
    assert res.status_code == 422


def test_only_your_projects_prs(client):
    res = client.post("/api/review-chats", json={"pr_url": "https://github.com/evil/repo/pull/1"})
    assert res.status_code == 422


def test_cross_site_post_is_refused(client):
    res = client.post(
        "/api/review-chats", json={"pr_url": PR}, headers={"Origin": "https://evil.example"}
    )
    assert res.status_code == 403


def test_stop_kills_the_turn(client, monkeypatch):
    fake_mode.set("hang")
    chat = client.post("/api/review-chats", json={"pr_url": PR}).json()
    client.post(f"/api/review-chats/{chat['id']}/stop")
    chat = wait_idle(client, chat["id"])
    assert chat["items"][-1] == {"kind": "error", "text": "Stopped."}


def test_failed_first_turn_is_not_reused(client, monkeypatch):
    fake_mode.set("fail")
    first = client.post("/api/review-chats", json={"pr_url": PR}).json()
    first = wait_idle(client, first["id"])
    assert first["items"][-1]["kind"] == "error"
    fake_mode.set("")
    again = client.post("/api/review-chats", json={"pr_url": PR}).json()
    assert again["id"] != first["id"]


def test_noisy_stderr_does_not_hang(client, monkeypatch):
    fake_mode.set("stderr")
    chat = client.post("/api/review-chats", json={"pr_url": PR}).json()
    chat = wait_idle(client, chat["id"])
    assert chat["items"][-1]["kind"] == "assistant"


def test_reviews_survive_a_restart(client):
    chat = client.post("/api/review-chats", json={"pr_url": PR}).json()
    chat = wait_idle(client, chat["id"])

    review_chat._chats.clear()
    review_chat.load()

    assert client.get(f"/api/review-chats/{chat['id']}").json() == chat
    client.post(f"/api/review-chats/{chat['id']}/messages", json={"text": "still there?"})
    resumed = wait_idle(client, chat["id"])
    assert resumed["items"][-1]["text"] == "You said: still there?"


def test_turn_cut_off_by_a_crash_is_marked_interrupted(client):
    with Session(engine) as session:
        session.add(
            ReviewChat(
                id="crashed",
                pr_url=PR,
                title="t",
                session_id="sess-1",
                busy=True,
                items=[{"kind": "user", "text": "Review it"}],
            )
        )
        session.commit()
    review_chat.load()

    chat = client.get("/api/review-chats/crashed").json()
    assert chat["busy"] is False
    assert chat["items"][-1] == {"kind": "error", "text": review_chat.INTERRUPTED}
    with Session(engine) as session:
        assert session.get(ReviewChat, "crashed").busy is False


def test_shutdown_records_the_interruption(client, monkeypatch):
    fake_mode.set("hang")
    chat = client.post("/api/review-chats", json={"pr_url": PR}).json()
    client.portal.call(review_chat.shutdown)
    with Session(engine) as session:
        row = session.get(ReviewChat, chat["id"])
        assert row.busy is False
        assert row.items[-1] == {"kind": "error", "text": review_chat.INTERRUPTED}


def test_delete(client):
    chat = client.post("/api/review-chats", json={"pr_url": PR}).json()
    wait_idle(client, chat["id"])
    assert client.delete(f"/api/review-chats/{chat['id']}").status_code == 204
    assert client.get(f"/api/review-chats/{chat['id']}").status_code == 404
    with Session(engine) as session:
        assert session.get(ReviewChat, chat["id"]) is None


def _scheduled(client, hours=4):
    chat = client.post("/api/review-chats", json={"pr_url": PR}).json()
    wait_idle(client, chat["id"])
    res = client.put(f"/api/review-chats/{chat['id']}/schedule", json={"hours": hours})
    assert res.status_code == 200, res.text
    return res.json()


def _run_due(client, hours_later=5):
    later = datetime.now(UTC) + timedelta(hours=hours_later)
    client.portal.call(review_chat.run_due_rereviews, later)


def test_schedule_rereviews_new_commits_in_the_same_session(client):
    chat = _scheduled(client)
    assert chat["rereview_hours"] == 4 and chat["next_rereview_at"]

    _run_due(client, hours_later=1)  # not due yet
    assert len(client.get(f"/api/review-chats/{chat['id']}").json()["items"]) == 3

    pr["head_sha"] = "sha-2"
    _run_due(client)
    chat = wait_idle(client, chat["id"])
    assert chat["items"][-3]["text"] == "Scheduled re-review: new commits up to sha-2"
    assert "focus on what changed" in chat["items"][-1]["text"]
    assert chat["rereview_hours"] == 4
    assert chat["schedule_note"].endswith("re-reviewed sha-2")


def test_schedule_skips_when_nothing_changed(client):
    chat = _scheduled(client)
    _run_due(client)
    chat = client.get(f"/api/review-chats/{chat['id']}").json()
    assert not chat["busy"] and len(chat["items"]) == 3
    assert chat["schedule_note"].endswith("skipped, no new commits")
    assert chat["rereview_hours"] == 4


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"approved": True}, "PR approved"),
        ({"state": "merged"}, "PR merged"),
        ({"state": "closed"}, "PR closed"),
    ],
)
def test_schedule_stops_once_the_pr_is_done(client, change, reason):
    chat = _scheduled(client)
    pr.update(change, head_sha="sha-2")
    _run_due(client)
    chat = client.get(f"/api/review-chats/{chat['id']}").json()
    assert chat["rereview_hours"] is None and chat["next_rereview_at"] is None
    assert chat["schedule_note"].endswith(reason)
    assert not chat["busy"]


def test_cannot_schedule_an_approved_pr(client):
    chat = client.post("/api/review-chats", json={"pr_url": PR}).json()
    wait_idle(client, chat["id"])
    pr["approved"] = True
    res = client.put(f"/api/review-chats/{chat['id']}/schedule", json={"hours": 4})
    assert res.status_code == 409
    assert "approved" in res.json()["detail"]


def test_schedule_survives_restart_and_can_be_turned_off(client):
    chat = _scheduled(client, hours=8)
    review_chat._chats.clear()
    review_chat.load()
    assert client.get(f"/api/review-chats/{chat['id']}").json()["rereview_hours"] == 8

    res = client.put(f"/api/review-chats/{chat['id']}/schedule", json={"hours": None})
    assert res.json()["rereview_hours"] is None


def test_only_offered_intervals(client):
    chat = client.post("/api/review-chats", json={"pr_url": PR}).json()
    wait_idle(client, chat["id"])
    res = client.put(f"/api/review-chats/{chat['id']}/schedule", json={"hours": 1})
    assert res.status_code == 409


def test_post_comment_publishes_your_text_and_records_it(client, monkeypatch):
    posted = []

    def fake_comment(repo, number, body):
        posted.append((repo, number, body))
        return "https://github.com/acme/api/pull/7#issuecomment-1"

    monkeypatch.setattr(review_chat.gh, "comment_on_pull_request", fake_comment)
    chat = client.post("/api/review-chats", json={"pr_url": PR}).json()
    wait_idle(client, chat["id"])

    res = client.post(f"/api/review-chats/{chat['id']}/comment", json={"body": "Edited by me"})
    assert res.status_code == 200
    assert posted == [("acme/api", 7, "Edited by me")]
    assert res.json()["items"][-1] == {
        "kind": "posted",
        "text": "https://github.com/acme/api/pull/7#issuecomment-1",
    }


def test_post_comment_reports_github_errors(client, monkeypatch):
    def refuse(*_):
        raise review_chat.gh.GitHubError("Resource not accessible", 403)

    monkeypatch.setattr(review_chat.gh, "comment_on_pull_request", refuse)
    chat = client.post("/api/review-chats", json={"pr_url": PR}).json()
    wait_idle(client, chat["id"])
    res = client.post(f"/api/review-chats/{chat['id']}/comment", json={"body": "x"})
    assert res.status_code == 502
    assert "not accessible" in res.json()["detail"]


def test_post_comment_refused_cross_site(client):
    chat = client.post("/api/review-chats", json={"pr_url": PR}).json()
    wait_idle(client, chat["id"])
    res = client.post(
        f"/api/review-chats/{chat['id']}/comment",
        json={"body": "x"},
        headers={"Origin": "https://evil.example"},
    )
    assert res.status_code == 403


def test_approve_at_the_commit_you_saw_and_stop_the_schedule(client, monkeypatch):
    approvals = []

    def fake_approve(repo, number, sha, body):
        approvals.append((repo, number, sha, body))
        return "https://github.com/acme/api/pull/7#pullrequestreview-1"

    monkeypatch.setattr(review_chat.gh, "approve_pull_request", fake_approve)
    chat = _scheduled(client)
    assert client.get(f"/api/review-chats/{chat['id']}/pr").json()["head_sha"] == "sha-1"

    res = client.post(
        f"/api/review-chats/{chat['id']}/approve", json={"sha": "sha-1abc", "body": " LGTM "}
    )
    assert res.status_code == 409  # not the head on GitHub
    assert "new commits" in res.json()["detail"]
    pr["head_sha"] = "abcdef1234"
    res = client.post(
        f"/api/review-chats/{chat['id']}/approve", json={"sha": "abcdef1234", "body": " LGTM "}
    )
    assert res.status_code == 200, res.text
    assert approvals == [("acme/api", 7, "abcdef1234", "LGTM")]
    data = res.json()
    assert data["items"][-1]["kind"] == "approved"
    assert data["rereview_hours"] is None
    assert data["schedule_note"] == "Stopped: you approved the PR"


def test_cannot_approve_a_closed_pr(client):
    chat = client.post("/api/review-chats", json={"pr_url": PR}).json()
    wait_idle(client, chat["id"])
    pr.update(state="merged", head_sha="abcdef1234")
    res = client.post(f"/api/review-chats/{chat['id']}/approve", json={"sha": "abcdef1234"})
    assert res.status_code == 409
    assert "merged" in res.json()["detail"]


def test_unknown_chat_is_404(client):
    assert client.get("/api/review-chats/nope").status_code == 404


def test_subscription_login_is_used_not_an_api_key():
    assert "ANTHROPIC_API_KEY" not in review_chat._env()


def test_session_gets_only_what_claude_and_gh_need(monkeypatch):
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-secret")
    monkeypatch.setenv("JIRA_TOKEN", "jira-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "org-token")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "claude-token")
    env = review_chat._env()
    assert "SLACK_BOT_TOKEN" not in env and "JIRA_TOKEN" not in env
    assert env["GH_TOKEN"] == "org-token"
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "claude-token"
    monkeypatch.setenv("TIAMAT_REVIEW_GH_TOKEN", "read-only")
    assert review_chat._env()["GH_TOKEN"] == "read-only"


def test_bash_runs_sandboxed_and_files_stay_in_the_review_folder():
    chat = review_chat.Chat(id="c", pr_url=PR, title="", created_at=datetime.now(UTC))
    cmd = review_chat._command(chat, "hi")
    sandbox = json.loads(cmd[cmd.index("--settings") + 1])["sandbox"]
    assert sandbox["enabled"] and sandbox["failIfUnavailable"]
    assert sandbox["allowUnsandboxedCommands"] is False
    assert "api.github.com" in sandbox["network"]["allowedDomains"]
    assert f"Write(/{review_chat.workdir()}/c/**)" in cmd
    assert "Write" not in cmd and "Edit" not in cmd  # never everywhere


def test_missing_claude_is_503(client, monkeypatch):
    monkeypatch.setenv("TIAMAT_CLAUDE_BIN", "")
    monkeypatch.setattr(review_chat.shutil, "which", lambda _: None)
    res = client.post("/api/review-chats", json={"pr_url": PR})
    assert res.status_code == 503


def test_docker_without_a_claude_token_explains_setup_token(client, monkeypatch):
    monkeypatch.setenv("TIAMAT_IN_DOCKER", "1")
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    res = client.post("/api/review-chats", json={"pr_url": PR})
    assert res.status_code == 503
    assert "claude setup-token" in res.json()["detail"]
