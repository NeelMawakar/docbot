"""Run configuration, read from GitHub Action inputs (env vars) or CLI flags."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

DEFAULT_EXCLUDE = [
    ".git/",
    ".github/",
    "node_modules/",
    "vendor/",
    "dist/",
    "build/",
    "__pycache__/",
    ".venv/",
    "venv/",
    "*.lock",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "*.min.js",
    "*.map",
    "*.svg",
    "*.png",
    "*.jpg",
    "*.jpeg",
    "*.gif",
    "*.ico",
    "*.pdf",
    "*.zip",
    ".env",
    ".env.*",
    # Private keys and credential files: never send these to Claude or publish them.
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "id_rsa",
    "id_rsa.*",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "id_ed25519.*",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "credentials.json",
    "*.tfstate",
    "*.tfstate.*",
]

# Higher values mostly trigger rate limits; the API client already retries those.
MAX_CONCURRENCY = 16
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
OUTPUTS = ("confluence", "markdown")


class ConfigError(ValueError):
    """Raised when required settings are missing or invalid."""


def _split_patterns(raw: str) -> list[str]:
    parts = raw.replace(",", "\n").splitlines()
    return [p.strip() for p in parts if p.strip()]


def _parse_int(name: str, raw: str, default: int) -> int:
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a whole number, got '{raw}'") from None


def _truthy(raw: str) -> bool:
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Config:
    repo_root: str = "."
    repo_name: str = ""
    commit_sha: str = ""

    anthropic_api_key: str = ""
    model: str = "claude-opus-5-5"
    effort: str = "medium"

    confluence_base_url: str = ""
    confluence_email: str = ""
    confluence_api_token: str = ""
    confluence_space_key: str = ""
    parent_page_id: str = ""

    include: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDE))
    module_depth: int = 1
    max_file_kb: int = 200
    concurrency: int = 1

    dry_run: bool = False
    force: bool = False
    fact_check: bool = True  # check pages against the code graph and correct mistakes
    plan: bool = False
    preview: bool = False  # report what a run would change, without Claude or publishing
    preview_path: str = "docbot-preview.md"
    out_dir: str = "docbot-out"
    output: str = "confluence"  # where pages go: confluence or markdown
    markdown_dir: str = "docs"
    report_path: str = "docbot-report.json"  # empty turns the report off

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Config:
        """Build config from the INPUT_* variables a composite action sets, plus GitHub defaults."""
        env = dict(os.environ if env is None else env)

        def get(name: str, default: str = "") -> str:
            return env.get(f"INPUT_{name.upper().replace('-', '_')}", default).strip()

        repo_full = env.get("GITHUB_REPOSITORY", "")
        cfg = cls(
            repo_root=get("repo-root", ".") or ".",
            repo_name=get("repo-name") or repo_full.split("/")[-1],
            commit_sha=env.get("GITHUB_SHA", ""),
            anthropic_api_key=get("anthropic-api-key") or env.get("ANTHROPIC_API_KEY", ""),
            model=get("model") or cls.model,
            effort=get("effort") or cls.effort,
            confluence_base_url=get("confluence-base-url").rstrip("/"),
            confluence_email=get("confluence-email"),
            confluence_api_token=get("confluence-api-token"),
            confluence_space_key=get("confluence-space-key"),
            parent_page_id=get("parent-page-id"),
            module_depth=_parse_int("module-depth", get("module-depth"), cls.module_depth),
            max_file_kb=_parse_int("max-file-kb", get("max-file-kb"), cls.max_file_kb),
            concurrency=_parse_int("concurrency", get("concurrency"), cls.concurrency),
            dry_run=_truthy(get("dry-run", "false")),
            force=_truthy(get("force", "false")),
            fact_check=_truthy(get("fact-check", "true")),
            output=get("output", cls.output).lower() or cls.output,
            markdown_dir=get("markdown-dir", cls.markdown_dir) or cls.markdown_dir,
            preview=_truthy(get("preview", "false")),
            preview_path=env.get("INPUT_PREVIEW_PATH", cls.preview_path).strip(),
            report_path=env.get("INPUT_REPORT_PATH", cls.report_path).strip(),
        )
        if inc := get("include"):
            cfg.include = _split_patterns(inc)
        if exc := get("exclude"):
            cfg.exclude = cfg.exclude + _split_patterns(exc)
        return cfg

    @property
    def publishes_to_confluence(self) -> bool:
        if self.preview:
            return self.output == "confluence"  # a preview reads the same site, ignoring dry-run
        return self.output == "confluence" and not self.dry_run and not self.plan

    def validate(self) -> None:
        missing = []
        if not self.repo_name:
            missing.append("repo-name")
        if not self.anthropic_api_key and not (self.plan or self.preview):
            missing.append("anthropic-api-key")
        self.output = self.output.strip().lower()
        if self.output not in OUTPUTS:
            raise ConfigError(f"output must be one of {', '.join(OUTPUTS)}")
        if self.publishes_to_confluence:
            for name in (
                "confluence_base_url",
                "confluence_email",
                "confluence_api_token",
                "confluence_space_key",
            ):
                if not getattr(self, name):
                    missing.append(name.replace("_", "-"))
        if missing:
            raise ConfigError("Missing required settings: " + ", ".join(missing))
        if self.effort not in EFFORT_LEVELS:
            raise ConfigError(f"effort must be one of {', '.join(EFFORT_LEVELS)}")
        if self.module_depth < 1:
            raise ConfigError("module-depth must be 1 or more")
        if self.max_file_kb < 1:
            raise ConfigError("max-file-kb must be 1 or more")
        if not 1 <= self.concurrency <= MAX_CONCURRENCY:
            raise ConfigError(f"concurrency must be between 1 and {MAX_CONCURRENCY}")
        if self.confluence_base_url and not self.confluence_base_url.startswith("https://"):
            raise ConfigError("confluence-base-url must start with https://")
