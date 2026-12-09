"""A JSON report of one run, read by the dashboard in `frontend/`."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .config import Config

REPORT_VERSION = 1


@dataclass
class PageRecord:
    module: str
    title: str
    status: str  # written, unchanged or failed
    files: int
    url: str = ""
    summary: str = ""
    unverified: list[str] = field(default_factory=list)  # mistakes the fact check left on the page


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_report(
    cfg: Config,
    result,
    started: datetime,
    finished: datetime,
    error: str = "",
) -> dict:
    """Plain data for one run. Contains no secrets: only names, counts and URLs."""
    u = result.usage
    failed_pages = bool(result.failed)
    status = "failed" if error or failed_pages else "success"
    report = {
        "version": REPORT_VERSION,
        "repo": cfg.repo_name,
        "commit": cfg.commit_sha[:7],
        "started": _iso(started),
        "duration_sec": max(0, round((finished - started).total_seconds())),
        "status": status,
        "dry_run": cfg.dry_run,
        "model": cfg.model,
        "effort": cfg.effort,
        "module_depth": cfg.module_depth,
        "include": list(cfg.include),
        "exclude": list(cfg.exclude),
        "space": cfg.confluence_space_key,
        "written": len(result.written),
        "skipped": len(result.skipped),
        "failed": dict(result.failed),
        "stale": list(result.stale),
        "impacted": {k: list(v) for k, v in result.impacted.items()},
        "usage": {
            "requests": u.requests,
            "input_tokens": u.input_tokens,
            "output_tokens": u.output_tokens,
            "cache_read_tokens": u.cache_read_tokens,
            "cache_write_tokens": u.cache_write_tokens,
        },
        "pages": [vars(p) for p in result.pages],
    }
    if error:
        report["error"] = error[:500]
    return report


def write_report(path: str, report: dict) -> None:
    """Write the report, creating folders. A failure is logged by the caller, not fatal."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
