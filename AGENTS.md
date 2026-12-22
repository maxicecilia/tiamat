<!-- Generated: 2026-06-16 | Updated: 2026-06-16 -->

# tiamat

## Purpose
A Python CLI tool for managing GitHub repositories across an organization. Tiamat wraps the GitHub and Slack APIs to automate common release-engineering tasks: comparing branches, creating PRs, bumping semantic versions, triggering GitHub Actions workflows, and sending Slack notifications. It runs as both a one-shot CLI and an interactive REPL shell.

## Key Files

| File | Description |
|------|-------------|
| `main.py` | Entry point; defines `cli` Click group, `TiamatContext`, `check`, `createpr`, `list`, `settings` commands, and wires all sub-command registrations |
| `pyproject.toml` | Project metadata and dependencies (click, rich, requests, dotenv, fastapi, sqlmodel, alembic; ipython is dev-only) |
| `README.md` | User-facing setup and usage documentation |
| `.env` | Local environment variables (never committed); see README for required keys |
| `.python-version` | Pins the Python interpreter version for `uv` |
| `uv.lock` | Reproducible dependency lockfile managed by `uv` |

## Subdirectories

| Directory | Purpose |
|-----------|---------|
| `commands/` | Click command registrations, one module per feature area (see `commands/AGENTS.md`) |
| `services/` | API client abstractions for GitHub and Slack (see `services/AGENTS.md`) |
| `helpers/` | Shared utilities (currently empty placeholder, see `helpers/AGENTS.md`) |
| `assets/` | Static assets such as the project logo (see `assets/AGENTS.md`) |
| `api/` | FastAPI dashboard backend: SQLModel models, env seeding, routers under `/api`; serves `frontend/dist` |
| `migrations/` | Alembic migrations for the dashboard SQLite DB (applied on API startup) |
| `frontend/` | React + Vite + Tailwind + shadcn/ui dashboard; TanStack Query against `/api` |
| `tests/` | pytest suite for the API (isolated temp SQLite DB, fixed env repos) |

## For AI Agents

### Working In This Directory
- `main.py` is the sole entry point; run it with `uv run python main.py`.
- Environment is loaded via `python-dotenv` at the top of `main.py` before any service imports — keep this order.
- `TiamatContext` is the Click context object that carries `base_branch` and `head_branch` across commands. Pass it with `@pass_tiamat_context`.
- `resolve_repo()` in `main.py` converts short repo names (e.g. `my-service`) to full `org/repo` form using the `REPOSITORIES` env var. Commands in `commands/` replicate this locally — consider consolidating if adding more commands.
- Default branches are `main` (base) and `release` (head), configurable via `--base`/`--head` flags.

