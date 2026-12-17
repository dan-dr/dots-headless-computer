#!/usr/bin/env python3
"""Check Markdown links, public examples and private-state artifacts."""

from pathlib import Path
import re
import sys
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
SKIP = {".git", "__pycache__", ".ruff_cache", ".venv", "node_modules"}
PRIVATE = {
    ".codex",
    ".dots-unkernel",
    ".env",
    "auth.json",
    "config.json",
    "environment-id",
    "registration.json",
    "installation.json",
    "enrollment-attempt.json",
    "supervisor-status.json",
    "dots-headless-renewal.json",
    "last-attachment.json",
    "dots-headless-handoff.json",
    "verification.txt",
    "write-check.json",
    "codex",
}
EXTENSIONS = {".asar", ".deb", ".erofs", ".key", ".log", ".pem", ".sqlite", ".tgz", ".wasm"}
LINK = re.compile(r"\]\(([^)]+)\)")
CHAT = re.compile(r"chatgpt\.com/dots/[a-f0-9-]{36}~[a-f0-9]{32}", re.I)
LOCAL_PATH = re.compile(r"/(?:Users|home)/[^/<\s]+/")
problems = []


def anchors(path):
    source = path.read_text(encoding="utf-8")
    headings = re.findall(r"^#+ (.+)$", source, re.MULTILINE)
    return {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings}


def markdown(path):
    source = path.read_text(encoding="utf-8")
    label = str(path.relative_to(ROOT))
    if "\u2014" in source:
        problems.append(label + ": emdash")
    if CHAT.search(source) or LOCAL_PATH.search(source):
        problems.append(label + ": private link or host-specific path")
    if path.parent == ROOT / "docs" and not source.startswith("---\nread_when:\n"):
        problems.append(label + ": missing read_when")
    for href in LINK.findall(source):
        parsed = urllib.parse.urlsplit(href)
        if parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname == "127.0.0.1"):
            continue
        target = (path.parent / parsed.path).resolve() if parsed.path else path
        if parsed.scheme or parsed.netloc or ROOT not in target.parents or not target.is_file():
            problems.append(label + ": invalid local link " + href)
        elif parsed.fragment and parsed.fragment not in anchors(target):
            problems.append(label + ": missing heading " + href)


def check(directory):
    for path in directory.iterdir():
        if path.name in SKIP or path.name.startswith("._"):
            continue
        if (
            path.is_symlink()
            or path.name in PRIVATE
            or path.name.startswith(".env.")
            or re.fullmatch(r"reply-[0-9a-f]{16}\.txt", path.name)
            or path.suffix in EXTENSIONS
            or path.name.endswith(".tar.gz")
        ):
            problems.append("Unexpected artifact: " + str(path.relative_to(ROOT)))
        elif path.is_dir():
            check(path)
        elif path.suffix == ".md":
            markdown(path)
        elif path.suffix == ".py":
            compile(path.read_text(encoding="utf-8"), str(path), "exec")


if __name__ == "__main__":
    check(ROOT)
    if problems:
        sys.exit("\n".join(problems))
    print("PASS  Local links, headings, Python syntax and private-state artifact checks.")
