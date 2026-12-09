"""Command-line entry point: `python -m docbot`."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timezone

from .config import Config, ConfigError
from .confluence import ConfluenceError
from .evaluate import (
    EvaluationError,
    compare,
    evaluate_dir,
    evaluate_sample,
    format_compare,
    format_table,
    load_scores,
    to_json,
)
from .pipeline import Result, build_graph, plan, run
from .preview import format_preview, preview, write_preview
from .report import build_report, write_report
from .writer import WriterError


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="docbot",
        description="Write documentation for a repo with Claude and publish it to Confluence.",
    )
    p.add_argument("--repo-root", help="Path to the repository to document (default: .)")
    p.add_argument("--repo-name", help="Name used for page titles (default: GitHub repo name)")
    p.add_argument("--model", help="Claude model ID")
    p.add_argument("--effort", help="low, medium, high, xhigh or max")
    p.add_argument("--module-depth", type=int, help="Directory depth that defines a module")
    p.add_argument("--concurrency", type=int, help="Modules to document at once (default: 1)")
    p.add_argument("--dry-run", action="store_true", help="Write pages to ./docbot-out only")
    p.add_argument(
        "--plan",
        action="store_true",
        help="List modules and estimated Claude requests, without calling Claude or Confluence",
    )
    p.add_argument(
        "--preview",
        action="store_true",
        help="Show which pages a run would create or update and why, without calling Claude "
        "or publishing",
    )
    p.add_argument("--preview-path", help="With --preview: also write the Markdown here")
    p.add_argument(
        "--graph",
        action="store_true",
        help="Print the code graph (symbols, imports, calls) as JSON, without credentials",
    )
    p.add_argument(
        "--no-fact-check", action="store_true", help="Skip checking pages against the code"
    )
    p.add_argument(
        "--evaluate",
        nargs="?",
        const="",
        metavar="PAGES_DIR",
        help="Score Markdown pages in PAGES_DIR against --repo-root; with no folder, document "
        "the bundled sample repository (real Claude requests) and score that",
    )
    p.add_argument("--eval-json", help="With --evaluate: also write the scores to this file")
    p.add_argument(
        "--compare", nargs=2, metavar=("OLD", "NEW"), help="Print score changes between two "
        "--eval-json files"
    )
    p.add_argument("--force", action="store_true", help="Regenerate every page")
    p.add_argument("--out-dir", help="Folder for --dry-run output")
    p.add_argument("--output", help="confluence (default) or markdown")
    p.add_argument("--markdown-dir", help="Folder for --output markdown (default: docs)")
    p.add_argument("--report", help="Where to write the JSON run report (empty to skip)")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def build_config(args: argparse.Namespace) -> Config:
    cfg = Config.from_env()
    names = (
        "repo_root", "repo_name", "model", "effort", "module_depth", "concurrency",
        "out_dir", "output", "markdown_dir", "preview_path",
    )
    for name in names:
        value = getattr(args, name)
        if value is not None:
            setattr(cfg, name, value)
    cfg.dry_run = cfg.dry_run or args.dry_run
    cfg.force = cfg.force or args.force
    cfg.fact_check = cfg.fact_check and not args.no_fact_check
    cfg.plan = args.plan
    cfg.preview = cfg.preview or args.preview
    if args.report is not None:
        cfg.report_path = args.report
    if not cfg.repo_name:
        cfg.repo_name = os.path.basename(os.path.abspath(cfg.repo_root))
    return cfg


def usage_lines(usage) -> list[str]:
    """Markdown for the token table in the run summary."""
    lines = [
        f"Claude requests: {usage.requests}. Tokens used: {usage.total:,}.",
        "",
        "| Input | Output | Cache read | Cache write |",
        "| ---: | ---: | ---: | ---: |",
        f"| {usage.input_tokens:,} | {usage.output_tokens:,} "
        f"| {usage.cache_read_tokens:,} | {usage.cache_write_tokens:,} |",
        "",
    ]
    return lines


def write_step_summary(result) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    lines = ["## Doc-Bot", ""]
    lines.append(f"Updated {len(result.written)} module page(s), skipped {len(result.skipped)}.")
    lines.append("")
    if result.usage.requests:
        lines.extend(usage_lines(result.usage))
    if result.failed:
        lines.append(f"Could not document {len(result.failed)} module(s):")
        lines.extend(f"- `{name}`: {reason}" for name, reason in result.failed.items())
        lines.append("")
    if result.impacted:
        lines.append(
            f"Regenerated {len(result.impacted)} module(s) only because a dependency changed "
            "its public interface:"
        )
        for name, changed in result.impacted.items():
            lines.append(f"- `{name}`: " + ", ".join(f"`{d}`" for d in changed))
        lines.append("")
    if result.stale:
        lines.append(f"Labelled {len(result.stale)} page(s) outdated (their code is gone):")
        lines.extend(f"- {title}" for title in result.stale)
        lines.append("")
    for title, url in result.urls.items():
        lines.append(f"- [{title}]({url})" if url.startswith("http") else f"- {title}: `{url}`")
    with open(path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def print_plan(rows) -> None:
    if not rows:
        print("No source files matched. Check the include and exclude patterns.")
        return
    width = max(len(r.module) for r in rows)
    print(f"{'Module'.ljust(width)}  Files  Requests")
    for r in rows:
        files = str(r.files) if r.files else "-"
        print(f"{r.module.ljust(width)}  {files:>5}  {r.requests:>8}")
    total_files = sum(r.files for r in rows)
    total_requests = sum(r.requests for r in rows)
    print(f"{'Total'.ljust(width)}  {total_files:>5}  {total_requests:>8}")
    print("Worst case: unchanged modules are skipped on real runs.")


def save_report(cfg, result, started, error: str = "") -> None:
    """Write the JSON report. A report that cannot be written never fails the run."""
    if not cfg.report_path:
        return
    try:
        report = build_report(cfg, result, started, datetime.now(timezone.utc), error)
        write_report(cfg.report_path, report)
    except OSError as e:
        print(f"::warning::Could not write the report to {cfg.report_path}: {e}", file=sys.stderr)


def run_preview(cfg: Config) -> int:
    text = format_preview(preview(cfg), cfg)
    print(text, end="")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text)
    if cfg.preview_path:
        try:
            write_preview(cfg.preview_path, text)
        except OSError as e:
            print(f"::warning::Could not write {cfg.preview_path}: {e}", file=sys.stderr)
    return 0


def run_evaluate(args: argparse.Namespace) -> int:
    cfg = build_config(args)
    cfg.report_path = ""
    if args.evaluate:
        scores = evaluate_dir(cfg, args.evaluate)
    else:
        scores = evaluate_sample(cfg, args.markdown_dir or "docbot-eval-pages")
    print(format_table(scores))
    if args.eval_json:
        with open(args.eval_json, "w", encoding="utf-8") as f:
            f.write(to_json(scores))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )
    try:
        if args.compare:
            old, new = (load_scores(p) for p in args.compare)
            print(format_compare(compare(old, new)))
            return 0
        if args.evaluate is not None:
            return run_evaluate(args)
        if args.graph:
            print(json.dumps(build_graph(build_config(args)).to_dict(), indent=2))
            return 0
        if (cfg := build_config(args)).preview:
            return run_preview(cfg)
        if cfg.plan:
            print_plan(plan(cfg))
            return 0
        started = datetime.now(timezone.utc)
        try:
            result = run(cfg)
        except (ConfluenceError, WriterError) as e:
            save_report(cfg, Result(), started, str(e))
            raise
    except (ConfigError, ConfluenceError, WriterError, EvaluationError) as e:
        print(f"::error::{e}", file=sys.stderr)
        return 1
    save_report(cfg, result, started)
    write_step_summary(result)
    print(f"Done. Updated: {len(result.written)}, unchanged: {len(result.skipped)}")
    if result.usage.requests:
        print(f"Claude: {result.usage.requests} request(s), {result.usage.total:,} tokens")
    for title, url in result.urls.items():
        print(f"  {title}: {url}")
    for name, reason in result.failed.items():
        print(f"::error::Could not document {name}: {reason}", file=sys.stderr)
    return 1 if result.failed else 0


if __name__ == "__main__":
    sys.exit(main())
