#!/usr/bin/env python3
"""Merge compile-log findings and static-lint findings into an ordered repair plan.

Ordering: blocking (cannot produce a PDF) -> convergence (references, citations,
rerun) -> cosmetic (box warnings). Every item carries a root cause, a *minimal*
edit description (never applied here), a risk assessment including blast
radius, and a verification command.

The policy block is enforced, not decorative:
  * an item that would need a new package is flagged needs_human
  * a citation key with no close match is flagged needs_human
  * --guard OLD NEW fails when an edit deletes content, citations, refs,
    figures, tables or equations

Usage:
    python3 scripts/fixplan.py --lint lint.json --log main.log.json --out fixplan.json
    python3 scripts/fixplan.py --lint lint.json --guard before.tex after.tex
"""

import argparse
import difflib
import json
import os
import re
import sys

STAGE_RANK = {"blocking": 0, "convergence": 1, "cosmetic": 2}

POLICY = {
    "forbidden": [
        "Deleting body text, figures, tables or citations so that the build passes.",
        "Switching document class or engine to dodge a single error.",
        "Loading a package that has not been confirmed available in the target TeX distribution.",
        "Replacing a missing asset with a placeholder, or an unresolved reference with plain text.",
        "Editing a number, symbol or claim just to silence a warning.",
    ],
    "requires_human": [
        "any edit that changes a quantity, a claim, a symbol's meaning or an attribution",
        "adding a bibliography entry that was not in the supplied material",
        "changing required front matter of the template",
    ],
    "verify_protocol": (
        "Recompile from a clean state (remove .aux/.bbl/.toc/.out), then require: exit code 0, "
        "PDF present, no rerun request, no undefined reference/citation, and unchanged .aux/.bbl "
        "between the last two rounds."
    ),
}

VERIFY = {
    "blocking": "python3 scripts/build.py --root <project> --out build.json --max-rounds 3 && "
                "python3 scripts/logparse.py --log <project>/main.log --strict",
    "convergence": "python3 scripts/build.py --root <project> --out build.json --max-rounds 3 && "
                   "python3 scripts/logparse.py --log <project>/main.log",
    "cosmetic": "python3 scripts/build.py --root <project> --out build.json --max-rounds 2 && "
                "python3 scripts/logparse.py --log <project>/main.log",
}

