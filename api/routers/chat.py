import asyncio
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlmodel import Field, SQLModel, select

from api import review_chat
from api.config import CORS_ORIGINS
from api.db import SessionDep
from api.models import Project
from services import github_api as gh


def _same_origin(request: Request) -> None:
    """These endpoints start an agent: refuse cross-site requests from pages you visit."""
    origin = request.headers.get("origin")
    if (
        request.method != "GET"
        and origin
        and origin not in CORS_ORIGINS
        and urlparse(origin).netloc != request.headers.get("host")
    ):
        raise HTTPException(403, "Cross-origin request refused")


router = APIRouter(tags=["review chat"], dependencies=[Depends(_same_origin)])

PR_URL = review_chat.PR_URL


class StartChat(SQLModel):
    pr_url: str
    title: str = Field(default="", max_length=300)


class Schedule(SQLModel):
    hours: int | None  # None turns the re-review schedule off


class Comment(SQLModel):
    body: str = Field(min_length=1, max_length=65_536)  # GitHub's comment limit


class Approval(SQLModel):
    sha: str = Field(min_length=7, max_length=64)  # the head you saw; a newer one is refused
    body: str = Field(default="", max_length=65_536)


class ChatMessage(SQLModel):
    text: str = Field(min_length=1, max_length=20_000)


async def _head_sha(pr_url: str) -> str | None:
    """What the first review covers, so scheduled re-reviews can tell new commits apart."""
    if not gh.is_configured():
        return None
    try:
        return (await asyncio.to_thread(review_chat.pr_status, pr_url))["head_sha"]
    except gh.GitHubError:
        return None


def _chat(chat_id: str) -> review_chat.Chat:
    chat = review_chat.get(chat_id)
    if not chat:
        raise HTTPException(404, "Review not found")
    return chat


@router.get("/review-chats")
async def list_chats():
    return [c.summary() for c in review_chat.all_chats()]


@router.post("/review-chats", status_code=201)
async def start_chat(data: StartChat, session: SessionDep):
    """Open a Claude Code session running /pr-review; reuses the PR's existing chat."""
    match = PR_URL.fullmatch(data.pr_url)
    if not match:
        raise HTTPException(422, "pr_url must be a GitHub pull request URL")
    # Only your projects' PRs: the agent runs with your credentials and reads PR text.
    repos = {r.lower() for r in session.exec(select(Project.repo))}
    if match.group(1).lower() not in repos:
        raise HTTPException(422, f"{match.group(1)} is not one of your projects")
    existing = review_chat.for_pr(data.pr_url)
    if existing:
        return existing.public()
    try:
        title = data.title or f"{match.group(1)} #{match.group(2)}"
        return review_chat.start(data.pr_url, title, await _head_sha(data.pr_url)).public()
    except review_chat.ClaudeUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get("/review-chats/{chat_id}")
async def get_chat(chat_id: str):
    return _chat(chat_id).public()


@router.post("/review-chats/{chat_id}/messages")
async def send_message(chat_id: str, data: ChatMessage):
    chat = _chat(chat_id)
    try:
        review_chat.send(chat, data.text)
    except review_chat.ChatBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    return chat.public()


@router.post("/review-chats/{chat_id}/stop")
async def stop_chat(chat_id: str):
    chat = _chat(chat_id)
    await review_chat.stop(chat)
    return chat.public()


@router.delete("/review-chats/{chat_id}", status_code=204)
async def delete_chat(chat_id: str):
    await review_chat.delete(_chat(chat_id))


@router.put("/review-chats/{chat_id}/schedule")
async def schedule_chat(chat_id: str, data: Schedule):
    chat = _chat(chat_id)
    if data.hours is not None and not gh.is_configured():
        raise HTTPException(503, "GITHUB_TOKEN is not set")
    try:
        await review_chat.set_schedule(chat, data.hours)
    except review_chat.ScheduleRefused as exc:
        raise HTTPException(409, str(exc)) from exc
    except gh.GitHubError as exc:
        raise HTTPException(502, f"Couldn't check the PR on GitHub: {exc}") from exc
    return chat.public()


@router.post("/review-chats/{chat_id}/comment")
async def post_comment(chat_id: str, data: Comment):
    """Post text you reviewed (usually a Claude reply you edited) as a PR comment."""
    chat = _chat(chat_id)
    if not gh.is_configured():
        raise HTTPException(503, "GITHUB_TOKEN is not set")
    try:
        await review_chat.post_comment(chat, data.body)
    except gh.GitHubError as exc:
        raise HTTPException(502, f"GitHub refused the comment: {exc}") from exc
    return chat.public()


@router.get("/review-chats/{chat_id}/pr")
async def chat_pr(chat_id: str):
    """The PR's live state, for the approve dialog."""
    chat = _chat(chat_id)
    if not gh.is_configured():
        raise HTTPException(503, "GITHUB_TOKEN is not set")
    try:
        status = await asyncio.to_thread(review_chat.pr_status, chat.pr_url)
    except gh.GitHubError as exc:
        raise HTTPException(502, f"Couldn't check the PR on GitHub: {exc}") from exc
    keys = ("state", "draft", "head_sha", "approved", "approved_by", "changes_requested_by")
    return {k: status.get(k) for k in keys}


@router.post("/review-chats/{chat_id}/approve")
async def approve_pr(chat_id: str, data: Approval):
    """Approve the PR at the commit you saw (you click this; Claude can't)."""
    chat = _chat(chat_id)
    if not gh.is_configured():
        raise HTTPException(503, "GITHUB_TOKEN is not set")
    try:
        await review_chat.approve(chat, data.sha, data.body.strip())
    except review_chat.ApproveRefused as exc:
        raise HTTPException(409, str(exc)) from exc
    except gh.GitHubError as exc:
        raise HTTPException(502, f"GitHub refused the approval: {exc}") from exc
    return chat.public()
