"""PR review chats: headless Claude Code sessions driven from the dashboard.

Each turn runs `claude -p` with the user's own Claude Code login (no API key), resuming
the session from the previous turn. The live state is in memory and is saved to the
`reviewchat` table when a turn starts and ends, so chats survive restarts; a turn cut off
by a restart is marked interrupted. Streaming text in flight is not saved.
"""

import asyncio
import json
import logging
import os
import re
import shutil
import signal
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from sqlmodel import Session, select

from api.config import DATA_DIR
from api.db import engine
from api.models import ReviewChat
from services import github_api as gh

log = logging.getLogger("tiamat.review_chat")

# PR text is untrusted input. Claude may read anything, write only inside its review
# folder, and run Bash only inside Claude Code's sandbox (writes limited to that folder,
# network limited to GitHub). It never gets your other secrets (see _env), and these
# rules keep it from writing to GitHub through gh or fetching other sites.
ALLOWED_TOOLS = [
    "Read",
    "Grep",
    "Glob",
    "Skill",
    "Task",
    "TodoWrite",
    "Bash(gh pr view:*)",
    "Bash(gh pr diff:*)",
    "Bash(gh pr checks:*)",
    "Bash(gh pr list:*)",
    "Bash(gh repo view:*)",
    "Bash(gh api:*)",
    "mcp__claude_ai_Atlassian__getJiraIssue",
    "mcp__claude_ai_Atlassian__searchJiraIssuesUsingJql",
    "mcp__claude_ai_Atlassian_MCP__getJiraIssue",
    "mcp__claude_ai_Atlassian_MCP__searchJiraIssuesUsingJql",
]
DISALLOWED_TOOLS = [
    "NotebookEdit",
    "WebFetch",
    "WebSearch",
    # `gh api` is GET-only unless one of these turns it into a write.
    "Bash(gh api *-X*)",
    "Bash(gh api *--method*)",
    "Bash(gh api *-f *)",
    "Bash(gh api *-F *)",
    "Bash(gh api *--field*)",
    "Bash(gh api *--raw-field*)",
    "Bash(gh api *--input*)",
    "Bash(gh api graphql*)",
    "Bash(gh pr merge*)",
    "Bash(gh pr review*)",
    "Bash(gh pr comment*)",
    "Bash(gh pr close*)",
    "Bash(gh pr edit*)",
    "Bash(gh issue*)",
    "Bash(gh gist*)",
    "Bash(gh auth*)",
    "Read(~/.ssh/**)",
    "Read(~/.aws/**)",
    "Read(~/.config/**)",
    "Read(~/.netrc)",
    "Read(**/.env)",
    "Read(**/.env.*)",
]
GITHUB_DOMAINS = ["github.com", "api.github.com", "codeload.github.com"]


def _sandbox_settings() -> str:
    settings = {
        "enabled": True,
        "autoAllowBashIfSandboxed": True,
        # Never fall back to running Bash unsandboxed.
        "failIfUnavailable": True,
        "allowUnsandboxedCommands": False,
        "network": {"allowedDomains": GITHUB_DOMAINS},
    }
    if os.getenv("TIAMAT_IN_DOCKER") == "1":
        # Docker masks /proc, so bubblewrap can't mount its own (needs seccomp=unconfined).
        settings["enableWeakerNestedSandbox"] = True
    return json.dumps({"sandbox": settings})


# "posted" / "approved": a comment or approval you published from the chat; text is its URL.
ItemKind = Literal["user", "assistant", "tool", "error", "posted", "approved"]


@dataclass
class Item:
    kind: ItemKind
    text: str