LOG_RULES = {
    "undefined-control-sequence": dict(
        stage="blocking",
        root="the macro name is unknown: usually a typo, or a macro whose package is not loaded",
        edit="compare the token against neighbouring commands; if it belongs to a package, load that package in the preamble",
        risk="medium",
        risk_note="a preamble change applies to every file, so a full rebuild is required, not a single pass",
        needs_human=False,
    ),
    "missing-math-shift": dict(
        stage="blocking",
        root="a math delimiter is missing or extra, so TeX switched mode mid-paragraph",
        edit="close the open $ (or escape a literal dollar as \\$); keep the surrounding words unchanged",
        risk="low",
        risk_note="touches one line of prose only",
        needs_human=False,
    ),
    "missing-brace": dict(
        stage="blocking",
        root="brace group is unbalanced, typically reported at the point TeX noticed rather than where the brace is missing",
        edit="balance the group containing the reported line; do not add a brace at the error line blindly",
        risk="medium",
        risk_note="a stray brace shifts the scope of every following command",
        needs_human=False,
    ),
    "runaway-argument": dict(
        stage="blocking",
        root="a command consumed the rest of the paragraph because its argument never closed",
        edit="find the command whose argument is unterminated and close it; the reported line is where the scan stopped",
        risk="medium",
        risk_note="the real defect is usually one command earlier",
        needs_human=False,
    ),
    "alignment": dict(
        stage="blocking",
        root="a row carries more & than the column specification allows",
        edit="drop the extra &, or merge the cells with \\multicolumn{n}{...}{...} when the content really spans columns",
        risk="low",
        risk_note="numeric cells must keep their alignment; do not delete a value to make the count fit",
        needs_human=False,
    ),
    "env-mismatch": dict(
        stage="blocking",
        root="an environment is closed by a different environment name",
        edit="restore the matching \\end{...}; if two blocks were merged, split them back",
        risk="medium",
        risk_note="affects every line inside the environment",
        needs_human=False,
    ),
    "missing-file": dict(
        stage="blocking",
        root="a referenced file (.tex, .bib, .sty, or a graphic) is not on disk at the recorded path",
        edit="restore the asset at the referenced path, or correct the path; keep the reference itself",
        risk="low",
        risk_note="never delete the \\includegraphics or \\input to silence this",
        needs_human=False,
    ),
    "missing-package": dict(
        stage="blocking",
        root="the .sty/.cls is absent from the installed TeX distribution",
        edit="confirm the package exists in the target distribution, install it, or replace the feature with an available one",
        risk="high",
        risk_note="installing packages changes the runtime; record the version in the build fingerprint",
        needs_human=True,
    ),
    "font-missing": dict(
        stage="cosmetic",
        root="the requested font shape is undefined, so TeX substituted another one",
        edit="declare the font family explicitly, or switch to the engine that ships the font",
        risk="medium",
        risk_note="font substitution changes metrics and therefore line breaks",
        needs_human=False,
    ),
    "capacity": dict(
        stage="blocking",
        root="TeX ran out of an internal resource, usually caused by runaway recursion or deep nesting",
        edit="locate the recursive macro or the over-deep group and simplify it; raising save size is a last resort",
        risk="high",
        risk_note="the reported limit is a symptom, not the cause",
        needs_human=True,
    ),
    "math-syntax": dict(
        stage="blocking",
        root="malformed math: double subscript/superscript, missing number, or a bad environment delimiter",
        edit="fix the token order (x_{i}^{2}); do not change the formula's meaning",
        risk="low",
        risk_note="check the rendered formula against the source intent afterwards",
        needs_human=False,
    ),
    "package-error": dict(
        stage="blocking",
        root="a package rejected its arguments or the document state it was loaded in",
        edit="read the package name and the quoted condition; adjust the option or the load order rather than removing the package",
        risk="high",
        risk_note="package options interact; change one at a time",
        needs_human=True,
    ),
    "paragraph": dict(
        stage="blocking",
        root="a structural command (\\item, \\\\) sits where the surrounding environment cannot accept it",
        edit="move the command inside its list/paragraph context, or remove the stray line break",
        risk="low",
        risk_note="",
        needs_human=False,
    ),
    "undefined-reference": dict(
        stage="convergence",
        root="a \\ref target has no matching \\label in this build",
        edit="add the missing \\label at the intended target, or correct the key; then rebuild twice",
        risk="low",
        risk_note="deleting the \\ref hides a real cross-reference gap",
        needs_human=False,
    ),
    "undefined-citation": dict(
        stage="convergence",
        root="a citation key has no entry in any supplied .bib file",
        edit="correct the key to an existing entry, or add the entry if the source material provides its metadata",
        risk="medium",
        risk_note="inventing a reference is forbidden; a close-match suggestion still needs a human decision",
        needs_human=False,
    ),
    "multiply-defined-label": dict(
        stage="convergence",
        root="two \\label commands share one key, so every \\ref resolves to the last one",
        edit="rename one label and update its \\ref sites",
        risk="medium",
        risk_note="renaming a label silently breaks any \\ref you miss",
        needs_human=False,
    ),
    "overfull": dict(
        stage="cosmetic",
        root="a line or alignment exceeds the text block by the stated amount",
        edit="rephrase the sentence, shorten the cell, or widen the column with p{}/tabularx; keep values intact",
        risk="low",
        risk_note="do not wrap a table in \\resizebox to hide overflow",
        needs_human=False,
    ),
    "underfull": dict(
        stage="cosmetic",
        root="a line is stretched because the paragraph has too few break points",
        edit="rephrase or allow hyphenation; no content change is required",
        risk="low",
        risk_note="",
        needs_human=False,
    ),
    "missing-character": dict(
        stage="cosmetic",
        root="the current font encoding has no glyph for this character",
        edit="load T1 fontenc, or switch to XeLaTeX/LuaLaTeX with a Unicode font; keep the character",
        risk="medium",
        risk_note="replacing the character with ASCII changes the text",
        needs_human=False,
    ),
    "bib-field-missing": dict(
        stage="convergence",
        root="a bibliography entry lacks a field the style needs",
        edit="add the field from the supplied source metadata, or change the style if the field does not exist",
        risk="medium",
        risk_note="do not invent a year, DOI or page range",
        needs_human=False,
    ),
    "bib-style-unsupported": dict(
        stage="cosmetic",
        root="the .bst style does not know this entry type",
        edit="map the entry to a supported type (@misc) without changing its metadata",
        risk="low",
        risk_note="",
        needs_human=False,
    ),
}

