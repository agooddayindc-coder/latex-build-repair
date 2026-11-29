#!/usr/bin/env python3
"""Self-audit of the skill as a submission artifact.

Checks the platform resource contract and the authoring hygiene rules:
  * at most 50 UTF-8 text files, 500 KB each, 2 MB total, no symlinks
  * every shipped file decodes as UTF-8
  * no Windows absolute paths, no personal home directories
  * documentation and scripts call python3, not a bare python
  * no file extensions the submission precheck rejects (.blg, .aux, .bbl, .out, .pyc)

Generated directories (.tmp, demo-out, __pycache__) are ignored.

Usage:
    python3 scripts/audit.py
    python3 scripts/audit.py --root . --json audit.json
"""

import argparse
import json
import os
import re
import sys

MAX_FILES = 50
MAX_FILE_BYTES = 500 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024
IGNORE_DIRS = {".git", ".tmp", "demo-out", "__pycache__", ".idea", ".vscode"}

WIN_ABS = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]{1,2}[A-Za-z]")
HOME_PATHS = re.compile(r"(/home/[A-Za-z]|/Users/[A-Za-z]|[A-Za-z]:\\Users\\[A-Za-z])")
BARE_PYTHON = re.compile(r"(?:^|[\s`$>(])python\s+(?:-|scripts/|examples/|\w+\.py)")
TEXT_EXT = {".md", ".py", ".json", ".txt", ".tex", ".bib", ".yaml", ".yml", ".cfg", ".toml"}
# Extensions the submission precheck has been observed to reject outright.
# .blg and .log were both rejected on 2026-11-29, one per round:/n# "unsupported Skill resource: biber-warnings.blg" then "... missing-dollar.log".
REJECTED_EXT = {".blg", ".log", ".aux", ".bbl", ".out", ".pyc", ".zip", ".exe", ".dll", ".so"}


def walk(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORE_DIRS)
        for name in sorted(filenames):
            yield os.path.join(dirpath, name)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Audit the skill against the submission limits.")
    ap.add_argument("--root", default=None, help="skill root (default: parent of scripts/)")
    ap.add_argument("--json", default=None, help="also write the report as JSON")
    args = ap.parse_args(argv)
    root = os.path.abspath(args.root or os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    files = []
    violations = []
    symlinks = 0
    total = 0
    for path in walk(root):
        rel = os.path.relpath(path, root).replace("\\", "/")
        if os.path.islink(path):
            symlinks += 1
            violations.append({"rule": "symlink", "path": rel, "detail": "symbolic links are not allowed"})
            continue
        size = os.path.getsize(path)
        total += size
        ext = os.path.splitext(path)[1].lower()
        entry = {"path": rel, "bytes": size, "ext": ext}
        files.append(entry)
        if size > MAX_FILE_BYTES:
            violations.append({"rule": "file_size", "path": rel,
                               "detail": "%d B exceeds the 500 KB cap" % size})
        if ext in REJECTED_EXT:
            violations.append({"rule": "extension", "path": rel,
                               "detail": "%s is rejected by the submission precheck; rename it (e.g. %s.txt) or drop it" % (ext, ext)})
        if ext in TEXT_EXT:
            with open(path, "rb") as fh:
                raw = fh.read()
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                violations.append({"rule": "encoding", "path": rel,
                                   "detail": "not valid UTF-8 at byte %d" % exc.start})
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                m = WIN_ABS.search(line)
                if m:
                    violations.append({"rule": "absolute_path", "path": rel, "line": lineno,
                                       "detail": "drive-letter path: %s" % m.group(0)[:24]})
                m = HOME_PATHS.search(line)
                if m:
                    violations.append({"rule": "personal_path", "path": rel, "line": lineno,
                                       "detail": "home directory path: %s" % m.group(0)[:24]})
                if BARE_PYTHON.search(line) and "python3" not in BARE_PYTHON.search(line).group(0):
                    violations.append({"rule": "bare_python", "path": rel, "line": lineno,
                                       "detail": "use python3 (with a command -v fallback note)"})
            entry["lines"] = text.count("\n") + (0 if text.endswith("\n") else 1)

    if len(files) > MAX_FILES:
        violations.append({"rule": "file_count", "path": ".", "detail": "%d files exceed the cap of 50" % len(files)})
    if total > MAX_TOTAL_BYTES:
        violations.append({"rule": "total_size", "path": ".", "detail": "%d B exceeds the 2 MB cap" % total})

    files.sort(key=lambda f: f["path"])
    biggest = max(files, key=lambda f: f["bytes"]) if files else {"path": "-", "bytes": 0}
    report = {
        "tool": "audit",
        "version": "1.0",
        "root": os.path.basename(root),
        "files": len(files),
        "total_bytes": total,
        "largest": {"path": biggest["path"], "bytes": biggest["bytes"]},
        "symlinks": symlinks,
        "limits": {"files": MAX_FILES, "file_bytes": MAX_FILE_BYTES, "total_bytes": MAX_TOTAL_BYTES},
        "violations": violations,
        "ok": not violations,
        "inventory": files,
    }

    print("latex-build-repair audit")
    print("  root        : %s" % root)
    print("  files       : %d / %d" % (len(files), MAX_FILES))
    print("  total       : %.1f KB / %.0f KB" % (total / 1024.0, MAX_TOTAL_BYTES / 1024.0))
    print("  largest     : %s (%.1f KB / 500 KB)" % (biggest["path"], biggest["bytes"] / 1024.0))
    print("  symlinks    : %d" % symlinks)
    print("  violations  : %d" % len(violations))
    for v in violations[:40]:
        loc = v["path"] + (":%d" % v["line"] if "line" in v else "")
        print("    [%s] %s - %s" % (v["rule"], loc, v["detail"]))
    if not violations:
        print("  result      : PASS")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
        print("  written     : %s" % args.json)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
