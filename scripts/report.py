#!/usr/bin/env python3
"""Assemble result.json without ever dropping an output_contract field.

Rules:
  * every key that exists in case.json's output_contract is copied verbatim
  * skill-owned keys (status, build, compile_evidence, ...) are added
  * if a skill-owned key collides with a contract key, the contract value wins
    and the skill value moves to "skill_fields" (never silently overwritten)
  * status is derived from build.json and is honest: no PDF means not complete

Usage:
    python3 scripts/report.py --case /input/case.json --build build.json \
        --lint lint.json --plan fixplan.json --out /app/output/result.json
"""

import argparse
import glob
import hashlib
import json
import os
import sys

SKILL_VERSION = "1.0"
OWNED_KEYS = [
    "case_id", "status", "build", "compile_evidence", "changes", "lint_summary",
    "sources", "uncertainty", "artifacts", "policy_compliance", "pending_fixes",
    "skill_version", "generated_by",
]


def sha256(path):
    if not path or not os.path.isfile(path):
        return None
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load(path):
    if not path or not os.path.isfile(path):
        return None
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def decide_status(build, lint, plan):
    b = (build or {}).get("status")
    if b == "complete":
        return "complete", "build.json reports a converged build with a PDF"
    if b == "missing_runtime":
        return "missing_runtime", "no TeX engine was available; only static evidence exists"
    if b == "failed":
        return "failed", "the build did not produce a PDF"
    if b in ("partial", "dry_run"):
        return "partial", "build stopped before convergence (status=%s)" % b
    if lint:
        return "partial", "static checks ran but no compilation was attempted"
    return "failed", "no build and no lint evidence was supplied"


def contract_map(case):
    if not isinstance(case, dict):
        return {}
    contract = case.get("output_contract")
    if isinstance(contract, dict):
        return dict(contract)
    if isinstance(contract, list):
        mapped = {}
        for item in contract:
            if isinstance(item, dict):
                for k, v in item.items():
                    mapped[k] = v
            elif isinstance(item, str):
                mapped[item] = ""
        return mapped
    return {}