LINT_RULES = {
    "BRACE-UNCLOSED": ("blocking", "an opening brace never closes",
                       "close the group; verify the closing brace lands before the next \\section",
                       "medium", "scope of every following command shifts"),
    "BRACE-EXTRA": ("blocking", "a closing brace has no opener",
                    "remove or relocate the stray brace", "low", ""),
    "ENV-UNCLOSED": ("blocking", "an environment is opened and never ended",
                     "add \\end{...} at the intended end of the block; do not delete the block",
                     "medium", "everything after the missing \\end is swallowed"),
    "ENV-END-MISMATCH": ("blocking", "an \\end has no matching \\begin",
                         "delete the stray \\end or restore the missing \\begin",
                         "low", ""),
    "ENV-MISMATCH": ("blocking", "an environment is closed by a different name",
                     "restore the correct \\end{...} order", "medium", "content between the tags is affected"),
    "MATH-DOLLAR-ODD": ("blocking", "odd number of $ delimiters in the file",
                        "find the unpaired $; prefer \\( \\) so intent is explicit",
                        "low", ""),
    "MATH-DISPLAY-ODD": ("blocking", "\\[ and \\] counts differ",
                         "pair the display math delimiters", "low", ""),
    "MATH-INLINE-ODD": ("blocking", "\\( and \\) counts differ",
                        "pair the inline math delimiters", "low", ""),
    "MATH-ALIGN-COLS": ("cosmetic", "rows of one align block use different & counts",
                        "give every row the same alignment structure", "low", "a missing & shifts a whole column"),
    "REF-UNDEF": ("convergence", "\\ref points at a key that no \\label defines",
                  "add the \\label at the intended target or correct the key; never delete the \\ref",
                  "low", ""),
    "LBL-DUP": ("convergence", "the same \\label key is defined twice",
                "rename one label and update every \\ref to it", "medium", "all \\ref sites of the key are affected"),
    "LBL-OUTSIDE-NUMBERED": ("cosmetic", "the label is outside any numbered environment",
                             "move the \\label after \\caption or into the numbered environment",
                             "low", ""),
    "CITE-UNDEF": ("convergence", "citation key absent from every .bib file",
                   "fix the key or add the entry from supplied metadata", "medium",
                   "a wrong key can silently attach a claim to the wrong paper"),
    "CITE-EMPTY": ("convergence", "\\cite{} has no key",
                   "fill in the key or remove the command", "low", ""),
    "BIB-FILE-MISSING": ("blocking", "the bibliography file named in the source does not exist",
                         "restore the .bib at the referenced path or correct the path",
                         "low", "removing \\bibliography drops the whole reference list"),
    "TAB-COLCOUNT": ("blocking", "a table row has more cells than the column spec",
                     "drop the extra & or use \\multicolumn for a genuine span",
                     "low", "deleting a cell deletes data"),
    "TAB-COLCOUNT-LOW": ("cosmetic", "a table row has fewer cells than the spec",
                         "check for a lost & between cells", "low", ""),
    "TAB-SPEC": ("blocking", "the column specification cannot be parsed",
                 "rewrite the spec with l/c/r/p{}/X characters", "low", ""),
    "TAB-WIDTH-RISK": ("cosmetic", "a wide table has no fixed-width or resize strategy",
                       "introduce p{}/tabularx X columns or reduce the font, not \\resizebox",
                       "low", "column widths change where lines break"),
    "PKG-MISSING-GRAPHICX": ("blocking", "graphicx is used but never loaded",
                             "add \\usepackage{graphicx} after confirming it is in the distribution",
                             "high", "preamble change affects all files", True),
    "PKG-MISSING-BOOKTABS": ("blocking", "booktabs rules used without the package",
                             "add \\usepackage{booktabs} after confirming availability",
                             "high", "preamble change affects all files", True),
    "PKG-DUP": ("cosmetic", "the same package is loaded twice",
                "drop the later load, keeping the options that matter", "low", ""),
    "PKG-HYPERREF-ORDER": ("cosmetic", "hyperref is loaded before packages that expect to follow it",
                           "move \\usepackage{hyperref} to the end of the preamble",
                           "medium", "load order affects link targets document-wide"),
    "INPUT-MISSING": ("blocking", "an \\input/\\include target does not exist",
                      "restore the child file or correct the path; a missing child removes a whole section",
                      "low", "the PDF silently loses content instead of failing loudly"),
    "FIG-MISSING": ("blocking", "the referenced graphic file is absent",
                    "restore the asset or correct the path; do not remove the figure",
                    "low", "removing the figure changes the paper's evidence"),
    "TPL-MISSING": ("blocking", "a template-required field is absent",
                    "add the field using the template's own skeleton", "medium",
                    "front matter affects the title page and metadata"),
    "ENC-NON-UTF8": ("blocking", "the file is not valid UTF-8",
                     "re-save as UTF-8 without changing characters", "low", ""),
    "ENC-BOM": ("cosmetic", "the file starts with a UTF-8 BOM",
                "strip the BOM", "low", ""),
    "ENC-CJK-NOSUPPORT": ("blocking", "CJK text without a CJK-capable class or package",
                          "load ctex (pdfLaTeX) or xeCJK+fontspec (XeLaTeX)",
                          "high", "engine choice affects the whole build", True),
    "DOC-NO-BEGIN": ("blocking", "no \\begin{document} in the main file",
                     "add the body environment or compile the real main file", "low", ""),
    "DOC-NO-END": ("blocking", "no \\end{document} in the main file",
                   "terminate the document; trailing material is otherwise dropped", "low", ""),
}

