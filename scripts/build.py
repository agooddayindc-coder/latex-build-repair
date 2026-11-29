#!/usr/bin/env python3
"""Compile orchestrator with round-level evidence and a convergence verdict.

Detects main file / engine / bibliography backend, prefers latexmk, falls back
to an explicit multi-pass sequence, and records every round (command, exit
code, duration, log path, rerun flag, aux/bbl fingerprints).

Honesty rules:
  * no TeX on PATH -> status "missing_runtime", static findings still returned
  * no PDF produced -> status "failed", never "complete"
  * a deadline hit mid-loop -> status "partial" plus the reason

Usage:
    python3 scripts/build.py --root examples/broken-article --out build.json
    python3 scripts/build.py --root . --dry-run --out build.json
    python3 scripts/build.py --root . --engine xelatex --deadline 300
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import lint as lintmod      # noqa: E402
import logparse as logmod   # noqa: E402

ENGINE_FLAG = {"latexmk": None, "pdflatex": "-pdf", "xelatex": "-xelatex",
               "lualatex": "-lualatex", "latex": "-pdf"}


def sha256(path):
    if not os.path.isfile(path):
        return None
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tail(text, n=400):
    text = (text or "").strip()
    return text[-n:]


def first_line(text):
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()[:200]
    return ""


def read_text(path):
    with open(path, "rb") as fh:
        return fh.read().decode("utf-8", errors="replace")


def detect_main(root, explicit=None):
    if explicit:
        p = explicit if os.path.isabs(explicit) else os.path.join(root, explicit)
        return os.path.abspath(p)
    best = None
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__", "demo-out", "build")]
        for name in filenames:
            if not name.lower().endswith(".tex"):
                continue
            p = os.path.join(dirpath, name)
            text = read_text(p)
            text_nc = re.sub(r"(?<!\\)%.*", "", text)
            if "\\documentclass" not in text_nc:
                continue
            score = 0
            if "\\begin{document}" in text_nc:
                score += 10
            if "\\end{document}" in text_nc:
                score += 2
            score += min(len(text) / 20000.0, 5)
            if best is None or score > best[0]:
                best = (score, p)
    return os.path.abspath(best[1]) if best else None


def detect_engine(text):
    """Return (engine, reason). Magic comment wins, then package heuristics."""
    m = re.search(r"%\s*!TEX\s+(?:TS-)?program\s*=\s*(\w+)", text, re.I)
    if m:
        name = m.group(1).lower()
        if name in ("pdflatex", "xelatex", "lualatex", "latex"):
            return name, "magic comment in the main file"
    if re.search(r"\\usepackage\s*(\[[^\]]*\])?\s*\{[^}]*\b(fontspec|unicode-math|polyglossia|xeCJK)\b", text) \
            or re.search(r"\\setmainfont|\\setCJKmainfont", text):
        return "xelatex", "fontspec/xeCJK/unicode-math requires an OpenType engine"
    if re.search(r"\\usepackage\s*(\[[^\]]*\])?\s*\{[^}]*\bmathspec\b", text):
        return "xelatex", "mathspec requires XeLaTeX"
    if re.search(r"\\documentclass\s*(\[[^\]]*\])?\s*\{ctex", text) and \
            re.search(r"\\usepackage\s*(\[[^\]]*\])?\s*\{[^}]*\b(fontspec|xeCJK)\b", text):
        return "xelatex", "ctex with OpenType fonts"
    if re.search(r"\\usepackage\s*(\[[^\]]*\])?\s*\{[^}]*\bifxetex|ifluatex\b", text) and \
            re.search(r"\\usepackage\s*(\[[^\]]*\])?\s*\{[^}]*\bpdftexcmds\b", text):
        return "pdflatex", "pdftex-specific helper packages"
    return "pdflatex", "default for a plain article-style preamble"


def detect_bib(text):
    if re.search(r"\\addbibresource|\\printbibliography", text):
        return "biber", "biblatex + \\addbibresource"
    if re.search(r"\\bibliography\s*\{", text):
        if re.search(r"\\usepackage\s*(\[[^\]]*\])?\s*\{[^}]*biblatex", text):
            return "biber", "biblatex with \\bibliography (legacy call)"
        return "bibtex", "\\bibliography + \\bibliographystyle"
    return "none", "no bibliography command found"


def latexmk_usable(exe):
    """latexmk is a Perl script in some distributions; a present file can still be unusable."""
    if not exe:
        return False, "latexmk not on PATH"
    try:
        proc = subprocess.run([exe, "-v"], capture_output=True, timeout=20)
    except subprocess.TimeoutExpired:
        return False, "latexmk -v timed out"
    except OSError as exc:
        return False, "latexmk -v could not start: %s" % exc
    text = ((proc.stdout or b"") + (proc.stderr or b"")).decode("utf-8", errors="replace")
    if proc.returncode == 0:
        return True, "latexmk -v succeeded"
    low = text.lower()
    if "perl" in low or "script engine" in low:
        return False, "latexmk needs perl, which is not installed"
    return False, "latexmk -v returned %s: %s" % (proc.returncode, first_line(text) or text[:160])


def tool_version(cmd):
    exe = shutil.which(cmd)
    if not exe:
        return None, None
    try:
        proc = subprocess.run([exe, "--version"], capture_output=True, timeout=15)
        out = (proc.stdout or b"").decode("utf-8", errors="replace") or \
              (proc.stderr or b"").decode("utf-8", errors="replace")
        return exe, first_line(out)
    except Exception:
        return exe, None


def collect_packages(text, log_text):
    names = set()
    for m in re.finditer(r"\\usepackage\s*(?:\[[^\]]*\])?\s*\{([^{}]*)\}", text):
        for n in m.group(1).split(","):
            n = n.strip()
            if n:
                names.add(n)
    if log_text:
        for m in re.finditer(r"\(([^\s()]+\.(?:sty|cls|def|clo))", log_text):
            base = os.path.basename(m.group(1))
            names.add(base.rsplit(".", 1)[0])
    return sorted(names)


def collect_fonts(text, log_text):
    declared = re.findall(r"\\(?:setmainfont|setsansfont|setmonofont|setCJKmainfont)\s*(?:\[[^\]]*\])?\s*\{([^}]*)\}", text)
    from_log = sorted(set(re.findall(r"\(([^\s()]+\.(?:tfm|pfb|otf|ttf))", log_text or "")))
    return {"declared": sorted(set(d.strip() for d in declared if d.strip())),
            "from_log": [os.path.basename(p) for p in from_log][:40]}


class Builder(object):
    def __init__(self, args):
        self.args = args
        self.root = os.path.abspath(args.root)
        self.deadline = float(args.deadline)
        self.started = time.time()

    def remaining(self):
        return self.deadline - (time.time() - self.started)

    def run(self):
        root = self.root
        main = detect_main(root, self.args.main)
        out = {
            "tool": "build", "version": "1.0",
            "root": os.path.basename(root),
            "main": None, "status": "failed", "runner": "none",
            "engine": None, "bib_backend": None, "commands": [],
            "rounds": [], "total_seconds": 0.0,
            "convergence": {"converged": False, "rounds_used": 0, "criteria": {}, "reasons": []},
            "artifacts": [], "packages": [], "fonts": {"declared": [], "from_log": []},
            "tool_versions": {}, "static": None, "warnings": [], "uncertainty": [],
            "deadline_seconds": self.deadline,
        }
        if not main or not os.path.isfile(main):
            out["status"] = "failed"
            out["warnings"].append("no main file containing \\documentclass was found")
            out["static"] = self.static_summary()
            out["total_seconds"] = round(time.time() - self.started, 3)
            return out
        out["main"] = os.path.relpath(main, root).replace("\\", "/")
        text = read_text(main)
        engine, engine_reason = detect_engine(text)
        bib, bib_reason = detect_bib(text)
        jobname = os.path.splitext(os.path.basename(main))[0]
        build_dir = os.path.dirname(main)
        target = out["main"]

        static = self.static_summary(main)
        out["static"] = static

        tools = {}
        for name in ("latexmk", engine, "bibtex", "biber", "kpsewhich"):
            path, ver = tool_version(name)
            tools[name] = {"path": path, "version": ver}
        out["tool_versions"] = tools
        have_engine = tools.get(engine, {}).get("path")
        out["engine"] = {"name": engine, "reason": engine_reason,
                         "version": (tools.get(engine) or {}).get("version")}
        out["bib_backend"] = {"name": bib, "reason": bib_reason}
        out["job"] = {"name": jobname, "dir": os.path.relpath(build_dir, root).replace("\\", "/") or "."}

        if not have_engine:
            out["status"] = "missing_runtime"
            out["warnings"].append(
                "no TeX engine on PATH: static checks ran, compilation was not attempted")
            out["uncertainty"].append(
                "compile-level facts (page count, undefined references, overfull boxes) cannot be verified without a TeX runtime")
            out["plan"] = self.plan_commands(engine, bib, target, bool(tools.get("latexmk", {}).get("path")))
            out["commands"] = out["plan"]
            out["total_seconds"] = round(time.time() - self.started, 3)
            return out

        mk_ok, mk_reason = latexmk_usable((tools.get("latexmk") or {}).get("path"))
        if self.args.no_latexmk:
            mk_ok, mk_reason = False, "disabled by --no-latexmk"
        runner = "latexmk" if mk_ok else "manual"
        out["runner"] = runner
        out["runner_reason"] = mk_reason
        if not mk_ok and (tools.get("latexmk") or {}).get("path"):
            out["warnings"].append(
                "latexmk is installed but unusable (%s); using the manual multi-pass sequence" % mk_reason)
        out["commands"] = self.plan_commands(engine, bib, target, runner == "latexmk")

        if self.args.dry_run:
            out["status"] = "dry_run"
            out["uncertainty"].append("dry run: commands were resolved and reported but not executed")
            out["total_seconds"] = round(time.time() - self.started, 3)
            return out

        max_rounds = max(1, int(self.args.max_rounds))
        prev_aux = prev_bbl = None
        log_path = os.path.join(build_dir, jobname + ".log")
        pdf_path = os.path.join(build_dir, jobname + ".pdf")
        aux_path = os.path.join(build_dir, jobname + ".aux")
        bbl_path = os.path.join(build_dir, jobname + ".bbl")
        last = None
        stopped_early = None
        for rnd in range(1, max_rounds + 1):
            if self.remaining() < 15:
                stopped_early = ("deadline",
                                 "stopped before round %d: %.1fs left of the %.0fs deadline"
                                 % (rnd, self.remaining(), self.deadline))
                break
            cmd = self.round_command(runner, engine, target)
            rec = self.exec_round(cmd, root, rnd, log_path, pdf_path)
            out["rounds"].append(rec)
            last = rec
            if rec["timed_out"]:
                stopped_early = ("timeout", "round %d exceeded its slice of the deadline" % rnd)
                break
            if runner == "manual" and bib in ("bibtex", "biber") and rnd == 1:
                bib_cmd = [bib, jobname]
                brec = self.exec_round(bib_cmd, build_dir, rnd,
                                       os.path.join(build_dir, jobname + ".blg"), None, kind="bib")
                brec["label"] = "%s pass" % bib
                out["rounds"].append(brec)
            aux_sha = sha256(aux_path)
            bbl_sha = sha256(bbl_path)
            rec["aux_sha256"] = aux_sha
            rec["bbl_sha256"] = bbl_sha
            converged, reasons, criteria = self.judge(rec, prev_aux, prev_bbl, rnd, bib, text)
            out["convergence"] = {"converged": converged, "rounds_used": rnd,
                                  "criteria": criteria, "reasons": reasons}
            prev_aux, prev_bbl = aux_sha, bbl_sha
            if converged:
                out["status"] = "complete"
                break
            if rec["diagnosis"]["errors_hard"] > 0 and not rec["rerun_required"]:
                # another identical pass cannot repair a syntax error
                stopped_early = ("hard_error", "round %d hit %d hard error(s); further passes would repeat them"
                                 % (rnd, rec["diagnosis"]["errors_hard"]))
                break

        pdf_exists = os.path.isfile(pdf_path)
        if out["status"] != "complete":
            if stopped_early:
                out["warnings"].append(stopped_early[1])
            hard = (last or {}).get("diagnosis", {}).get("errors_hard", 0)
            if pdf_exists and not out["convergence"].get("converged"):
                out["status"] = "partial"
                out["warnings"].append(
                    "a PDF exists but the build did not reach a stable state"
                    + (" (%d hard error(s) remain)" % hard if hard else ""))
            elif not pdf_exists:
                out["status"] = "failed"
                out["warnings"].append("no PDF was produced")
            else:
                out["status"] = "partial"
        if out["status"] == "failed" and last:
            out["warnings"].append("last round exited with code %s" % last["returncode"])
        out["uncertainty"].append(
            "later errors in the same log may be cascade; only compile_evidence.first_error is a root cause")

        for role, path in (("pdf", pdf_path), ("aux", aux_path), ("bbl", bbl_path), ("log", log_path)):
            if os.path.isfile(path):
                out["artifacts"].append({
                    "role": role,
                    "path": os.path.relpath(path, root).replace("\\", "/"),
                    "bytes": os.path.getsize(path),
                    "sha256": sha256(path),
                })
        log_text = read_text(log_path) if os.path.isfile(log_path) else ""
        out["packages"] = collect_packages(text, log_text)
        out["fonts"] = collect_fonts(text, log_text)
        out["total_seconds"] = round(time.time() - self.started, 3)
        if out["status"] == "complete" and not any(a["role"] == "pdf" for a in out["artifacts"]):
            out["status"] = "failed"
            out["warnings"].append("convergence reported but no PDF artifact exists")
        out["first_log_diagnosis"] = self.diagnose(log_path)
        return out

    # ---------- helpers ----------
    def static_summary(self, main=None):
        try:
            res = lintmod.Linter(self.root).run()
        except Exception as exc:  # pragma: no cover - defensive
            return {"ok": False, "error": str(exc)}
        top = [i for i in res["issues"] if i["severity"] == "error"][:8]
        return {"ok": True, "errors": res["summary"]["errors"],
                "warnings": res["summary"]["warnings"], "infos": res["summary"]["infos"],
                "top_errors": top}

    def plan_commands(self, engine, bib, target, use_latexmk):
        job_arg = target[:-4] if target.lower().endswith(".tex") else target
        if use_latexmk:
            flag = ENGINE_FLAG.get(engine, "-pdf")
            return [["latexmk", flag, "-interaction=nonstopmode", "-file-line-error", target]]
        seq = [[engine, "-interaction=nonstopmode", "-file-line-error", target]]
        if bib in ("bibtex", "biber"):
            seq.append([bib, job_arg])
        seq.append([engine, "-interaction=nonstopmode", "-file-line-error", target])
        seq.append([engine, "-interaction=nonstopmode", "-file-line-error", target])
        return seq

    def round_command(self, runner, engine, target):
        if runner == "latexmk":
            flag = ENGINE_FLAG.get(engine, "-pdf")
            return ["latexmk", flag, "-interaction=nonstopmode", "-file-line-error", target]
        return [engine, "-interaction=nonstopmode", "-file-line-error", target]

    def exec_round(self, cmd, cwd, rnd, log_path, pdf_path=None, kind="engine"):
        timeout = max(5, min(self.remaining() - 5, 300))
        t0 = time.time()
        timed_out = False
        stdout = ""
        try:
            proc = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=timeout)
            stdout = (proc.stdout or b"").decode("utf-8", errors="replace")
            stderr = (proc.stderr or b"").decode("utf-8", errors="replace")
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            rc = None
            stderr = ""
        secs = round(time.time() - t0, 3)
        diag = self.diagnose(log_path)
        return {
            "round": rnd,
            "kind": kind,
            "command": " ".join(cmd),
            "returncode": rc,
            "seconds": secs,
            "timed_out": timed_out,
            "log": os.path.relpath(log_path, cwd).replace("\\", "/") if os.path.exists(log_path) else None,
            "log_sha256": sha256(log_path),
            "pdf_exists": os.path.isfile(pdf_path) if pdf_path else None,
            "rerun_required": diag.get("rerun_required"),
            "diagnosis": diag,
            "stdout_tail": tail((stdout + "\n" + stderr).strip(), 300) if (stdout or stderr) else "",
        }

    def diagnose(self, log_path):
        if not os.path.isfile(log_path):
            return {"errors_hard": 0, "errors_cascaded": 0, "warnings": 0,
                    "rerun_required": False, "undefined_refs": [], "undefined_cites": [],
                    "first_error": None, "first_error_class": None, "present": False}
        try:
            p = logmod.parse(log_path)
        except Exception as exc:  # pragma: no cover
            return {"errors_hard": 0, "errors_cascaded": 0, "warnings": 0,
                    "rerun_required": False, "undefined_refs": [], "undefined_cites": [],
                    "first_error": None, "first_error_class": None, "present": True,
                    "parse_error": str(exc)}
        s = p["summary"]
        fe = p["first_error"]
        return {
            "present": True,
            "errors_hard": s["errors_hard"],
            "errors_cascaded": s["errors_cascaded"],
            "warnings": s["warnings_total"],
            "rerun_required": p["rerun_required"],
            "undefined_refs": s["undefined_refs"],
            "undefined_cites": s["undefined_cites"],
            "first_error": {"class": fe["class"], "file": fe["file"], "line": fe["line"],
                            "message": fe["message"]} if fe else None,
            "first_error_class": s["first_class"],
        }

    def judge(self, rec, prev_aux, prev_bbl, rnd, bib, text):
        d = rec["diagnosis"]
        criteria = {
            "returncode_zero": rec["returncode"] == 0,
            "pdf_present": bool(rec.get("pdf_exists")),
            "no_rerun_request": not d.get("rerun_required"),
            "no_undefined_refs": not d.get("undefined_refs"),
            "no_undefined_cites": not d.get("undefined_cites"),
            "no_hard_errors": d.get("errors_hard", 0) == 0,
            "aux_stable": prev_aux is not None and prev_aux == rec.get("aux_sha256"),
            "bbl_stable": True if bib == "none" else (prev_bbl is not None and prev_bbl == rec.get("bbl_sha256")),
        }
        reasons = []
        has_xref = bool(re.search(r"\\(ref|eqref|cref|autoref|cite|citep|citet|parencite)\b", text))
        if rnd == 1 and not has_xref and criteria["returncode_zero"] and criteria["pdf_present"] \
                and criteria["no_rerun_request"] and criteria["no_hard_errors"]:
            reasons.append("single-pass document: no cross-references, so .aux stability adds no information")
            criteria["aux_stable"] = True
            return True, reasons, criteria
        blocking = [k for k in ("returncode_zero", "pdf_present", "no_hard_errors",
                                "no_rerun_request", "no_undefined_refs", "no_undefined_cites",
                                "aux_stable", "bbl_stable") if not criteria[k]]
        if blocking:
            reasons.append("not stable yet: " + ", ".join(blocking))
            if rnd == 1 and not criteria["aux_stable"]:
                reasons.append("first pass: no previous .aux to compare against")
            return False, reasons, criteria
        reasons.append("exit code 0, PDF present, no rerun request, no undefined references, .aux/.bbl unchanged")
        return True, reasons, criteria


def main(argv=None):
    ap = argparse.ArgumentParser(description="Compile a LaTeX project and record round-level evidence.")
    ap.add_argument("--root", default=".", help="project root")
    ap.add_argument("--main", default=None, help="explicit main .tex (relative to --root)")
    ap.add_argument("--out", default=None, help="write build.json here")
    ap.add_argument("--dry-run", action="store_true", help="resolve engine and commands, execute nothing")
    ap.add_argument("--no-latexmk", action="store_true", help="force the manual multi-pass sequence")
    ap.add_argument("--max-rounds", type=int, default=4, help="maximum engine rounds (default 4)")
    ap.add_argument("--deadline", type=float, default=900.0, help="wall-clock budget in seconds (default 900)")
    args = ap.parse_args(argv)
    if not os.path.isdir(args.root):
        sys.stderr.write("build: root not found: %s\n" % args.root)
        return 2
    payload = Builder(args).run()
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.out:
        d = os.path.dirname(os.path.abspath(args.out))
        if d and not os.path.isdir(d):
            os.makedirs(d)
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        sys.stderr.write("build: status=%s runner=%s rounds=%d in %.1fs -> %s\n"
                         % (payload["status"], payload["runner"], len(payload["rounds"]),
                            payload["total_seconds"], args.out))
    else:
        print(text)
    return 0 if payload["status"] in ("complete", "dry_run", "partial", "missing_runtime") else 1


if __name__ == "__main__":
    sys.exit(main())