def compile_evidence(build, plan, logs):
    if not build:
        return {
            "available": False,
            "reason": "no build.json was supplied; compile behaviour is unverified",
            "first_error": None,
        }
    rounds = build.get("rounds", []) or []
    engine_rounds = [r for r in rounds if r.get("kind") == "engine"]
    first = engine_rounds[0]["diagnosis"] if engine_rounds else {}
    last = engine_rounds[-1]["diagnosis"] if engine_rounds else {}
    conv = build.get("convergence", {}) or {}
    suppressed = sum(1 for s in (plan or {}).get("suppressed", [])
                     if "cascade" in (s.get("reason") or "").lower())
    ev = {
        "available": bool(engine_rounds),
        "first_error": first.get("first_error"),
        "errors_before": first.get("errors_hard", 0),
        "errors_after": last.get("errors_hard", 0),
        "cascaded_after": last.get("errors_cascaded", 0),
        "warnings_after": last.get("warnings", 0),
        "converged": bool(conv.get("converged")),
        "rounds_used": conv.get("rounds_used", len(engine_rounds)),
        "convergence_reasons": conv.get("reasons", []),
        "criteria": conv.get("criteria", {}),
        "rerun_required": bool(build.get("last_log_diagnosis", {}).get("rerun_required")
                               or (engine_rounds[-1].get("rerun_required") if engine_rounds else False)),
        "cascades_suppressed": suppressed,
        "engine": (build.get("engine") or {}).get("name"),
        "engine_version": (build.get("engine") or {}).get("version"),
        "commands": build.get("commands", []),
        "total_seconds": build.get("total_seconds"),
    }
    if not engine_rounds:
        ev["reason"] = ("no compilation round was executed (build status: %s)"
                        % build.get("status"))
    if logs:
        ev["log_evidence"] = [
            {"file": l.get("source_file"), "hard_errors": l["summary"]["errors_hard"],
             "cascaded": l["summary"]["errors_cascaded"], "rerun": l.get("rerun_required")}
            for l in logs if l
        ]
    return ev


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build result.json from build/lint/fixplan evidence.")
    ap.add_argument("--case", default=None, help="case.json from the platform")
    ap.add_argument("--build", default=None)
    ap.add_argument("--lint", default=None)
    ap.add_argument("--plan", default=None)
    ap.add_argument("--log", action="append", default=[], help="logparse JSON (repeatable)")
    ap.add_argument("--changes", default=None, help="JSON list of applied edits")
    ap.add_argument("--apply", default=None, help="apply.json from apply.py")
    ap.add_argument("--out", default=None, help="result.json path")
    ap.add_argument("--status", default="auto",
                    choices=["auto", "complete", "partial", "missing_runtime", "failed"])
    ap.add_argument("--outputs-dir", default=None,
                    help="directory whose files are listed as artifacts (e.g. /app/output)")
    args = ap.parse_args(argv)

    case = load(args.case) or {}
    contract = contract_map(case)
    build = load(args.build)
    lint = load(args.lint)
    plan = load(args.plan)
    logs = [l for l in (load(p) for p in args.log) if l]
    apply_js = load(args.apply) or {}
    changes = load(args.changes) or (apply_js.get("changes") or [])

    status, status_reason = decide_status(build, lint, plan)
    if args.status != "auto":
        status = args.status
        status_reason = "status forced by the caller"

    result = {}
    conflicts = {}
    for key, value in contract.items():
        result[key] = value

    skill_fields = {
        "case_id": case.get("case_id") or case.get("id") or contract.get("case_id") or "unknown",
        "status": status,
        "status_reason": status_reason,
        "build": build or {"available": False, "reason": "no build.json supplied"},
        "compile_evidence": compile_evidence(build, plan, logs),
        "changes": changes,
        "apply": {k: apply_js.get(k) for k in ("status", "guard", "verification")} if apply_js else {},
        "lint_summary": (lint or {}).get("summary") or {"available": False},
        "sources": [],
        "uncertainty": [],
        "artifacts": [],
        "policy_compliance": {
            "content_deletion_forbidden": True,
            "engine_switch_forbidden": True,
            "unverified_package_forbidden": True,
            "human_review_required_for_semantic_change": True,
            "guard_result": (plan or {}).get("guard"),
        },
        "pending_fixes": {
            "total": ((plan or {}).get("summary") or {}).get("total", 0),
            "needs_human": ((plan or {}).get("summary") or {}).get("needs_human", 0),
            "blocking": ((plan or {}).get("summary") or {}).get("blocking", 0),
            "first_items": [
                {"id": it["id"], "stage": it["stage"], "location": it["location"],
                 "root_cause": it["root_cause"], "needs_human": it["needs_human"]}
                for it in ((plan or {}).get("plan") or [])[:5]
            ],
        },
        "skill_version": SKILL_VERSION,
        "generated_by": "latex-build-repair",
    }
    for key, value in skill_fields.items():
        if key in contract:
            conflicts.setdefault(key, []).append("contract value kept; skill value stored under skill_fields")
            result.setdefault("skill_fields", {})[key] = value
        else:
            result[key] = value
    if conflicts:
        result["contract_conflicts"] = sorted(conflicts)
    result["contract_fields"] = sorted(contract)

    # evidence trail
    srcs = []
    for role, path in (("case", args.case), ("build", args.build), ("lint", args.lint),
                       ("fixplan", args.plan), ("changes", args.changes), ("apply", args.apply)):
        if path and os.path.isfile(path):
            srcs.append({"kind": role, "path": os.path.basename(path), "sha256": sha256(path)})
    for p in args.log:
        if p and os.path.isfile(p):
            srcs.append({"kind": "log", "path": os.path.basename(p), "sha256": sha256(p)})
    result["sources"] = srcs

    # uncertainty: merge what the producers already said
    unc = []
    if build:
        unc.extend(build.get("uncertainty", []) or [])
    if lint:
        for issue in lint.get("issues", []):
            if issue["severity"] == "error" and not build:
                unc.append("static error %s at %s:%d is unverified against a real compile"
                           % (issue["code"], issue["file"], issue["line"]))
                break
    if plan:
        humans = [it for it in plan.get("plan", []) if it.get("needs_human")]
        for it in humans[:5]:
            unc.append("%s needs a human decision: %s" % (it["id"], it["root_cause"]))
    if status == "missing_runtime":
        unc.append("page count, undefined references and box warnings cannot be measured without TeX")
    if not changes:
        unc.append("no source edit was applied by this run; pending_fixes lists what remains")
    result["uncertainty"] = list(dict.fromkeys(unc))[:20]

    # artifacts
    arts = []
    seen = set()
    if args.outputs_dir and os.path.isdir(args.outputs_dir):
        for path in sorted(glob.glob(os.path.join(args.outputs_dir, "**", "*"), recursive=True)):
            if not os.path.isfile(path) or os.path.basename(path) == "result.json":
                continue
            rel = os.path.relpath(path, args.outputs_dir).replace("\\", "/")
            arts.append({"path": rel, "bytes": os.path.getsize(path), "sha256": sha256(path)})
            seen.add(rel)
    if build:
        for art in build.get("artifacts", []):
            if art["path"] not in seen:
                arts.append({"path": art["path"], "bytes": art.get("bytes"),
                             "sha256": art.get("sha256"), "role": art.get("role")})
    result["artifacts"] = arts

    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        d = os.path.dirname(os.path.abspath(args.out))
        if d and not os.path.isdir(d):
            os.makedirs(d)
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        sys.stderr.write("report: status=%s, contract_fields=%d, artifacts=%d -> %s\n"
                         % (status, len(result["contract_fields"]), len(arts), args.out))
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