FAMILY = {
    "REF-UNDEF": "ref", "undefined-reference": "ref",
    "CITE-UNDEF": "cite", "undefined-citation": "cite", "CITE-EMPTY": "cite",
    "LBL-DUP": "label", "multiply-defined-label": "label", "LBL-UNUSED": "label",
}

SEV_TO_STAGE = {"error": "blocking", "warning": "cosmetic", "info": "info"}


MATH_FAMILY = {"math-dollar-odd", "math-display-odd", "math-inline-odd",
               "missing-math-shift", "math-syntax"}


def load_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def violation_msg(code, key):
    return "%s (key '%s')" % (code, key) if key else code


class Planner(object):
    def __init__(self, lint=None, logs=None, build=None):
        self.lint = lint or {}
        self.logs = logs or []
        self.build = build or {}
        self.items = {}
        self.suppressed = []
        self.bib_keys = self.lint.get("bib_keys", [])
        self.ref_sites = {}
        for key, f, line in self.lint.get("refs_used", []):
            self.ref_sites.setdefault(key, []).append("%s:%d" % (f, line))

    # ---------- ingestion ----------
    def add_item(self, cls, code, file, line, message, rule, evidence, key=None, extra_hint=None):
        stage = rule["stage"]
        fam = FAMILY.get(code) or FAMILY.get(cls)
        if fam and key:
            mk = ("sym", fam, key)
        elif line:
            mk = ("loc", file or "?", line, fam or cls)
        else:
            mk = ("loc", file or "?", 0, fam or cls)
        if mk in self.items:
            it = self.items[mk]
            if code not in it["codes"]:
                it["codes"].append(code)
            if evidence not in it["evidence"]:
                it["evidence"].append(evidence)
            return it
        edit = rule["edit"]
        needs_human = rule.get("needs_human", False)
        if extra_hint:
            edit = edit + " " + extra_hint
            needs_human = needs_human or bool(extra_hint)
        it = {
            "id": None,
            "stage": stage,
            "class": cls,
            "codes": [code],
            "location": "%s:%d" % (file or "?", line or 0),
            "file": file or "?",
            "line": int(line or 0),
            "message": message,
            "root_cause": rule["root"],
            "minimal_edit": edit,
            "risk": rule["risk"],
            "risk_note": rule.get("risk_note", ""),
            "verify": VERIFY[stage],
            "needs_human": needs_human,
            "evidence": [evidence],
            "constraints": [],
            "blast_radius": self.blast_radius(cls, code, file, key),
            "_key": key,
        }
        if rule["risk"] == "high":
            it["constraints"].append("record the exact package/font version in build.json before and after")
        if "delete" in rule["edit"].lower() or "remove" in rule["edit"].lower():
            it["constraints"].append("only delete the stray syntax token, never content")
        self.items[mk] = it
        return it

    def blast_radius(self, cls, code, file, key):
        if key and (FAMILY.get(code) in ("label", "ref")):
            sites = self.ref_sites.get(key, [])
            files = sorted({s.split(":")[0] for s in sites})
            return {"symbol": key, "reference_sites": sites,
                    "files": files or [file or "?"],
                    "note": "%d reference site(s) resolve through this key" % len(sites)}
        if code.startswith("PKG-") or code.startswith("ENC-"):
            files = self.lint.get("files_scanned", []) or [file or "?"]
            return {"symbol": None, "reference_sites": [], "files": files,
                    "note": "preamble/engine change: every file is affected"}
        return {"symbol": None, "reference_sites": [], "files": [file or "?"],
                "note": "local to this location"}

    def ingest_lint(self):
        for issue in self.lint.get("issues", []):
            code = issue["code"]
            rule_tuple = LINT_RULES.get(code)
            if not rule_tuple:
                continue
            if issue["severity"] == "info":
                self.suppressed.append({
                    "id": code, "location": "%s:%d" % (issue["file"], issue["line"]),
                    "reason": "informational: no compile or correctness impact",
                    "message": issue["message"],
                })
                continue
            stage, root, edit, risk, risk_note = rule_tuple[:5]
            needs_human = rule_tuple[5] if len(rule_tuple) > 5 else False
            rule = dict(stage=stage, root=root, edit=edit, risk=risk,
                        risk_note=risk_note, needs_human=needs_human)
            extra = None
            if code == "CITE-UNDEF" and issue.get("key"):
                close = difflib.get_close_matches(issue["key"], self.bib_keys, n=3, cutoff=0.75)
                if close:
                    extra = "closest existing keys: %s; confirm the intended reference before changing the key" % ", ".join(close)
                    rule["needs_human"] = True
                else:
                    extra = "no close key exists; the entry must come from the supplied material, so a human decides"
                    rule["needs_human"] = True
            self.add_item(code.lower(), code, issue["file"], issue["line"],
                          issue["message"], rule, "lint:%s" % code,
                          key=issue.get("key"), extra_hint=extra)

    def ingest_logs(self):
        for log in self.logs:
            name = log.get("source_file", "log")
            for err in log.get("errors", []):
                if err.get("cascaded"):
                    self.suppressed.append({
                        "id": err.get("id"), "location": "%s:%d" % (err["file"], err["line"]),
                        "reason": "cascade of %s: %s" % (err.get("caused_by"), err.get("cascade_reason")),
                        "message": err["message"],
                    })
                    continue
                rule = LOG_RULES.get(err["class"])
                if not rule:
                    rule = dict(stage="blocking", root="unclassified TeX error in class %s" % err["class"],
                                edit="read the raw log context; classify before editing",
                                risk="high", risk_note="unclassified errors should not be patched blindly",
                                needs_human=True)
                self.add_item(err["class"], err["class"], err["file"], err["line"],
                              err["message"], rule, "%s:%s" % (name, err.get("id")),
                              key=err.get("key"))
            for warn in log.get("warnings", []):
                if warn["class"] in ("rerun", "undefined-reference-group", "package-warning"):
                    continue
                rule = LOG_RULES.get(warn["class"])
                if not rule:
                    continue
                extra = None
                if warn["class"] == "undefined-citation" and warn.get("key"):
                    close = difflib.get_close_matches(warn["key"], self.bib_keys, n=3, cutoff=0.75)
                    if close:
                        extra = "closest existing keys: %s; confirm before editing" % ", ".join(close)
                self.add_item(warn["class"], warn["class"], warn["file"], warn["line"],
                              warn["message"], rule, "%s:warn" % name,
                              key=warn.get("key"), extra_hint=extra)

    # ---------- output ----------
    def consolidate(self, items):
        """Collapse the same defect reported by both tools at different coordinates."""
        by_id = {id(it): it for it in items}
        merged_away = set()

        def absorb(keep, drop, note):
            keep["evidence"].extend(drop["evidence"])
            keep["codes"].extend(c for c in drop["codes"] if c not in keep["codes"])
            keep.setdefault("also_reported_at", []).append(drop["location"])
            keep["risk_note"] = (keep["risk_note"] + " " + note).strip()
            merged_away.add(id(drop))

        figs = [it for it in items if it["class"] == "fig-missing"]
        for fig in figs:
            m = re.search(r"'([^']+)'", fig["message"])
            if not m:
                continue
            stem = os.path.basename(m.group(1)).split(".")[0]
            for other in items:
                if id(other) in merged_away or other["class"] != "missing-file":
                    continue
                if stem.lower() in other["message"].lower():
                    absorb(fig, other, "The compile log reports the same missing asset after \\input expansion (%s)." % other["location"])

        by_file = {}
        for it in items:
            if id(it) in merged_away:
                continue
            if it["class"] in MATH_FAMILY:
                by_file.setdefault(it["file"], []).append(it)
        for file, group in by_file.items():
            if len(group) != 2:
                continue
            a, b = group
            if a["stage"] != b["stage"]:
                continue
            sources = {e.split(":")[0] for it in group for e in it["evidence"]}
            if len(sources) < 2:
                continue
            keep, drop = (a, b) if a["line"] <= b["line"] else (b, a)
            absorb(keep, drop, "One unbalanced math delimiter produces both a static and a compile-time report.")
        return [it for it in items if id(it) not in merged_away]

    def plan(self):
        self.ingest_lint()
        self.ingest_logs()
        ordered = self.consolidate(list(self.items.values()))
        ordered.sort(key=lambda it: (STAGE_RANK[it["stage"]], it["file"], it["line"], it["class"]))
        for idx, it in enumerate(ordered, 1):
            it["id"] = "FIX-%03d" % idx
            del it["_key"]
        stages = {"blocking": [], "convergence": [], "cosmetic": []}
        for it in ordered:
            stages[it["stage"]].append(it["id"])
        rerun = any(l.get("rerun_required") for l in self.logs)
        self.suppressed.sort(key=lambda s: (s["location"], s["id"] or ""))
        return {
            "tool": "fixplan",
            "version": "1.0",
            "policy": POLICY,
            "stages": stages,
            "plan": ordered,
            "suppressed": self.suppressed,
            "convergence_note": {
                "rerun_required": rerun,
                "action": ("rebuild until .aux/.bbl stop changing; a rerun request is not an edit target"
                           if rerun else "no rerun request in the supplied logs"),
            },
            "build_status": (self.build or {}).get("status"),
            "summary": {
                "total": len(ordered),
                "blocking": len(stages["blocking"]),
                "convergence": len(stages["convergence"]),
                "cosmetic": len(stages["cosmetic"]),
                "needs_human": sum(1 for it in ordered if it["needs_human"]),
                "suppressed": len(self.suppressed),
            },
        }


