#!/usr/bin/env python3
"""One command that exercises the whole skill WITHOUT a TeX installation.

It runs, in order:
    build.py --dry-run   -> build.json   (expected status: missing_runtime here)
    lint.py              -> lint.json
    logparse.py   x7     -> logparse/*.json  (4 .log + 3 bibliography logs)
    fixplan.py           -> fixplan.json  (merged, ordered, with a guard run)
    apply.py             -> apply.json    (three mechanical fix classes, on a copy)
    report.py            -> result.json   (preserves a synthetic output_contract)

Everything printed is a SYNTHETIC EXAMPLE built from examples/broken-article and
the sample logs. It is not an official case result.

Usage:
    python3 examples/demo.py                 # run, print a summary
    python3 examples/demo.py --check         # run and assert expected outcomes
    python3 examples/demo.py --out demo-out  # write into a directory you keep
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
PROJECT = os.path.join(HERE, "broken-article")
LOGS = os.path.join(HERE, "sample-logs")

EXPECTED_FIRST = {
    "undefined-control-sequence.log.txt": "undefined-control-sequence",
    "missing-dollar.log.txt": "missing-math-shift",
    "undefined-citation.log.txt": None,          # warnings only
    "overfull-rerun.log.txt": None,              # warnings only
    "bibtex-warnings.blg.txt": None,         # warnings only
    "bibtex-missing-db.blg.txt": "missing-file",
    "biber-warnings.blg.txt": None,          # warnings only
}

CONTRACT = {
    "target_manuscript": "main.tex + sections/*.tex, editable source only",
    "evidence_required": "log excerpt per fixed error, before/after counts",
    "deliverable_form": "compilable LaTeX source tree, not a PDF or screenshot",
    "reproducibility": "engine, package list, command sequence and artifact hashes",
}


def run(args, expect=(0,)):
    cmd = [sys.executable] + args
    proc = subprocess.run(cmd, cwd=SKILL, capture_output=True)
    out = (proc.stdout or b"").decode("utf-8", errors="replace")
    err = (proc.stderr or b"").decode("utf-8", errors="replace")
    if expect and proc.returncode not in expect:
        sys.stderr.write("command failed (%d): %s\n%s\n%s\n"
                         % (proc.returncode, " ".join(args), out[-2000:], err[-2000:]))
        raise SystemExit(1)
    return proc.returncode, out, err


def load(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def rel(path):
    """Relative to the skill root when possible, absolute otherwise (temp dirs may be on another drive)."""
    try:
        r = os.path.relpath(path, SKILL)
    except ValueError:
        return os.path.abspath(path).replace("\\", "/")
    if r.startswith(".."):
        return os.path.abspath(path).replace("\\", "/")
    return r.replace("\\", "/")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Offline end-to-end demo of latex-build-repair.")
    ap.add_argument("--out", default=None, help="directory for the generated JSON (default: a temp dir)")
    ap.add_argument("--check", action="store_true", help="assert expected outcomes and exit non-zero on mismatch")
    args = ap.parse_args(argv)

    out_dir = os.path.abspath(args.out) if args.out else tempfile.mkdtemp(prefix="lbr-demo-")
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    logs_dir = os.path.join(out_dir, "logparse")
    if not os.path.isdir(logs_dir):
        os.makedirs(logs_dir)

    failures = []
    tally = {"n": 0}

    def check(name, ok, detail=""):
        tally["n"] += 1
        status = "PASS" if ok else "FAIL"
        print("  [%s] %s%s" % (status, name, (" - " + detail) if detail else ""))
        if not ok:
            failures.append(name)

    print("=" * 72)
    print("latex-build-repair offline demo - SYNTHETIC EXAMPLE, NOT AN OFFICIAL CASE")
    print("=" * 72)
    print("skill root : %s/" % os.path.basename(SKILL))
    print("project    : %s" % rel(PROJECT))
    print("output dir : %s" % (rel(out_dir) if args.out else "a temporary directory (pass --out to keep it)"))
    print("python     : %s" % sys.version.split()[0])
    print("tex        : %s" % ("found" if shutil.which("pdflatex") else "not installed (expected here)"))
    print("")

    # 1. build (dry run on purpose: no TeX is required for the demo)
    print("[1/6] build.py --dry-run")
    build_path = os.path.join(out_dir, "build.json")
    run(["scripts/build.py", "--root", rel(PROJECT), "--dry-run", "--out", build_path])
    build = load(build_path)
    print("      status=%s runner=%s engine=%s(%s) bib=%s"
          % (build["status"], build["runner"], (build.get("engine") or {}).get("name"),
             (build.get("engine") or {}).get("reason"), (build.get("bib_backend") or {}).get("name")))
    print("      next commands: %s" % " ; ".join(" ".join(c) for c in build.get("commands", [])[:3]))
    print("      static preflight: %d error(s), %d warning(s)"
          % (build["static"]["errors"], build["static"]["warnings"]))
    check("build degrades honestly without TeX",
          build["status"] in ("missing_runtime", "dry_run"),
          "status=%s" % build["status"])

    # 2. lint
    print("\n[2/6] lint.py")
    lint_path = os.path.join(out_dir, "lint.json")
    run(["scripts/lint.py", "--root", rel(PROJECT), "--out", lint_path])
    lint = load(lint_path)
    print("      main=%s files=%d" % (lint["main"], len(lint["files_scanned"])))
    print("      errors=%d warnings=%d infos=%d"
          % (lint["summary"]["errors"], lint["summary"]["warnings"], lint["summary"]["infos"]))
    for issue in lint["issues"][:6]:
        print("        %-7s %-20s %s:%d" % (issue["severity"], issue["code"], issue["file"], issue["line"]))
    codes = lint["summary"]["by_code"]
    for required in ("PKG-MISSING-GRAPHICX", "LBL-DUP", "FIG-MISSING", "TAB-COLCOUNT",
                     "MATH-DOLLAR-ODD", "REF-UNDEF", "ENV-UNCLOSED", "CITE-UNDEF"):
        check("lint reports %s" % required, required in codes)

    manifest = os.path.join(PROJECT, "template-manifest.json")
    if os.path.isfile(manifest):
        tpl_path = os.path.join(out_dir, "lint-template.json")
        run(["scripts/lint.py", "--root", rel(PROJECT), "--manifest", rel(manifest), "--out", tpl_path])
        tpl = load(tpl_path)
        tpl_hits = [i for i in tpl["issues"] if i["code"] == "TPL-MISSING"]
        print("      template manifest: %d TPL-MISSING (keywords rule is expected to fire)"
              % len(tpl_hits))
        for issue in tpl_hits:
            print("        %-7s %s" % (issue["severity"], issue["message"][:78]))
        check("template manifest adds TPL-MISSING", len(tpl_hits) >= 1)

    # 3. logparse over every fixture
    print("\n[3/6] logparse.py x%d" % len(EXPECTED_FIRST))
    parsed = {}
    for name in sorted(EXPECTED_FIRST):
        src = os.path.join(LOGS, name)
        dst = os.path.join(logs_dir, name + ".json")
        run(["scripts/logparse.py", "--log", rel(src), "--out", dst])
        payload = load(dst)
        parsed[name] = payload
        fe = payload["first_error"]
        s = payload["summary"]
        print("      %-32s kind=%-6s hard=%d cascaded=%d warn=%d rerun=%s"
              % (name, payload["source_kind"], s["errors_hard"], s["errors_cascaded"],
                 s["warnings_total"], payload["rerun_required"]))
        if fe:
            print("        first: %s at %s:%d - %s"
                  % (fe["class"], fe["file"], fe["line"], fe["message"][:56]))
        expected = EXPECTED_FIRST[name]
        got = fe["class"] if fe else None
        check("%s first_error" % name, got == expected, "expected=%s got=%s" % (expected, got))

    cascaded = parsed["undefined-control-sequence.log.txt"]
    check("cascade suppression hides the .aux fallout",
          any(e["cascaded"] and e["file"].endswith(".aux") for e in cascaded["errors"]))
    check("undefined citation fixture still requests a rerun",
          parsed["undefined-citation.log.txt"]["rerun_required"] is True)
    check("biber log is parsed as biber by content, not by extension",
          parsed["biber-warnings.blg.txt"]["source_kind"] == "biber")

    # 4. fixplan (merged) + guard
    print("\n[4/6] fixplan.py")
    print("      note: the fixtures above describe different tiny projects, so this plan")
    print("      stress-tests the merger and ordering, not one project's fix list")
    plan_path = os.path.join(out_dir, "fixplan.json")
    cmd = ["scripts/fixplan.py", "--lint", rel(lint_path), "--build", rel(build_path), "--out", plan_path]
    for name in sorted(parsed):
        cmd += ["--log", rel(os.path.join(logs_dir, name + ".json"))]
    run(cmd)
    plan = load(plan_path)
    s = plan["summary"]
    print("      %d item(s): %d blocking, %d convergence, %d cosmetic; %d need a human"
          % (s["total"], s["blocking"], s["convergence"], s["cosmetic"], s["needs_human"]))
    print("      suppressed cascade/noise entries: %d" % s["suppressed"])
    for item in plan["plan"][:4]:
        print("        %s [%s] %s %s" % (item["id"], item["stage"], item["location"], item["root_cause"][:52]))
        print("             edit: %s" % item["minimal_edit"][:96])
    check("plan is ordered blocking-first",
          plan["stages"]["blocking"] == ["FIX-%03d" % i for i in range(1, s["blocking"] + 1)])
    check("at least one item needs a human", s["needs_human"] >= 1)

    # guard: prove that deleting a paragraph is detected
    before = os.path.join(PROJECT, "sections", "results.tex")
    after = os.path.join(out_dir, "results-deleted.tex")
    with open(before, "r", encoding="utf-8") as fh:
        text = fh.read()
    with open(after, "w", encoding="utf-8") as fh:
        fh.write(text.split("\\begin{itemize}")[0])   # deletes list + table + refs
    guard_path = os.path.join(out_dir, "fixplan-guard.json")
    code, _, _ = run(["scripts/fixplan.py", "--lint", rel(lint_path), "--out", guard_path,
                      "--guard", rel(before), rel(after)], expect=(0, 2))
    guarded = load(guard_path)
    g = guarded["guard"][0]
    print("      guard: before=%s" % g["before"])
    print("      guard: after =%s" % g["after"])
    for v in g["violations"]:
        print("        %s: %s" % (v["severity"], v["message"]))
    check("guard blocks content deletion", code == 2 and not g["ok"])

    # 5. report
    print("\n[5/6] apply.py")
    work_copy = os.path.join(out_dir, "work-copy")
    if os.path.isdir(work_copy):
        shutil.rmtree(work_copy)
    shutil.copytree(PROJECT, work_copy)
    apply_path = os.path.join(out_dir, "apply.json")
    run(["scripts/apply.py", "--root", rel(work_copy), "--lint", rel(lint_path),
         "--out", apply_path])
    applied = load(apply_path)
    print("      status=%s changes=%d guard=%s advices=%d"
          % (applied["status"], len(applied["changes"]), applied["guard"]["passed"],
             len(applied.get("advisories") or [])))
    for ch in applied["changes"]:
        print("        [%s] %s:%s -> %s" % (ch["class"], ch["file"], ch["line"], ch["after"]))
    for adv in applied.get("advisories") or []:
        print("        [advice] %s %s:%s" % (adv["class"], adv["file"], adv.get("line")))

    print("\n[6/6] report.py")
    case_path = os.path.join(out_dir, "case.json")
    with open(case_path, "w", encoding="utf-8") as fh:
        json.dump({"case_id": "demo-synthetic-case", "output_contract": CONTRACT}, fh, indent=2)
    result_path = os.path.join(out_dir, "result.json")
    cmd = ["scripts/report.py", "--case", rel(case_path), "--build", rel(build_path),
           "--lint", rel(lint_path), "--plan", rel(plan_path), "--apply", apply_path,
           "--outputs-dir", out_dir, "--out", result_path]
    for name in sorted(parsed):
        cmd += ["--log", rel(os.path.join(logs_dir, name + ".json"))]
    run(cmd)
    result = load(result_path)
    print("      status=%s (%s)" % (result["status"], result["status_reason"]))
    print("      contract fields kept: %s" % ", ".join(result["contract_fields"]))
    print("      compile_evidence.available=%s first_error=%s"
          % (result["compile_evidence"]["available"],
             (result["compile_evidence"].get("first_error") or {}).get("class")))
    print("      pending fixes: %d (needs_human=%d)"
          % (result["pending_fixes"]["total"], result["pending_fixes"]["needs_human"]))
    print("      uncertainty entries: %d" % len(result["uncertainty"]))
    print("      artifacts: %d" % len(result["artifacts"]))
    check("result keeps every contract field",
          all(k in result for k in CONTRACT))
    check("result keeps case_id", result["case_id"] == "demo-synthetic-case")
    check("status reflects the missing runtime", result["status"] in ("missing_runtime", "partial"))
    check("apply planned three fix classes",
          {c["class"] for c in applied["changes"]} ==
          {"add-package", "rename-shadowed-label", "close-environment"},
          ",".join(sorted({c["class"] for c in applied["changes"]})))
    check("apply kept the guard green", applied["guard"]["passed"] is True)
    check("a deviating row is reported, not rewritten",
          any(a["class"] == "row-cell-count" and a.get("rows") == [34]
              for a in applied.get("advisories") or []),
          str([(a["class"], a.get("rows")) for a in applied.get("advisories") or []]))
    check("apply never touched the bundled fixture",
          open(os.path.join(PROJECT, "sections/results.tex"), encoding="utf-8").read().count("\\end{itemize}") == 0)
    check("result carries the applied changes", len(result["changes"]) == 3)

    print("\n" + "-" * 72)
    print("files written:")
    for root, _dirs, files in os.walk(out_dir):
        for name in sorted(files):
            p = os.path.join(root, name)
            shown = os.path.relpath(p, out_dir).replace("\\", "/")
            if args.out:
                shown = os.path.join(args.out, shown).replace("\\", "/")
            print("  %-46s %6d B" % (shown, os.path.getsize(p)))
    print("-" * 72)
    if args.check:
        if failures:
            print("CHECK FAILED: %d item(s)" % len(failures))
            return 1
        print("CHECK PASSED: %d assertions" % tally["n"])
        return 0
    print("SYNTHETIC EXAMPLE ONLY - generated from bundled fixtures, not from an official case.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