### Dashboard
- API: `uv run uvicorn api.main:app --reload`; UI: `cd frontend && npm run dev`; both: `docker compose up --build`.
- Change models in `api/models.py`, then `uv run alembic revision --autogenerate -m "..."`. Never edit the DB by hand.
- `api/seed.py` runs once per DB (a `SyncRun(kind="seed")` marker). After that the DB, not `.env`, is the source of truth.
- Add shadcn components with `npx shadcn@latest add <name>` from `frontend/`.
- Jira bug metrics: `api/bugs.py` (sync + created/resolved per day) via `services/jira_api.py` (JIRA_URL/JIRA_USER/JIRA_TOKEN, classic API token; JIRA_BUG_TYPES, default `Bug`). Each `Team.jira_projects` lists the Jira project keys counted for it.
- Show in (per project): `Project.show_in_queue` / `show_in_deploys` / `show_in_metrics` (default on). List projects for a surface only through `api/projects_scope.py` (`active_projects(session, surface)` or the `shown_on(surface)` where clause; both drop archived projects): queue = `/pr-queue`; deploys = `/deploys/overview`, `/pending`, `/pull-requests`; metrics = `metrics.compute`/`release_rows`. Release sync covers metrics OR deploys projects (Deploys shows the latest release). `POST /deployments` and the bump endpoints refuse (422) a project off Deploys. `GET /api/projects?surface=` feeds the frontend pickers; without it Settings sees every project. `METRICS_ONLY_REPOSITORIES` seeds metrics-only projects, once per repo (`seed-metrics-only` SyncRun).
- Release metrics (`api/releases.py`, `api/metrics.py`): a release is timed by `published_at` (`release_time`); GitHub's `created_at` is the tagged commit's date and only detects re-created tags. `Release.prerelease` rows are stored and listed but skipped by every metric and by lead-time pairing (a release's compare range starts at the previous non-prerelease). A new, re-created or prerelease-flipped release resets the release after it (old and new position). `gh.release_range` pages the compare (`MAX_COMPARE_PAGES`); a 404 is retried on later syncs and stored empty after `MAX_ENRICH_ATTEMPTS`.
- Sync freshness: release syncs record `project_id` (null = all projects) in `SyncRun.details`; `GET /api/releases/sync/last-full` is the newest finished full sync, which the "Data updated" label and the synced-range warning use. A failed latest run (releases or Jira) shows as a note on the Metrics page.
- Jira sync reconciliation: every open bug in scope is in each search, so stored open bugs it leaves out are refetched by id (`jira_api.get_issue`) and updated, or deleted on 404. A sync asking for more `days` than `history_days` covered refetches the whole window.
- Cross-site writes: `SameOriginWrites` in `api/main.py` refuses non-GET/HEAD/OPTIONS requests whose `Origin` is neither the API's own nor in `TIAMAT_CORS_ORIGINS` (or with no Origin and `Sec-Fetch-Site: cross-site`). Requests without either header (tests, curl) pass.
- Shared projects (several teams): `api/attribution.py` splits releases by the Jira keys in their commit messages (`Release.commit_tickets`, from the same compare call as lead time) plus release-note tickets, matched against `Team.jira_projects`. No match → counts for every team of the project.
- PR Queue (green head, `/prs`): `GET /api/pr-queue` built by `api/queue.py` (`cached_queue`: kept `CACHE_TTL` = 90 s per project set and token, one build shared by concurrent requests, `?refresh=1` rebuilds, project create/update/delete clears it, a merge through `/projects/{id}/pulls/{n}/merge` drops that PR from it; tests clear it in `conftest.py`) from two GraphQL passes in `services/github_api.py` (`list_open_pulls`, then `pull_details` for your PRs and others' PRs you commented on); no DB. Pass 1 pages through every open PR (up to `MAX_PAGES`), splits a chunk in half when GitHub times out on it, and reports partly readable repos in `errors` instead of dropping PRs; `graphql` retries rate limits when GitHub asks for a wait of at most `RATE_LIMIT_MAX_WAIT`. Several projects can track one repo: each PR row lists all of them (`project_names`) and merges through the one whose release flow it is. Pass 1 also reads review requests (user logins in `requested_reviewers`, team slugs in `requested_teams`), the head commit's `statusCheckRollup` (`ci_state`), size and labels, so `CHUNK` is kept at 10 repos. Sections (`queue.SECTIONS`): `mine_ready` (GitHub's `reviewDecision` is APPROVED; with no decision, because the repo doesn't require reviews, one approval and nobody requesting changes; never a draft), `mine_action` (changes requested, unresolved threads or comments from others), `mine_waiting`, `needs_review` (others' PRs with a review requested from you, or with commits newer than your last comment or review on an unapproved PR), `reviewed` (others' PRs you took part in, nothing new) and `others`. Team requests don't count as yours (team membership isn't fetched). Drafts and bot PRs are classified like any other, flagged `draft`/`is_bot`, and hidden by default in the UI. All filters and the sort live in the URL (`useSearchParams`) and apply to every section; only collapsed sections are kept in localStorage. "Me" is the `GITHUB_TOKEN` user (`token_login(None)`), never an org token's login. Release-flow PRs (`api/pulls.py` `is_release_flow`) merge with a merge commit only; `pulls.merge` enforces it (422).


### Testing Requirements
- Run tests: `uv run pytest`
- Lint: `uv run ruff check api tests migrations`
- Frontend: `cd frontend && npm run build`

### Common Patterns
- All commands check `GITHUB_TOKEN` at call time and print a rich error if missing.
- Rich (`rprint`, `Console`, `Table`) is used for all terminal output — keep this consistent.
- Command registration follows the pattern: `register_<feature>_commands(cli, ...)` returns the command handle(s) for reference.

## Dependencies

### Internal
- `services/github.py` — used by `main.py` and all commands that touch GitHub
- `services/slack.py` — used by `main.py` (`createpr`) and `commands/slack.py`

### External
- `click` — CLI framework
- `rich` — terminal formatting
- `requests` — HTTP client for GitHub and Slack APIs
- `python-dotenv` — `.env` file loading

<!-- MANUAL: Any manually added notes below this line are preserved on regeneration -->
