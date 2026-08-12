"""
CLI commands contributed by splent_feature_wordpress_import.

These commands are auto-discovered by the framework and exposed in the
SPLENT CLI under the ``feature:wordpress_import`` group.

Usage::

    splent feature:wordpress_import posts --base-url https://old.site
    splent feature:wordpress_import posts --file export/posts.json
    splent feature:wordpress_import posts --file export/posts.json --drafts-file export/drafts.json
"""

import click
from flask import current_app

from splent_io.splent_feature_wordpress_import.services import WordpressImportService


def _echo_stats(label, stats):
    click.echo(f"  {label}:")
    click.echo(f"    created         {stats['created']}")
    click.echo(f"    updated         {stats['updated']}")
    click.echo(f"    skipped         {stats['skipped']}")
    click.echo(f"    media imported  {stats['media_imported']}")
    click.echo(f"    failures        {len(stats['failures'])}")
    for failure in stats["failures"]:
        click.secho(f"      {failure['post']}: {failure['reason']}", fg="yellow")


@click.command("posts")
@click.option(
    "--base-url",
    default=None,
    help="WordPress site to import from. Defaults to WP_IMPORT_BASE_URL.",
)
@click.option(
    "--file",
    "file_path",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="Interchange JSON file to import instead of a live site.",
)
@click.option(
    "--drafts-file",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="Interchange JSON file imported with status forced to draft.",
)
@click.option(
    "--update",
    is_flag=True,
    help="Update posts whose slug already exists instead of skipping them.",
)
@click.option(
    "--no-rewrite-inline",
    is_flag=True,
    help="Leave inline images and internal links untouched.",
)
@click.option(
    "--limit",
    type=int,
    default=None,
    help="Import at most N posts (API mode only).",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Count what would happen without writing anything.",
)
def posts(base_url, file_path, drafts_file, update, no_rewrite_inline, limit, dry_run):
    """Import a WordPress site's posts into the post and media features."""
    if base_url and file_path:
        raise click.UsageError("--base-url and --file are mutually exclusive.")

    # The configured site fills in for a missing --base-url: as the API
    # source when nothing else was given, and as the source host for inline
    # rewriting of file imports whose posts carry no link.
    cfg_base = current_app.config.get("WP_IMPORT_BASE_URL", "")
    api_base = base_url or (None if (file_path or drafts_file) else cfg_base)
    if not file_path and not drafts_file and not api_base:
        raise click.UsageError(
            "Give --base-url (or set WP_IMPORT_BASE_URL) or --file."
        )

    service = WordpressImportService()
    rewrite = not no_rewrite_inline

    runs = []
    if file_path:
        runs.append(
            (
                "posts",
                service.import_from_file(
                    file_path,
                    base_url=base_url or cfg_base,
                    update=update,
                    rewrite_inline=rewrite,
                    dry_run=dry_run,
                ),
            )
        )
    elif api_base:
        runs.append(
            (
                "posts",
                service.import_from_api(
                    api_base,
                    update=update,
                    rewrite_inline=rewrite,
                    limit=limit,
                    dry_run=dry_run,
                ),
            )
        )
    if drafts_file:
        runs.append(
            (
                "drafts",
                service.import_from_file(
                    drafts_file,
                    base_url=base_url or cfg_base,
                    update=update,
                    rewrite_inline=rewrite,
                    dry_run=dry_run,
                    force_status="draft",
                ),
            )
        )

    if dry_run:
        click.secho("  Dry run, nothing was written.", fg="yellow")
    for label, stats in runs:
        _echo_stats(label, stats)

    if any(stats["failures"] for _, stats in runs):
        raise SystemExit(1)


cli_commands = [posts]
