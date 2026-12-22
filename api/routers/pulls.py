from typing import Literal

from fastapi import APIRouter, HTTPException
from sqlmodel import Field, SQLModel, col, select

from api import pulls, queue
from api.db import SessionDep
from api.models import Project
from services import github_api as gh

router = APIRouter(tags=["pull requests"])


class CheckRequest(SQLModel):
    project_ids: list[int] | None = None  # None = every active project
    base: str | None = None  # override each project's base branch
    head: str | None = None


class PullTarget(SQLModel):
    project_id: int
    # The branches the user confirmed; sent explicitly so a project edited after the
    # check can't open a PR for different branches than the dialog showed.
    base: str = Field(min_length=1)
    head: str = Field(min_length=1)


class MergeRequest(SQLModel):
    sha: str = Field(min_length=1)  # the PR head the user saw approved
    method: Literal["merge", "squash", "rebase"] = "merge"


class CreatePullsRequest(SQLModel):
    targets: list[PullTarget]
    notify_slack: bool = False  # pinging a developer group is opt-in


def _projects(session, ids: list[int] | None) -> list[Project]:
    query = (
        select(Project)
        .where(Project.archived.is_(False))
        .order_by(Project.starred.desc(), Project.name)
    )
    if ids is not None:
        query = query.where(col(Project.id).in_(ids))
    projects = list(session.exec(query))
    if ids is not None and len(projects) != len(set(ids)):
        raise HTTPException(404, "Some projects were not found or are archived")
    return projects


def _require_github():
    if not gh.is_configured():
        raise HTTPException(503, "GITHUB_TOKEN is not set")


@router.post("/pending")
def check_pending(data: CheckRequest, session: SessionDep):
    """Like `check`: commits waiting on each project's head branch to reach its base."""
    _require_github()
    base = (data.base or "").strip() or None
    head = (data.head or "").strip() or None
    return pulls.check(_projects(session, data.project_ids), base, head)


@router.post("/pull-requests")
def create_pull_requests(data: CreatePullsRequest, session: SessionDep):
    """Like `createpr`: open head->base PRs where there are pending commits, then
    (optionally) announce the new ones on Slack."""
    _require_github()
    if not data.targets:
        raise HTTPException(422, "Select at least one project")
    branches = {t.project_id: (t.base.strip(), t.head.strip()) for t in data.targets}
    return pulls.create_pull_requests(
        _projects(session, list(branches)), data.notify_slack, branches
    )


@router.get("/pr-queue")
def pr_queue(session: SessionDep, refresh: bool = False):
    """Open PRs across active projects: mine (ready, needing action, waiting), others' that
    need my review, ones I reviewed, and the rest. Cached for a short while; `refresh=1`
    rebuilds it from GitHub."""
    _require_github()
    try:
        return queue.cached_queue(_projects(session, None), refresh)
    except gh.GitHubUncertain as exc:
        raise HTTPException(504, f"GitHub: {exc}") from None
    except gh.GitHubError as exc:
        raise HTTPException(502, f"GitHub: {exc}") from None


def _project(session, project_id: int) -> Project:
    project = session.get(Project, project_id)
    if not project or project.archived:
        raise HTTPException(404, "Project not found")
    _require_github()
    return project


@router.get("/projects/{project_id}/pulls/{number}")
def pull_request_status(project_id: int, number: int, session: SessionDep):
    """A PR's review decision: whether it is approved and can be merged."""
    project = _project(session, project_id)
    try:
        return gh.pull_request_status(project.repo, number)
    except gh.GitHubError as exc:
        raise HTTPException(404 if exc.status == 404 else 502, f"GitHub: {exc}") from None


@router.post("/projects/{project_id}/pulls/{number}/merge")
def merge_pull_request(project_id: int, number: int, data: MergeRequest, session: SessionDep):
    """Merge an approved PR with the chosen method; release-flow PRs only take a merge commit."""
    project = _project(session, project_id)
    try:
        result = pulls.merge(
            project.repo,
            number,
            data.sha.strip(),
            data.method,
            (project.base_branch, project.head_branch),
        )
        queue.drop_pull(project.repo, number)
        return result
    except pulls.MergeError as exc:
        raise HTTPException(exc.status_code, str(exc)) from None
    except gh.GitHubUncertain as exc:
        raise HTTPException(
            504, f"{exc}. The PR may have been merged; check again before retrying."
        ) from None
    except gh.GitHubError as exc:
        raise HTTPException(404 if exc.status == 404 else 502, f"GitHub: {exc}") from None
