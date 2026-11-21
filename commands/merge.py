import click
from rich import print as rprint

from services import github_api as gh
from services.github import GITHUB_TOKEN


def register_merge_commands(cli, REPOSITORIES):
    """Register merge-related commands with the CLI"""

    def resolve_repo(repo_input):
        """Convert short repo name to full name if needed"""
        if not repo_input:
            return None

        if "/" not in repo_input:
            matching_repos = [r for r in REPOSITORIES if r.split("/")[1] == repo_input]
            if matching_repos:
                return matching_repos[0]
        return repo_input

    def find_status(obj, repo, pr_number):
        """Status of PR_NUMBER, or of the open PR between the current base/head branches."""
        if not GITHUB_TOKEN:
            rprint(
                "[bold red]❌ GITHUB_TOKEN is not set. Please set it in your environment.[/bold red]"
            )
            return None, None

        repo_full = resolve_repo(repo)
        try:
            if pr_number is None:
                base = getattr(obj, "base_branch", "main")
                head = getattr(obj, "head_branch", "release")
                pr = gh.open_pull_request(repo_full, base, head)
                if not pr:
                    rprint(f"[yellow]No open PR from {head} into {base} in {repo_full}.[/yellow]")
                    return repo_full, None
                pr_number = pr["number"]
            return repo_full, gh.pull_request_status(repo_full, pr_number)
        except gh.GitHubError as exc:
            rprint(f"[bold red]❌ Could not read PR in {repo_full}: {exc}[/bold red]")
            return repo_full, None

    def print_status(repo_full, status):
        rprint(f"[bold blue]🔎 PR #{status['number']} in {repo_full}[/bold blue]")
        rprint(f"  • [green]Title:[/green] {status['title']}")
        rprint(f"  • [green]Branches:[/green] {status['base']} ← {status['head']}")
        rprint(
            f"  • [green]State:[/green] {status['state']}{' (draft)' if status['draft'] else ''}"
        )
        if status["approved"]:
            rprint(f"  • [green]Review:[/green] ✅ approved by {', '.join(status['approved_by'])}")
        elif status["changes_requested_by"]:
            who = ", ".join(status["changes_requested_by"])
            rprint(f"  • [green]Review:[/green] [red]❌ changes requested by {who}[/red]")
        else:
            rprint("  • [green]Review:[/green] [yellow]⏳ not approved yet[/yellow]")
        rprint(f"  • [green]URL:[/green] {status['url']}")

    def blocker(status):
        """Why the PR can't be merged, or None."""
        if status["state"] != "open":
            return f"it is {status['state']}"
        if status["draft"]:
            return "it is a draft"
        if not status["approved"]:
            return "it is not approved"
        return None

    @cli.command()
    @click.argument("repo", required=True)
    @click.argument("pr_number", required=False, type=int)
    @click.pass_obj
    def prstatus(obj, repo, pr_number):
        """Show whether a pull request is approved and ready to merge.

        Without PR_NUMBER, uses the open PR between the current base and head
        branches (the one `createpr` opens).

        Examples:
          - prstatus my-service
          - prstatus my-service 123
        """
        repo_full, status = find_status(obj, repo, pr_number)
        if not status:
            return
        print_status(repo_full, status)
        reason = blocker(status)
        if reason:
            rprint(f"[yellow]Not ready to merge: {reason}.[/yellow]")
        else:
            rprint("[bold green]✅ Ready to merge (run `merge` to merge it).[/bold green]")

    @cli.command()
    @click.argument("repo", required=True)
    @click.argument("pr_number", required=False, type=int)
    @click.pass_obj
    def merge(obj, repo, pr_number):
        """Merge an approved pull request with a merge commit.

        Refuses PRs that are not approved (or have changes requested). Without
        PR_NUMBER, uses the open PR between the current base and head branches.

        Args:
            repo: Repository name (can be short name like 'my-service' or full name like 'owner/my-service')
            pr_number: The number of the pull request to merge (optional)

        Examples:
          - merge my-service
          - merge owner/my-service 456
        """
        repo_full, status = find_status(obj, repo, pr_number)
        if not status:
            return
        print_status(repo_full, status)
        reason = blocker(status)
        if reason:
            rprint(f"[bold red]❌ Not merging PR #{status['number']}: {reason}.[/bold red]")
            return

        if not click.confirm("Merge this pull request (merge commit)?", default=True):
            rprint("[yellow]Merge cancelled.[/yellow]")
            return

        try:
            # Pin the head we just checked so commits pushed since aren't merged unreviewed.
            gh.merge_pull_request(repo_full, status["number"], status["head_sha"])
        except gh.GitHubUncertain as exc:
            rprint(
                f"[bold red]❌ {exc}. It may have merged; run `prstatus` before retrying.[/bold red]"
            )
            return
        except gh.GitHubError as exc:
            rprint(f"[bold red]❌ Failed to merge PR #{status['number']}: {exc}[/bold red]")
            return
        rprint(
            f"[bold green]✅ Successfully merged PR #{status['number']} in {repo_full}[/bold green]"
        )

    # Return the command functions for reference
    return merge, prstatus
