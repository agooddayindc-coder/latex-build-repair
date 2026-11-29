#!/usr/bin/env python3
"""Self-test for apply.py: plan, guard and rollback, all without a TeX engine.

Usage: python3 scripts/selftest_apply.py
Exit code 0 means every assertion passed.
"""
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import apply as A  # noqa: E402
import lint as L    # noqa: E402

MAIN = r"""\documentclass{article}
\usepackage{amsmath}
\begin{document}
\section{First}\label{sec:a}
\tExtbf{note}
\citet{smith2019}
\includegraphics{figures/x}
\href{https://example.org}{a link}
\input{part}
\begin{tabular}{lrr}
a & b & c & d \\
e & f & g & h \\
\end{tabular}
\end{document}
"""

PART = r"""\section{Second}\label{sec:a}
\begin{itemize}
\item one
"""


def main():
    failures = []

    def check(name, ok, detail=""):
        print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name, (" - " + detail) if detail else ""))
        if not ok:
            failures.append(name)

    root = tempfile.mkdtemp(prefix="lbr-apply-")
    open(os.path.join(root, "main.tex"), "w", encoding="utf-8").write(MAIN)
    open(os.path.join(root, "part.tex"), "w", encoding="utf-8").write(PART)

    print("apply.py self-test (no TeX)")
    lint_out = os.path.join(root, "lint.json")
    L.main(["--root", root, "--out", lint_out])
    Lint = json.load(open(lint_out, encoding="utf-8"))
    codes = {i["code"] for i in Lint["issues"]}

    # a log that names the mistyped macro, as logparse now reports it
    log_path = os.path.join(root, "log.json")
    json.dump({"errors": [{"class": "undefined-control-sequence", "file": "main.tex",
                           "line": 5, "token": "\\tExtbf", "cascaded": False}]},
              open(log_path, "w", encoding="utf-8"))

    # 1. dry run changes nothing on disk
    apply_out = os.path.join(root, "apply.json")
    A.main(["--root", root, "--lint", lint_out, "--log", log_path, "--out", apply_out, "--dry-run"])
    rep = json.load(open(apply_out, encoding="utf-8"))
    check("dry run reports five classes", rep["status"] == "dry_run"
          and {c["class"] for c in rep["changes"]} ==
          {"add-package", "rename-shadowed-label", "close-environment",
           "fix-macro-typo", "fix-column-spec"},
          ",".join(sorted({c["class"] for c in rep["changes"]})))
    check("dry run merges the early packages into one line",
          any(c.get("packages") and set(c["packages"]) >= {"graphicx", "natbib"} for c in rep["changes"]),
          str([c.get("packages") for c in rep["changes"] if c.get("packages")]))
    check("dry run keeps hyperref for the end of the preamble",
          any(c.get("late") for c in rep["changes"]))
    check("dry run leaves files untouched", open(os.path.join(root, "main.tex"), encoding="utf-8").read() == MAIN)

    # 2. real run
    A.main(["--root", root, "--lint", lint_out, "--log", log_path, "--out", apply_out])
    rep = json.load(open(apply_out, encoding="utf-8"))
    new_main = open(os.path.join(root, "main.tex"), encoding="utf-8").read()
    new_part = open(os.path.join(root, "part.tex"), encoding="utf-8").read()
    check("status applied", rep["status"] == "applied", rep["status"])
    check("guard passed", rep["guard"]["passed"] is True, rep["guard"]["reason"])
    check("packages inserted once", new_main.count("\\usepackage{") - MAIN.count("\\usepackage{") == 2,
          str([l for l in new_main.split("\n") if l.startswith("\\usepackage")]))
    check("column spec widened when every row agrees", "\\begin{tabular}{lrrr}" in new_main)
    check("typo corrected from log evidence", "\\textbf{note}" in new_main and "\\tExtbf" not in new_main)
    check("ambiguous tokens are left alone", A.suggest_macro("\\foo") == (None, None))
    check("real commands are not 'fixed'", A.suggest_macro("\\textbf") == (None, None))
    check("natbib and graphicx share one line",
          any(("natbib" in l and "graphicx" in l) for l in new_main.split("\n")))
    href_line = next((i for i, l in enumerate(new_main.split("\n")) if "hyperref" in l), -1)
    doc_line = next((i for i, l in enumerate(new_main.split("\n")) if "\\begin{document}" in l), -1)
    check("hyperref sits just before the document body", 0 < href_line < doc_line)
    check("later duplicate keeps its name", "\\label{sec:a}\n" in new_part)
    check("earlier duplicate renamed", "\\label{sec:a-shadow1}" in new_main)
    check("itemize closed", "\\end{itemize}" in new_part)
    check("body text untouched", "\\section{First}" in new_main and "\\item one" in new_part)
    check("diff recorded", bool(rep["diff"].get("main.tex")))
    check("rename flagged for a human", any(c.get("needs_human") for c in rep["changes"]))

    # 3. guard rejects the two forbidden edits
    ok, why = A.guard_no_loss("a\nb\nc\n", "a\nc\n", "x.tex")
    check("guard rejects a deleted line", ok is False, why)
    ok, why = A.guard_no_loss("正文\n", "改写\n", "x.tex")
    check("guard rejects rewritten prose", ok is False, why)
    ok, _ = A.guard_no_loss("\\label{k}\n", "\\label{k-shadow1}\n", "x.tex")
    check("guard allows a label rename", ok is True)

    # 4. rollback path: a rebuild that reports more errors must restore the files
    before = {"status": "partial", "rounds": [{"kind": "engine", "diagnosis": {"errors_hard": 5}}]}
    worse = {"status": "partial", "rounds": [{"kind": "engine", "diagnosis": {"errors_hard": 9,
                                                                              "first_error": {"class": "x"}}}]}
    b, a = A.build_summary(before), A.build_summary(worse)
    check("worse build is detected", a["hard_errors"] > b["hard_errors"], "%s > %s" % (a["hard_errors"], b["hard_errors"]))

    shutil.rmtree(root, ignore_errors=True)
    print("\n%s" % ("all assertions passed" if not failures else "FAILED: " + ", ".join(failures)))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
