"""Which projects each dashboard surface lists.

Every listing of projects for a surface goes through here so none forgets a flag:
"queue" (PR Queue), "deploys" (Deploys, pending changes, PR creation, new releases)
and "metrics" (Metrics). Archived projects are on no surface.
"""

from typing import Literal

from sqlalchemy import ColumnElement, and_, or_
from sqlmodel import Session, col, select

from api.models import Project

Surface = Literal["queue", "deploys", "metrics"]

FLAGS: dict[str, ColumnElement[bool]] = {
    "queue": col(Project.show_in_queue),
    "deploys": col(Project.show_in_deploys),
    "metrics": col(Project.show_in_metrics),
}


def shown_on(*surfaces: Surface) -> ColumnElement[bool]:
    """Where clause: not archived and shown on any of `surfaces`."""
    return and_(col(Project.archived).is_(False), or_(*(FLAGS[s].is_(True) for s in surfaces)))


def is_shown(project: Project, surface: Surface) -> bool:
    return not project.archived and getattr(project, f"show_in_{surface}")


def active_projects(
    session: Session, *surfaces: Surface, ids: list[int] | None = None
) -> list[Project]:
    """Projects shown on any of `surfaces`, starred first, optionally only `ids`."""
    query = (
        select(Project)
        .where(shown_on(*surfaces))
        .order_by(col(Project.starred).desc(), Project.name)
    )
    if ids is not None:
        query = query.where(col(Project.id).in_(ids))
    return list(session.exec(query))