@dataclass
class Chat:
    id: str
    pr_url: str
    title: str
    created_at: datetime
    session_id: str | None = None
    busy: bool = False
    items: list[Item] = field(default_factory=list)
    rereview_hours: int | None = None
    next_rereview_at: datetime | None = None
    reviewed_sha: str | None = None
    schedule_note: str | None = None
    _open_text: bool = False  # the last item is assistant text still streaming
    _proc: asyncio.subprocess.Process | None = None
    _stop_reason: str | None = None  # set when the turn is cut short on purpose

    def summary(self) -> dict:
        """public() without the transcript, plus the latest reply as a preview."""
        data = {k: v for k, v in self.public().items() if k != "items"}
        last = next((i for i in reversed(self.items) if i.kind in ("assistant", "error")), None)
        data["preview"] = " ".join(last.text.split())[:240] if last else None
        return data

    def public(self) -> dict:
        return {
            "id": self.id,
            "pr_url": self.pr_url,
            "title": self.title,
            "created_at": self.created_at.isoformat(),
            "session_id": self.session_id,
            "cwd": chat_dir(self),
            "busy": self.busy,
            "rereview_hours": self.rereview_hours,
            "next_rereview_at": self.next_rereview_at.isoformat()
            if self.next_rereview_at
            else None,
            "schedule_note": self.schedule_note,
            "reviewed_sha": self.reviewed_sha,
            "items": [{"kind": i.kind, "text": i.text} for i in self.items],
        }


PR_URL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)", re.ASCII)
REREVIEW_HOURS = (2, 4, 8, 24)


def pr_ref(pr_url: str) -> tuple[str, int]:
    match = PR_URL.fullmatch(pr_url)
    if not match:
        raise ValueError(f"Not a GitHub pull request URL: {pr_url}")
    return match.group(1), int(match.group(2))


_chats: dict[str, Chat] = {}
_tasks: set[asyncio.Task] = set()


class ClaudeUnavailable(RuntimeError):
    pass


class ChatBusy(RuntimeError):
    pass


def claude_bin() -> str:
    path = os.getenv("TIAMAT_CLAUDE_BIN") or shutil.which("claude")
    if not path:
        raise ClaudeUnavailable(
            "Claude Code (`claude`) is not installed or not on PATH. In Docker, rebuild the "
            "image (`docker compose up --build`)."
        )
    # On a Mac the Claude login lives in the Keychain, which a container can't read.
    if os.getenv("TIAMAT_IN_DOCKER") == "1" and not os.getenv("CLAUDE_CODE_OAUTH_TOKEN"):
        raise ClaudeUnavailable(
            "Claude Code isn't logged in inside Docker: run `claude setup-token` on your "
            "machine, put the token in .env as CLAUDE_CODE_OAUTH_TOKEN=..., then "
            "`docker compose up -d`."
        )
    return path


def get(chat_id: str) -> Chat | None:
    return _chats.get(chat_id)


def all_chats() -> list[Chat]:
    return sorted(_chats.values(), key=lambda c: c.created_at, reverse=True)


def for_pr(pr_url: str) -> Chat | None:
    """The PR's chat to reopen; one whose first turn never got a session starts over."""
    return next((c for c in all_chats() if c.pr_url == pr_url and (c.busy or c.session_id)), None)


STOPPED = "Stopped."
INTERRUPTED = (
    "Interrupted: Tiamat's API stopped while Claude was working. Send a message to continue."
)


def load() -> None:
    """Bring saved chats back into memory at startup."""
    with Session(engine) as session:
        rows = session.exec(select(ReviewChat)).all()
    for row in rows:
        chat = Chat(
            id=row.id,
            pr_url=row.pr_url,
            title=row.title,
            created_at=row.created_at,
            session_id=row.session_id,
            items=[Item(i["kind"], i["text"]) for i in row.items],
            rereview_hours=row.rereview_hours,
            next_rereview_at=_aware(row.next_rereview_at),
            reviewed_sha=row.reviewed_sha,
            schedule_note=row.schedule_note,
        )
        _chats[chat.id] = chat
        if row.busy:
            chat.items.append(Item("error", INTERRUPTED))
            _save(chat)


def _save(chat: Chat) -> None:
    with Session(engine) as session:
        session.merge(
            ReviewChat(
                id=chat.id,
                pr_url=chat.pr_url,
                title=chat.title,
                created_at=chat.created_at,
                session_id=chat.session_id,
                busy=chat.busy,
                items=[{"kind": i.kind, "text": i.text} for i in chat.items],
                rereview_hours=chat.rereview_hours,
                next_rereview_at=chat.next_rereview_at,
                reviewed_sha=chat.reviewed_sha,
                schedule_note=chat.schedule_note,
            )
        )
        session.commit()


