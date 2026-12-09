"""Measure an agentic SDLC from what a repository already holds (specs/016): the commit history and its trailers,
the ``specs/NNN-*/`` folders, and, when a token is given, the pull requests on GitHub. Nothing here knows the host
application; ``scripts/sdlc_metrics.py`` adds the app's eval results and run costs."""

from agentkit.sdlc.activity import AI_PATTERNS, Week, agent_assisted, weekly
from agentkit.sdlc.git import Commit, FileChange, read_commits, window

__all__ = [
    "AI_PATTERNS",
    "Commit",
    "FileChange",
    "Week",
    "agent_assisted",
    "read_commits",
    "weekly",
    "window",
]
