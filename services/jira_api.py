"""Data-returning Jira Cloud helpers for the dashboard API.

Auth is a classic Atlassian API token (basic auth with JIRA_USER + JIRA_TOKEN) against
JIRA_URL, e.g. https://example.atlassian.net. Create one at
https://id.atlassian.com/manage-profile/security/api-tokens.
"""

import os
from collections.abc import Iterator

import requests

TIMEOUT = 30
PAGE_SIZE = 100
FIELDS = [
    "summary",
    "issuetype",
    "project",
    "status",
    "resolution",
    "resolutiondate",
    "statuscategorychangedate",
    "priority",
    "labels",
    "created",
    "updated",
]


class JiraError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def _config() -> tuple[str, str, str]:
    return (
        os.getenv("JIRA_URL", "").rstrip("/"),
        os.getenv("JIRA_USER", ""),
        os.getenv("JIRA_TOKEN", ""),
    )


def is_configured() -> bool:
    return all(_config())


def bug_types() -> list[str]:
    """Issue types that count as bugs (JIRA_BUG_TYPES, comma-separated; default "Bug")."""
    return [t.strip() for t in os.getenv("JIRA_BUG_TYPES", "Bug").split(",") if t.strip()]


def not_fixed_resolutions() -> set[str]:
    """Resolutions that close a bug without fixing it, lowercase (JIRA_NOT_FIXED_RESOLUTIONS,
    comma-separated; default "Won't Do,Duplicate,Cannot Reproduce")."""
    raw = os.getenv("JIRA_NOT_FIXED_RESOLUTIONS", "Won't Do,Duplicate,Cannot Reproduce")
    return {r.strip().lower() for r in raw.split(",") if r.strip()}


def base_url() -> str | None:
    """JIRA_URL without credentials, for links in the UI."""
    return _config()[0] or None


def browse_url(key: str) -> str:
    return f"{_config()[0]}/browse/{key}"


def _error_message(response: requests.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return response.text[:300]
    messages = list(data.get("errorMessages") or []) + list((data.get("errors") or {}).values())
    return "; ".join(str(m) for m in messages) or response.text[:300]


def _request(method: str, path: str, **kwargs) -> dict:
    url, user, token = _config()
    if not (url and user and token):
        raise JiraError("JIRA_URL, JIRA_USER and JIRA_TOKEN must be set")
    try:
        response = requests.request(
            method,
            f"{url}{path}",
            auth=(user, token),
            headers={"Accept": "application/json"},
            timeout=TIMEOUT,
            **kwargs,
        )
    except requests.RequestException as exc:
        raise JiraError(f"Could not reach Jira: {exc}") from exc
    if response.status_code == 401:
        raise JiraError("Jira rejected the credentials (check JIRA_USER / JIRA_TOKEN)", 401)
    if not response.ok:
        raise JiraError(
            f"Jira {response.status_code}: {_error_message(response)}", response.status_code
        )
    return response.json()


def _post(path: str, body: dict) -> dict:
    return _request("POST", path, json=body)


def get_issue(issue_id: int | str, fields: list[str] = FIELDS) -> dict | None:
    """One issue by id or key, or None if it was deleted or this user can't see it."""
    try:
        return _request(
            "GET", f"/rest/api/3/issue/{issue_id}", params={"fields": ",".join(fields)}
        )
    except JiraError as exc:
        if exc.status == 404:
            return None
        raise


def search(jql: str, fields: list[str] = FIELDS) -> Iterator[dict]:
    """Every issue matching `jql`, following the enhanced-search page tokens."""
    token = None
    while True:
        body = {"jql": jql, "fields": fields, "maxResults": PAGE_SIZE}
        if token:
            body["nextPageToken"] = token
        data = _post("/rest/api/3/search/jql", body)
        yield from data.get("issues") or []
        token = data.get("nextPageToken")
        if data.get("isLast", True) or not token:
            return


def quote(value: str) -> str:
    """A JQL string literal."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