async def delete(chat: Chat) -> None:
    chat._stop_reason = STOPPED
    await _kill(chat._proc)
    _chats.pop(chat.id, None)
    with Session(engine) as session:
        row = session.get(ReviewChat, chat.id)
        if row:
            session.delete(row)
            session.commit()


def _aware(value: datetime | None) -> datetime | None:
    # SQLite hands datetimes back naive; they were stored as UTC.
    return value.replace(tzinfo=UTC) if value and value.tzinfo is None else value


def start(pr_url: str, title: str, head_sha: str | None = None) -> Chat:
    claude_bin()
    chat = Chat(
        id=uuid.uuid4().hex,
        pr_url=pr_url,
        title=title,
        created_at=datetime.now(UTC),
        reviewed_sha=head_sha,
    )
    _chats[chat.id] = chat
    _begin_turn(chat, f"/pr-review {pr_url}", shown=f"Review {pr_url}")
    return chat


def send(chat: Chat, text: str) -> None:
    if chat.busy:
        raise ChatBusy("Claude is still answering")
    _begin_turn(chat, text, shown=text)


async def stop(chat: Chat) -> None:
    if chat.busy:
        chat._stop_reason = STOPPED
    await _kill(chat._proc, grace=0)


async def shutdown() -> None:
    busy = [c for c in _chats.values() if c.busy]
    for chat in busy:
        chat._stop_reason = INTERRUPTED
    await asyncio.gather(*(_kill(c._proc) for c in busy))
    # Let each turn record how it ended before giving up on it.
    if _tasks:
        await asyncio.wait(list(_tasks), timeout=5)
    for task in list(_tasks):
        task.cancel()
    await asyncio.gather(*_tasks, return_exceptions=True)


async def _kill(proc: asyncio.subprocess.Process | None, grace: float = 5) -> None:
    """Stop claude and everything it spawned (gh, MCP servers, subagents)."""
    if not proc or proc.returncode is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        if grace:
            try:
                await asyncio.wait_for(proc.wait(), grace)
                return
            except TimeoutError:
                pass
            os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


async def post_comment(chat: Chat, body: str) -> str:
    """Publish `body` as a PR comment. Only ever called from your click in the UI:
    Claude's own tools can't write to GitHub."""
    repo, number = pr_ref(chat.pr_url)
    url = await asyncio.to_thread(gh.comment_on_pull_request, repo, number, body)
    chat.items.append(Item("posted", url))
    chat._open_text = False
    _save(chat)
    return url


class ApproveRefused(RuntimeError):
    pass


async def approve(chat: Chat, sha: str, body: str = "") -> str:
    """Approve the PR at the commit you saw. Only ever called from your click in the UI."""
    status = await asyncio.to_thread(pr_status, chat.pr_url)
    if status["state"] != "open":
        raise ApproveRefused(f"The PR is {status['state']}")
    if status["head_sha"] != sha:
        raise ApproveRefused(
            f"The PR has new commits since you opened this (now at {status['head_sha'][:7]}); "
            "check them first"
        )
    repo, number = pr_ref(chat.pr_url)
    url = await asyncio.to_thread(gh.approve_pull_request, repo, number, sha, body)
    chat.items.append(Item("approved", url))
    chat._open_text = False
    if chat.rereview_hours:
        chat.rereview_hours = chat.next_rereview_at = None
        chat.schedule_note = "Stopped: you approved the PR"
    _save(chat)
    return url


class ScheduleRefused(RuntimeError):
    pass


def pr_status(pr_url: str) -> dict:
    """GitHub's view of the PR (blocking: call it off the event loop)."""
    repo, number = pr_ref(pr_url)
    return gh.pull_request_status(repo, number)


def _finished(status: dict) -> str | None:
    """Why there is nothing left to re-review, if anything."""
    if status["state"] in ("merged", "closed"):
        return f"PR {status['state']}"
    if status.get("approved"):
        return "PR approved"
    return None


