"""Find the repo's source files and group them into modules."""

from __future__ import annotations

import hashlib
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import pathspec

ROOT_MODULE = "(root)"
MAX_TRACKED_FILES = 200


@dataclass
class SourceFile:
    path: str  # repo-relative, forward slashes
    text: str


@dataclass
class Module:
    name: str
    files: list[SourceFile] = field(default_factory=list)

    @property
    def total_chars(self) -> int:
        return sum(len(f.text) for f in self.files)

    def content_hash(self, salt: str = "") -> str:
        """Stable hash of every file path and its contents, so unchanged modules can be skipped."""
        h = hashlib.sha256(salt.encode())
        for f in sorted(self.files, key=lambda f: f.path):
            h.update(f.path.encode())
            h.update(b"\0")
            h.update(f.text.encode("utf-8", errors="replace"))
            h.update(b"\0")
        return h.hexdigest()

    def file_hashes(self) -> dict[str, str]:
        """Path -> short hash of each file's text, kept with a page so a preview can name changes.

        Hashes are cut to 16 characters, and a module with more than MAX_TRACKED_FILES files
        records none, so the saved state stays far below Confluence's property size limit.
        A preview then falls back to saying the code changed without naming files.
        """
        if len(self.files) > MAX_TRACKED_FILES:
            return {}
        return {
            f.path: hashlib.sha256(f.text.encode("utf-8", errors="replace")).hexdigest()[:16]
            for f in self.files
        }


def list_files(root: Path) -> list[str]:
    """Tracked files from git, or every file under root when it isn't a git checkout."""
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=root,
            capture_output=True,
            check=True,
        ).stdout
        return [p for p in out.decode("utf-8", errors="replace").split("\0") if p]
    except (subprocess.CalledProcessError, FileNotFoundError):
        paths = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d != ".git"]
            for name in filenames:
                rel = Path(dirpath, name).relative_to(root)
                paths.append(rel.as_posix())
        return sorted(paths)


def _is_binary(data: bytes) -> bool:
    return b"\0" in data[:8192]


def module_name(path: str, depth: int) -> str:
    parts = PurePosixPath(path).parts[:-1]
    if not parts:
        return ROOT_MODULE
    return "/".join(parts[:depth])


def scan(
    root: str | Path,
    include: list[str],
    exclude: list[str],
    module_depth: int = 1,
    max_file_kb: int = 200,
) -> list[Module]:
    root = Path(root)
    include_spec = pathspec.GitIgnoreSpec.from_lines(include) if include else None
    exclude_spec = pathspec.GitIgnoreSpec.from_lines(exclude)
    max_bytes = max_file_kb * 1024

    modules: dict[str, Module] = {}
    for rel in list_files(root):
        if exclude_spec.match_file(rel):
            continue
        if include_spec and not include_spec.match_file(rel):
            continue
        full = root / rel
        try:
            # A symlink can point outside the repo (or at a secret); never read through it.
            if full.is_symlink() or not full.is_file() or full.stat().st_size > max_bytes:
                continue
            data = full.read_bytes()
        except OSError:
            continue
        if not data.strip() or _is_binary(data):
            continue
        name = module_name(rel, module_depth)
        modules.setdefault(name, Module(name)).files.append(
            SourceFile(rel, data.decode("utf-8", errors="replace"))
        )

    for m in modules.values():
        m.files.sort(key=lambda f: f.path)
    return [modules[k] for k in sorted(modules, key=lambda n: (n != ROOT_MODULE, n))]
