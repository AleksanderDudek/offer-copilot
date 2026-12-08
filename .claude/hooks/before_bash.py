#!/usr/bin/env python3
"""PreToolUse hook (Bash): block `git commit` when the change being committed contains something that looks
like a secret (API keys, private keys, .env files). Exit code 2 blocks the call and tells Claude why."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2])

PATTERNS = {
    "Anthropic API key": re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}"),
    "OpenAI API key": re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9]{32,}"),
    "AWS access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "GitHub token": re.compile(r"\b(?:ghp|gho|ghs|ghu)_[A-Za-z0-9]{36}\b|\bgithub_pat_[A-Za-z0-9_]{40,}"),
    "Google API key": re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"),
    "Slack token": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    "Langfuse secret key": re.compile(r"\bsk-lf-[A-Za-z0-9-]{20,}"),
    "private key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
}
FORBIDDEN_FILES = re.compile(r"(^|/)(\.env(\.[^/]*)?|id_rsa|id_ed25519|[^/]+\.pem|credentials\.json)$")
ALLOWED_FILES = {".env.example"}


def scan(diff: str) -> list[str]:
    findings: list[str] = []
    current = ""
    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:]
            name = current.rsplit("/", 1)[-1]
            if FORBIDDEN_FILES.search(current) and name not in ALLOWED_FILES:
                findings.append(f"{current}: file must not be committed")
            continue
        if line.startswith("+") and not line.startswith("+++"):
            for label, pattern in PATTERNS.items():
                if pattern.search(line):
                    findings.append(f"{current}: looks like a {label}")
    return sorted(set(findings))


def main() -> int:
    data = json.load(sys.stdin)
    command = (data.get("tool_input") or {}).get("command") or ""
    if not re.search(r"\bgit\b[^|;&]*\bcommit\b", command):
        return 0
    all_tracked = bool(re.search(r"\bcommit\b[^|;&]*\s-(?:[a-zA-Z]*a[a-zA-Z]*)\b", command))
    args = ["git", "diff", "--cached", "-U0"] if not all_tracked else ["git", "diff", "HEAD", "-U0"]
    diff = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False).stdout  # noqa: S603 - fixed git argv
    findings = scan(diff)
    if findings:
        print("Commit blocked by the secret scan:\n- " + "\n- ".join(findings), file=sys.stderr)
        print("Remove the secret (use .env / a secret manager) and try again.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
