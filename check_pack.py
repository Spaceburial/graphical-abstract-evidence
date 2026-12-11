#!/usr/bin/env python3
"""Mechanical package check; it does not certify scientific correctness."""
import json
from pathlib import Path
import sys

ALLOWED = {"md", "json", "csv", "txt", "py", "sh"}
SKIP_PARTS = {".git", "__pycache__", ".venv", "venv", "node_modules"}


def inspect(root):
    root = Path(root).resolve()
    errors = []
    files = []
    for path in root.rglob("*"):
        if any(part in SKIP_PARTS for part in path.relative_to(root).parts):
            continue
        if path.is_symlink():
            errors.append(f"symlink: {path.relative_to(root)}")
        elif path.is_file():
            files.append(path)
    total = sum(path.stat().st_size for path in files)
    maximum = max((path.stat().st_size for path in files), default=0)
    if not (root / "SKILL.md").is_file():
        errors.append("root SKILL.md missing")
    if len(files) > 50:
        errors.append(f"too many files: {len(files)}")
    if maximum > 500_000:
        errors.append(f"file exceeds 500KB: {maximum}")
    if total > 2_000_000:
        errors.append(f"package exceeds 2MB: {total}")
    crlf = 0
    for path in files:
        relative = path.relative_to(root)
        suffix = path.suffix.lstrip(".").lower()
        if suffix not in ALLOWED:
            errors.append(f"disallowed extension: {relative}")
        raw = path.read_bytes()
        if raw.startswith(b"\xef\xbb\xbf"):
            errors.append(f"UTF-8 BOM: {relative}")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            errors.append(f"not UTF-8: {relative}: {exc}")
            continue
        crlf += raw.count(b"\r\n")
        if "\r" in text:
            errors.append(f"CR/CRLF line ending: {relative}")
        secret_markers = ("github_" + "pat_", "asp" + "_f", "BEGIN PRIVATE" + " KEY")
        if any(secret in text for secret in secret_markers):
            errors.append(f"credential-like content: {relative}")
    if crlf:
        errors.append(f"CRLF sequences: {crlf}")
    skill = root / "SKILL.md"
    if skill.is_file():
        lines = skill.read_text(encoding="utf-8").splitlines()
        if len(lines) > 60:
            errors.append(f"SKILL.md exceeds 60 lines: {len(lines)}")
        if not lines or lines[0].strip() != "---" or "---" not in lines[1:]:
            errors.append("invalid YAML frontmatter delimiters")
        else:
            end = lines[1:].index("---") + 1
            frontmatter = "\n".join(lines[1:end])
            try:
                import yaml
                data = yaml.safe_load(frontmatter)
            except ImportError:
                data = dict(line.split(":", 1) for line in frontmatter.splitlines() if ":" in line and not line.startswith(" "))
            except Exception as exc:
                data = {}
                errors.append(f"frontmatter YAML: {exc}")
            if not isinstance(data, dict) or not data.get("name") or not data.get("description"):
                errors.append("frontmatter requires non-empty name and description")
    github = root / "GITHUB_URL.txt"
    if not github.is_file() or not github.read_text(encoding="utf-8").splitlines()[0].startswith("https://github.com/"):
        errors.append("GITHUB_URL.txt first line must be a GitHub HTTPS URL")
    return {"root": str(root), "files": len(files), "bytes": total, "largest_file_bytes": maximum, "skill_lines": len(skill.read_text(encoding='utf-8').splitlines()) if skill.exists() else None, "crlf": crlf, "errors": errors, "result": "pass" if not errors else "fail"}


if __name__ == "__main__":
    report = inspect(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(0 if report["result"] == "pass" else 1)