# ---------- deletion guard ----------
WORD_RE = re.compile(r"[A-Za-z]{2,}|[\u4e00-\u9fff]")


def metrics(text):
    text_nc = re.sub(r"(?<!\\)%.*", "", text)
    cite_keys = set()
    for m in re.finditer(r"\\(?:cite|citep|citet|parencite|textcite|autocite)\*?(?:\[[^\]]*\]){0,2}\{([^}]*)\}", text_nc):
        for k in m.group(1).split(","):
            if k.strip() and k.strip() != "*":
                cite_keys.add(k.strip())
    return {
        "words": len(WORD_RE.findall(text_nc)),
        "cite_keys": len(cite_keys),
        "refs": len(re.findall(r"\\(?:ref|eqref|cref|Cref|autoref|pageref)\*?\{", text_nc)),
        "figures": len(re.findall(r"\\begin\{figure\*?\}", text_nc)),
        "tables": len(re.findall(r"\\begin\{table\*?\}", text_nc)),
        "equations": len(re.findall(r"\\begin\{(?:equation|align|gather|multline)\*?\}", text_nc)),
        "labels": len(re.findall(r"\\label\{", text_nc)),
    }


HARD_METRICS = ("cite_keys", "refs", "figures", "tables", "equations", "labels")


def guard(old_path, new_path):
    with open(old_path, "r", encoding="utf-8", errors="replace") as fh:
        old_text = fh.read()
    with open(new_path, "r", encoding="utf-8", errors="replace") as fh:
        new_text = fh.read()
    before, after = metrics(old_text), metrics(new_text)
    violations = []
    for name in HARD_METRICS:
        if after[name] < before[name]:
            violations.append({
                "metric": name, "before": before[name], "after": after[name], "severity": "blocker",
                "message": "%s dropped from %d to %d: content was removed to make the build pass"
                           % (name, before[name], after[name]),
            })
    if before["words"] and after["words"] < before["words"] * 0.9:
        violations.append({
            "metric": "words", "before": before["words"], "after": after["words"], "severity": "warning",
            "message": "body text shrank by more than 10%; confirm the removal was intentional",
        })
    return {"old": old_path, "new": new_path, "before": before, "after": after,
            "violations": violations, "ok": not any(v["severity"] == "blocker" for v in violations)}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Ordered LaTeX repair plan from logs + lint.")
    ap.add_argument("--lint", default=None, help="lint.json")
    ap.add_argument("--log", action="append", default=[], help="logparse JSON (repeatable)")
    ap.add_argument("--build", default=None, help="build.json")
    ap.add_argument("--guard", nargs=2, action="append", metavar=("OLD", "NEW"),
                    help="compare two revisions and fail if content was deleted")
    ap.add_argument("--out", default=None, help="write fixplan.json here")
    args = ap.parse_args(argv)
    lint = load_json(args.lint) if args.lint and os.path.isfile(args.lint) else {}
    logs = [load_json(p) for p in args.log if os.path.isfile(p)]
    build = load_json(args.build) if args.build and os.path.isfile(args.build) else {}
    if not lint and not logs:
        sys.stderr.write("fixplan: give at least --lint or --log\n")
        return 2
    payload = Planner(lint, logs, build).plan()
    if args.guard:
        payload["guard"] = [guard(o, n) for o, n in args.guard]
        payload["guard_ok"] = all(g["ok"] for g in payload["guard"])
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.out:
        d = os.path.dirname(os.path.abspath(args.out))
        if d and not os.path.isdir(d):
            os.makedirs(d)
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        s = payload["summary"]
        sys.stderr.write("fixplan: %d item(s) [%d blocking, %d convergence, %d cosmetic], %d needs_human -> %s\n"
                         % (s["total"], s["blocking"], s["convergence"], s["cosmetic"],
                            s["needs_human"], args.out))
    else:
        print(text)
    if args.guard and not payload.get("guard_ok", True):
        sys.stderr.write("fixplan: guard failed: an edit deleted content\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
