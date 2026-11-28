"""Which teams a release counts for.

A project with one team (or none) gives all its releases to it. A project shared by
several teams splits them by the Jira keys the release carries (commit messages since
the previous release, plus the release notes): a release counts for every team whose
`Team.jira_projects` include one of those keys' projects. So a release with S3-12 and
ML-4 commits counts for both the S3 and the ML team.

A shared-project release with no matching key (only chores, or tickets of another
team) counts for all of the project's teams, as if the project were not split.
"""

import re

from api.models import Release, Team

# Jira issue keys: an uppercase project key, a dash and a number (S3-123, ML-7).
_JIRA_KEY = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Z0-9_]+)-(\d+)(?![A-Za-z0-9])")


def jira_keys(texts: list[str] | str) -> list[str]:
    """Unique Jira keys in `texts`, in order of appearance."""
    if isinstance(texts, str):
        texts = [texts]
    keys = (f"{m[1]}-{m[2]}" for text in texts for m in _JIRA_KEY.finditer(text or ""))
    return list(dict.fromkeys(keys))


def _project(key: str) -> str | None:
    head, sep, _ = key.rpartition("-")
    return head.upper() if sep and head else None


def release_projects(release: Release) -> set[str]:
    """Jira project keys a release touches (commit messages and release notes)."""
    keys = [*(release.commit_tickets or []), *(release.tickets or [])]
    return {p for p in map(_project, keys) if p}


def release_teams(release: Release, teams: list[Team]) -> list[Team]:
    """The teams of the release's project that the release counts for."""
    if len(teams) <= 1:
        return list(teams)
    touched = release_projects(release)
    matched = [t for t in teams if touched & {k.upper() for k in t.jira_projects}]
    return matched or list(teams)


def team_tickets(release: Release, team: Team, teams: list[Team]) -> int:
    """Release-note tickets that count for `team`: in a shared project, only the team's
    own (unless the release fell back to every team)."""
    if len(teams) <= 1 or not any(
        release_projects(release) & {k.upper() for k in t.jira_projects} for t in teams
    ):
        return len(release.tickets)
    mine = {k.upper() for k in team.jira_projects}
    return sum(1 for k in release.tickets if _project(k) in mine)