async def set_schedule(chat: Chat, hours: int | None) -> None:
    """Re-review every `hours` while the PR is open and unapproved; None turns it off."""
    if hours is None:
        chat.rereview_hours = chat.next_rereview_at = chat.schedule_note = None
        _save(chat)
        return
    if hours not in REREVIEW_HOURS:
        raise ScheduleRefused(f"Pick one of {', '.join(map(str, REREVIEW_HOURS))} hours")
    status = await asyncio.to_thread(pr_status, chat.pr_url)
    if reason := _finished(status):
        raise ScheduleRefused(f"Nothing to re-review: {reason}")
    if not chat.reviewed_sha:
        # Older chats didn't record it; the review on screen is of the current head at best.
        chat.reviewed_sha = status["head_sha"]
    chat.rereview_hours = hours
    chat.next_rereview_at = datetime.now(UTC) + timedelta(hours=hours)
    chat.schedule_note = None
    _save(chat)


async def run_due_rereviews(now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    for chat in list(_chats.values()):
        if (
            chat.rereview_hours
            and chat.next_rereview_at
            and chat.next_rereview_at <= now
            and not chat.busy
        ):
            await _rereview(chat, now)


async def _rereview(chat: Chat, now: datetime) -> None:
    hours = chat.rereview_hours or REREVIEW_HOURS[0]
    chat.next_rereview_at = now + timedelta(hours=hours)
    stamp = now.astimezone().strftime("%b %-d %H:%M")
    try:
        status = await asyncio.to_thread(pr_status, chat.pr_url)
    except gh.GitHubError as exc:  # GitHub down or token gone: try again next round
        chat.schedule_note = f"{stamp}: couldn't check the PR ({exc})"
        _save(chat)
        return
    if reason := _finished(status):
        chat.rereview_hours = chat.next_rereview_at = None
        chat.schedule_note = f"Stopped {stamp}: {reason}"
        _save(chat)
        return
    head = status["head_sha"]
    if head == chat.reviewed_sha:
        chat.schedule_note = f"{stamp}: skipped, no new commits"
        _save(chat)
        return
    chat.reviewed_sha = head
    chat.schedule_note = f"{stamp}: re-reviewed {head[:7]}"
    if chat.session_id:
        prompt = (
            f"The PR has new commits (head is now {head}). Run /pr-review {chat.pr_url} "
            "again: focus on what changed since your last review, and say which of your "
            "earlier findings are fixed, still open, or newly introduced."
        )
    else:
        prompt = f"/pr-review {chat.pr_url}"
    _begin_turn(chat, prompt, shown=f"Scheduled re-review: new commits up to {head[:7]}")


def _begin_turn(chat: Chat, prompt: str, shown: str) -> None:
    chat.items.append(Item("user", shown))
    chat._open_text = False
    chat._stop_reason = None
    chat.busy = True
    _save(chat)
    task = asyncio.create_task(_run_turn(chat, prompt))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def _command(chat: Chat, prompt: str) -> list[str]:
    cmd = [
        claude_bin(),
        "-p",
        prompt,
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        # Explicit so a permissive defaultMode in the user's settings can't widen ALLOWED_TOOLS.
        "--permission-mode",
        "default",
        "--settings",
        _sandbox_settings(),
        "--allowedTools",
        *ALLOWED_TOOLS,
        # Files only in the review folder (scratch diffs, notes); `//` = absolute path.
        f"Write(/{chat_dir(chat)}/**)",
        f"Edit(/{chat_dir(chat)}/**)",
        "--disallowedTools",
        *DISALLOWED_TOOLS,
    ]
    if chat.session_id:
        cmd += ["--resume", chat.session_id]
    return cmd


_ENV_KEEP = {"PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TERM", "TMPDIR", "TZ"}
_ENV_KEEP_PREFIXES = ("LC_", "XDG_", "CLAUDE_CODE_", "SSL_CERT_", "NODE_EXTRA_CA_CERTS")


def _env() -> dict[str, str]:
    """Only what claude and gh need. Not the rest of .env (Slack, Jira, AWS...), since
    sandboxed Bash can read its environment; and no API key, which would bill the API
    instead of your Claude subscription."""
    env = {
        k: v for k, v in os.environ.items() if k in _ENV_KEEP or k.startswith(_ENV_KEEP_PREFIXES)
    }
    # A read-only token here means nothing in the session can write to GitHub at all.
    if token := os.getenv("TIAMAT_REVIEW_GH_TOKEN") or os.getenv("GITHUB_TOKEN"):
        env["GH_TOKEN"] = token
    return env


def chat_dir(chat: "Chat") -> str:
    """Each review's own folder, so one PR's scratch files (diffs, notes) never mix with
    another's. Claude finds a session to resume only from the folder it started in, so
    reviews begun before per-review folders keep the shared one."""
    own = Path(workdir()) / chat.id
    if chat.session_id and not own.is_dir():
        return workdir()
    own.mkdir(parents=True, exist_ok=True)
    return str(own)


def workdir() -> str:
    """Where claude runs. An empty dir by default, so no project settings or files leak in."""
    configured = os.getenv("TIAMAT_REVIEW_CWD")
    if configured and Path(configured).is_dir():
        return configured
    path = DATA_DIR / "review-workdir"
    path.mkdir(parents=True, exist_ok=True)
    return str(path)


async def _run_turn(chat: Chat, prompt: str) -> None:
    got_result = False
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *_command(chat, prompt),
            cwd=chat_dir(chat),
            env=_env(),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,  # its own process group, so Stop reaches its children
            limit=16 * 1024 * 1024,  # one stream-json line can carry a whole diff
        )
        chat._proc = proc
        if chat._stop_reason:
            await _kill(proc, grace=0)
        assert proc.stdout and proc.stderr
        # Drained alongside stdout: a full stderr pipe would block claude mid-turn.
        stderr_task = asyncio.create_task(proc.stderr.read())
        while True:
            try:
                raw = await proc.stdout.readline()
            except ValueError:  # a line over `limit`; skip what is buffered and go on
                continue
            if not raw:
                break
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            if isinstance(event, dict):
                got_result = apply_event(chat, event) or got_result
        stderr = (await stderr_task).decode(errors="replace").strip()
        code = await proc.wait()
        if chat._stop_reason:
            chat.items.append(Item("error", chat._stop_reason))
        elif not got_result:
            reason = stderr.splitlines()[-1] if stderr else f"exit code {code}"
            chat.items.append(Item("error", f"Claude stopped without finishing: {reason}"))
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.exception("Review chat turn failed")
        chat.items.append(Item("error", f"Could not run Claude: {exc}"))
    finally:
        await _kill(proc, grace=0)
        chat._proc = None
        chat._open_text = False
        chat.busy = False
        if chat.id in _chats:  # not deleted mid-turn
            _save(chat)


