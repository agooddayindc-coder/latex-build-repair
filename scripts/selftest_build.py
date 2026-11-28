#!/usr/bin/env python3
"""Self-test for the round executor in build.py, using an injected fake engine.

Why this exists: an evaluation image may have no TeX at all, and a reviewer
should not have to trust an untested loop. This script replaces `subprocess.run`
and `shutil.which` with a deterministic fake and asserts the three outcomes the
orchestrator claims to distinguish:

    converge  -> status complete, 2 rounds, PDF artifact hashed
    hard fail -> status failed, first_error captured with file/line
    never     -> status partial, max rounds reached, rerun still requested

It never writes outside a temporary directory and never claims a real build.

Usage:
    python3 scripts/selftest_build.py
"""

import hashlib
import json
import os
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import build as buildmod  # noqa: E402

MAIN = r"""\documentclass{article}
\usepackage{amsmath}
\begin{document}
\section{Intro}\label{sec:intro}
See Section~\ref{sec:intro} and \citep{smith2019}.
\end{document}
"""

FAIL_LOG = """./main.tex:5: Undefined control sequence.
l.5 \tExtbf
                   {bold}
No pages of output.
"""


class FakeProc(object):
    def __init__(self, rc, out=b"mock 1.0"):
        self.returncode = rc
        self.stdout = out
        self.stderr = b""


def install_fake(mode):
    state = {"calls": 0}

    def fake_run(cmd, **kwargs):
        cwd = kwargs.get("cwd") or os.getcwd()
        if "--version" in cmd:
            return FakeProc(0)
        state["calls"] += 1
        n = state["calls"]
        if mode == "fail":
            with open(os.path.join(cwd, "main.log"), "w", encoding="utf-8") as fh:
                fh.write(FAIL_LOG)
            return FakeProc(1)
        with open(os.path.join(cwd, "main.pdf"), "wb") as fh:
            fh.write(b"%PDF-1.4 fake artifact for the self-test\n")
        if mode == "converge":
            rerun = "LaTeX Warning: Label(s) may have changed. Rerun to get cross-references right.\n" if n == 1 else ""
            aux = "\\relax\n\\@writefile{sec}{\\contentsline{section}{Intro}}\n"
        else:  # never converges
            rerun = "LaTeX Warning: Rerun to get cross-references right.\n"
            aux = "\\relax\n%% round %d\n" % n
        with open(os.path.join(cwd, "main.log"), "w", encoding="utf-8") as fh:
            fh.write("This is pdfTeX, Version 3.141592653 (fake)\n(./main.tex\n%s [1])\n"
                     "Output written on main.pdf (1 page).\n" % rerun)
        with open(os.path.join(cwd, "main.aux"), "w", encoding="utf-8") as fh:
            fh.write(aux)
        return FakeProc(0)

    buildmod.subprocess.run = fake_run
    buildmod.shutil.which = lambda name: "/usr/bin/" + name if name in (
        "pdflatex", "latexmk", "bibtex", "biber", "kpsewhich") else None


def run_build(root, max_rounds=4):
    args = types.SimpleNamespace(root=root, main=None, out=None, dry_run=False,
                                 no_latexmk=True, max_rounds=max_rounds, deadline=120.0)
    result = buildmod.Builder(args).run()
    # the JSON must serialise; a non-serialisable value would break report.py
    json.dumps(result, ensure_ascii=False)
    return result


def main():
    failures = []

    def check(name, ok, detail=""):
        print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name, (" - " + detail) if detail else ""))
        if not ok:
            failures.append(name)

    print("build.py executor self-test (fake engine, no TeX)")
    for mode in ("converge", "fail", "never"):
        root = tempfile.mkdtemp(prefix="lbr-selftest-%s-" % mode)
        with open(os.path.join(root, "main.tex"), "w", encoding="utf-8") as fh:
            fh.write(MAIN)
        install_fake(mode)
        print("\nmode=%s" % mode)
        res = run_build(root, max_rounds=4)
        print("    status=%s rounds=%d converged=%s"
              % (res["status"], len(res["rounds"]), res["convergence"]["converged"]))
        if mode == "converge":
            check("status complete", res["status"] == "complete")
            check("two rounds were needed", len(res["rounds"]) == 2, "rounds=%d" % len(res["rounds"]))
            check("convergence proven", res["convergence"]["converged"] is True)
            check("criteria all true", all(res["convergence"]["criteria"].values()),
                  str(res["convergence"]["criteria"]))
            pdf = [a for a in res["artifacts"] if a["role"] == "pdf"]
            check("pdf artifact hashed", bool(pdf) and len(pdf[0]["sha256"]) == 64)
            real = hashlib.sha256(open(os.path.join(root, "main.pdf"), "rb").read()).hexdigest()
            check("hash matches the file", bool(pdf) and pdf[0]["sha256"] == real)
            check("packages parsed from preamble", "amsmath" in res["packages"],
                  ",".join(res["packages"]))
            check("engine detected as pdflatex", res["engine"]["name"] == "pdflatex")
        elif mode == "fail":
            check("status failed", res["status"] == "failed")
            check("no PDF produced", not any(a["role"] == "pdf" for a in res["artifacts"]))
            fe = res["rounds"][0]["diagnosis"]["first_error"]
            check("first error has file and line",
                  bool(fe) and fe["class"] == "undefined-control-sequence" and fe["line"] == 5,
                  json.dumps(fe))
            check("cascade suppression keeps root count at 1",
                  res["rounds"][0]["diagnosis"]["errors_hard"] == 1)
        else:
            check("status partial", res["status"] == "partial")
            check("max rounds reached", len(res["rounds"]) == 4, "rounds=%d" % len(res["rounds"]))
            check("convergence refused", res["convergence"]["converged"] is False)
            check("reason names the instability",
                  any("not stable" in r for r in res["convergence"]["reasons"]),
                  str(res["convergence"]["reasons"]))

    print("\n%d assertion(s) failed" % len(failures) if failures else "\nall assertions passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
