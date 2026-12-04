<!-- Generated: 2026-06-16 | Updated: 2026-06-16 -->

# tiamat

## Purpose
A Python CLI tool for managing GitHub repositories across an organization. Tiamat wraps the GitHub and Slack APIs to automate common release-engineering tasks: comparing branches, creating PRs, bumping semantic versions, triggering GitHub Actions workflows, and sending Slack notifications. It runs as both a one-shot CLI and an interactive REPL shell.

## Key Files

| File | Description |
|------|-------------|
| `main.py` | Entry point; defines `cli` Click group, `TiamatContext`, `check`, `createpr`, `list`, `settings` commands, and wires all sub-command registrations |
| `pyproject.toml` | Project metadata and dependencies (click, rich, requests, dotenv, ipython) |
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
- Shared projects (several teams): `api/attribution.py` splits releases by the Jira keys in their commit messages (`Release.commit_tickets`, from the same compare call as lead time) plus release-note tickets, matched against `Team.jira_projects`. No match → counts for every team of the project.
- PR Queue (green head, `/prs`): `GET /api/pr-queue` built live by `api/queue.py` from two GraphQL passes in `services/github_api.py` (`list_open_pulls`, then `pull_details` for your PRs and others' PRs you commented on); no DB. Pass 1 pages through every open PR (up to `MAX_PAGES`), splits a chunk in half when GitHub times out on it, and reports partly readable repos in `errors` instead of dropping PRs; `graphql` retries rate limits when GitHub asks for a wait of at most `RATE_LIMIT_MAX_WAIT`. Several projects can track one repo: each PR row lists all of them (`project_names`) and merges through the one whose release flow it is. Mine pending also lists others' unapproved PRs with commits newer than your last comment or review; Mine waiting is your PRs nobody has reviewed or commented on yet. "Me" is the `GITHUB_TOKEN` user (`token_login(None)`), never an org token's login. Release-flow PRs (`api/pulls.py` `is_release_flow`) merge with a merge commit only; `pulls.merge` enforces it (422).

- Reviews (blue head, `/reviews`, chats at `/reviews/:id`): "Review with Claude" on a PR card, or a PR URL pasted on `/reviews`, runs `/pr-review <url>` in a headless `claude -p` session (`api/review_chat.py`), resumed per turn with `--resume`. It uses the local Claude Code login (API keys are stripped from its env), so it only works with the API run on the host, not in Docker. Chats are saved in the `reviewchat` table when a turn starts and ends (a turn cut off by a restart is marked interrupted on load); Bash runs in Claude Code's sandbox (writes only in the review's own folder under `data/review-workdir`, network only to GitHub; `security_opt: seccomp=unconfined` in compose lets bubblewrap run in Docker), `DISALLOWED_TOOLS` blocks GitHub writes through gh, and `_env` passes only what claude and gh need. `TIAMAT_CLAUDE_BIN` and `TIAMAT_REVIEW_CWD` override the binary and working directory. Scheduled re-reviews (`set_schedule`/`run_due_rereviews`, a 60s loop in `api/main.py`, off with `TIAMAT_DISABLE_REREVIEWS=1`) re-run `/pr-review` in the same session every N hours, only when the PR head moved past `reviewed_sha`, and stop themselves once the PR is approved, merged or closed.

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