def apply_event(chat: Chat, event: dict) -> bool:
    """Fold one stream-json event into the chat. Returns True on the turn's final result."""
    # Subagent traffic carries a parent tool id; only the main conversation is shown.
    if event.get("parent_tool_use_id"):
        return False
    kind = event.get("type")
    if kind == "system" and event.get("subtype") == "init":
        chat.session_id = event.get("session_id") or chat.session_id
    elif kind == "stream_event":
        inner = event.get("event") or {}
        delta = inner.get("delta") or {}
        if inner.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
            _append_text(chat, delta.get("text", ""))
        elif inner.get("type") == "content_block_start":
            chat._open_text = False
    elif kind == "assistant":
        for block in (event.get("message") or {}).get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                chat.items.append(Item("tool", describe_tool(block)))
                chat._open_text = False
    elif kind == "result":
        chat.session_id = event.get("session_id") or chat.session_id
        if event.get("is_error"):
            chat.items.append(Item("error", str(event.get("result") or event.get("subtype"))))
        return True
    return False


def _append_text(chat: Chat, text: str) -> None:
    if chat._open_text and chat.items and chat.items[-1].kind == "assistant":
        chat.items[-1].text += text
    else:
        chat.items.append(Item("assistant", text))
        chat._open_text = True


def describe_tool(block: dict) -> str:
    name = block.get("name", "tool")
    args = block.get("input") or {}
    detail = (
        args.get("command")
        or args.get("file_path")
        or args.get("pattern")
        or args.get("skill")
        or args.get("description")
        or args.get("url")
        or ""
    )
    detail = " ".join(str(detail).split())
    if len(detail) > 160:
        detail = detail[:157] + "..."
    return f"{name} {detail}".strip()
