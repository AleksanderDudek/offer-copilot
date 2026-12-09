"""A throwaway git repository with dated commits, for the ``agentkit.sdlc`` tests (specs/016)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

AGENT = "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"


class Repo:
    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Dev")
        self.git("config", "user.email", "dev@example.com")
        self.git("config", "commit.gpgsign", "false")

    @classmethod
    def at(cls, root: Path) -> Repo:
        """An existing repository (a clone), without initialising it."""
        repo = cls.__new__(cls)
        repo.root = root
        return repo

    @staticmethod
    def clone(source: str, target: Path, *args: str) -> None:
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(
            ["git", "clone", "-q", *args, source, str(target)], check=True, capture_output=True, env=env
        )

    def git(self, *args: str, when: str | None = None) -> str:
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        if when:
            env |= {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
        out = subprocess.run(
            ["git", "-C", str(self.root), *args], check=True, capture_output=True, text=True, env=env
        )
        return out.stdout

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def commit(self, message: str, when: str, files: dict[str, str] | None = None) -> str:
        """Write ``files`` (path → text), stage everything and commit with both dates set to ``when``."""
        for path, text in (files or {}).items():
            self.write(path, text)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message, when=when)
        return self.git("rev-parse", "HEAD").strip()
