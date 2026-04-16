"""CLI entry point for grist-backup."""

import argparse
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path

from grist_backup import __version__
from grist_backup.api import DownloadError, download_document
from grist_backup.config import (
    AccountConfig,
    ConfigError,
    DocRef,
    find_config,
    get_account_config,
    get_backup_dir,
    list_account_names,
    load_config,
)

logger = logging.getLogger("grist_backup")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="grist-backup",
        description="Back up Grist documents as SQLite (.grist) files.",
    )
    parser.add_argument(
        "-V", "--version", action="version", version=f"%(prog)s {__version__}"
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "-a",
        "--account",
        help="Name of the account in config",
    )
    target.add_argument(
        "--all",
        action="store_true",
        dest="all_accounts",
        help="Back up all documents of all accounts in config",
    )
    parser.add_argument(
        "-d",
        "--doc",
        help="Single document ID to download (requires -a, overrides config docs list)",
    )
    parser.add_argument(
        "-o",
        "--output",
        help="Output file path or directory (overrides config backup_dir)",
    )
    parser.add_argument(
        "-c", "--config", help="Path to config file (overrides default search)"
    )
    parser.add_argument(
        "--no-history",
        action="store_true",
        help="Exclude document edit history from backup",
    )
    parser.add_argument(
        "--no-compress",
        action="store_true",
        help="Disable xz/lzma compression (default: compress)",
    )
    return parser


def _default_filename(doc: DocRef, *, compress: bool) -> str:
    now = datetime.now(UTC).strftime("%Y-%m-%d_%H%M%S")
    suffix = ".grist.xz" if compress else ".grist"
    return f"{doc.name}_{now}{suffix}"


def _resolve_output_path(
    doc: DocRef,
    output_arg: str | None,
    backup_dir: Path | None,
    *,
    compress: bool,
    account_subdir: str | None = None,
    force_directory: bool = False,
) -> Path:
    """Determine the output file path for a single document.

    `account_subdir` is appended to whichever base directory is chosen
    (used when iterating multiple accounts, to avoid filename collisions).
    `force_directory` treats `output_arg` as a directory even for single docs.
    """
    filename = _default_filename(doc, compress=compress)

    if output_arg is not None:
        out = Path(output_arg)
        if out.is_dir() or force_directory:
            base = out / account_subdir if account_subdir else out
            base.mkdir(parents=True, exist_ok=True)
            return base / filename
        return out

    if backup_dir is not None:
        base = backup_dir / account_subdir if account_subdir else backup_dir
        base.mkdir(parents=True, exist_ok=True)
        return base / filename

    base = Path.cwd() / account_subdir if account_subdir else Path.cwd()
    if account_subdir:
        base.mkdir(parents=True, exist_ok=True)
    return base / filename


def _backup_account(
    account_name: str,
    account: AccountConfig,
    docs: list[DocRef],
    *,
    output_arg: str | None,
    backup_dir: Path | None,
    compress: bool,
    no_history: bool,
    account_subdir: str | None,
    force_directory: bool,
) -> tuple[int, int]:
    """Download all given docs for one account. Returns (succeeded, failed)."""
    succeeded = 0
    failed = 0
    for doc in docs:
        output_path = _resolve_output_path(
            doc,
            output_arg,
            backup_dir,
            compress=compress,
            account_subdir=account_subdir,
            force_directory=force_directory,
        )
        logger.info("[%s] Downloading '%s' (id: %s)...", account_name, doc.name, doc.id)
        try:
            download_document(
                server=account.server,
                api_key=account.api_key,
                doc_id=doc.id,
                output_path=output_path,
                no_history=no_history,
                compress=compress,
            )
            succeeded += 1
        except DownloadError as exc:
            logger.error(
                "[%s] Failed to download '%s': %s", account_name, doc.name, exc
            )
            failed += 1
    return succeeded, failed


def main() -> int:
    """Main entry point. Returns exit code."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s: %(message)s",
        stream=sys.stderr,
    )

    parser = _build_parser()
    args = parser.parse_args()

    if args.all_accounts and args.doc:
        parser.error("--doc cannot be used with --all")

    compress = not args.no_compress

    # Load config
    try:
        config_path = find_config(args.config)
        logger.info("Using config: %s", config_path)
        config = load_config(config_path)
    except ConfigError as exc:
        logger.error("%s", exc)
        return 2

    backup_dir = get_backup_dir(config)

    # Determine which accounts and docs to process
    try:
        account_plan: list[tuple[str, AccountConfig, list[DocRef]]] = []
        if args.all_accounts:
            names = list_account_names(config)
            if not names:
                logger.error("No accounts defined in config")
                return 2
            for name in names:
                acc = get_account_config(config, name)
                if not acc.docs:
                    logger.warning("Account '%s' has no docs listed, skipping", name)
                    continue
                account_plan.append((name, acc, acc.docs))
        else:
            acc = get_account_config(config, args.account)
            if args.doc:
                docs = [DocRef(id=args.doc, name=args.doc)]
            elif acc.docs:
                docs = acc.docs
            else:
                logger.error(
                    "No documents to download. Use --doc or add docs to account '%s'.",
                    args.account,
                )
                return 2
            account_plan.append((args.account, acc, docs))
    except ConfigError as exc:
        logger.error("%s", exc)
        return 2

    if not account_plan:
        logger.error("Nothing to do (no accounts with docs)")
        return 2

    # When iterating multiple accounts, nest by account subdirectory
    use_subdirs = args.all_accounts and len(account_plan) > 1
    # When we have more than one doc total, force --output to be a directory
    total_docs = sum(len(docs) for _, _, docs in account_plan)
    force_directory = total_docs > 1

    total_succeeded = 0
    total_failed = 0

    for name, acc, docs in account_plan:
        s, f = _backup_account(
            account_name=name,
            account=acc,
            docs=docs,
            output_arg=args.output,
            backup_dir=backup_dir,
            compress=compress,
            no_history=args.no_history,
            account_subdir=name if use_subdirs else None,
            force_directory=force_directory,
        )
        total_succeeded += s
        total_failed += f

    if total_docs > 1:
        logger.info("Done: %d succeeded, %d failed", total_succeeded, total_failed)

    if total_failed == 0:
        return 0
    if total_succeeded > 0:
        return 1
    return 2
