#!/usr/bin/env python3
"""Parse LaTeX / BibTeX / Biber logs into structured JSON.

Key behaviour:
  * first_error is the first *hard* error, not merely the first line that
    starts with "!" (a broken .aux can emit one before the real cause).
  * cascade suppression marks errors that are consequences of an earlier one
    (Emergency stop, Fatal error, repeated line, .aux/.bbl fallout) so an agent
    does not chase noise item #7.
  * rerun_required + converged_hint give the build loop a stopping rule.

Usage:
    python3 scripts/logparse.py --log main.log --out log.json
    python3 scripts/logparse.py --log main.blg --kind auto --out blg.json
"""

import argparse
import hashlib
import json
import os
import re
import sys

CLASS_PATTERNS = [
    ("fatal", re.compile(r"^(Emergency stop|Fatal error occurred|job aborted|==> Fatal error)", re.I)),
    ("undefined-control-sequence", re.compile(r"Undefined control sequence", re.I)),
    ("missing-math-shift", re.compile(r"Missing \$ inserted", re.I)),
    ("missing-brace", re.compile(r"(Missing \} inserted|Missing \{ inserted|Extra \}|Too many \})", re.I)),
    ("runaway-argument", re.compile(r"Runaway argument", re.I)),
    ("alignment", re.compile(r"(Extra alignment tab|Misplaced \\noalign|Misplaced alignment tab)", re.I)),
    ("env-mismatch", re.compile(r"(ended by \\end|\\begin\{[^}]*\} on input line \d+ ended)", re.I)),
    ("missing-file", re.compile(r"(File `[^']*' not found|I can't find file|couldn't open database file|Cannot find .*\.bib)", re.I)),
    ("missing-package", re.compile(r"(Package .* Error: .*not found|File `[^']*\.sty' not found)", re.I)),
    ("font-missing", re.compile(r"(Font .* not found|Font shape .* undefined|Font T1/.* not available)", re.I)),
    ("capacity", re.compile(r"(TeX capacity exceeded|Capacity exceeded)", re.I)),
    ("math-syntax", re.compile(r"(Double subscript|Double superscript|Bad math environment delimiter|Missing number, treated as zero|Illegal unit of measure|Extra \$, or forgotten)", re.I)),
    ("package-error", re.compile(r"(LaTeX Error:|Package \S+ Error:|Class \S+ Error:)", re.I)),
    ("paragraph", re.compile(r"(There's no line here to end|Something's wrong--perhaps a missing \\item|Lonely \\item)", re.I)),
]

BIB_CLASSES = [
    ("missing-file", re.compile(r"(couldn't open database file|couldn't open style file|Cannot find .*\.bib|Cannot find '(bst|bib)' file)", re.I)),
    ("undefined-citation", re.compile(r"(didn't find a database entry|I didn't find a database entry)", re.I)),
    ("bib-field-missing", re.compile(r"(missing (a )?field|has an empty|isn't a field name|empty .* field)", re.I)),
    ("bib-style-unsupported", re.compile(r"(isn't style-file supported|entry type for .* isn't style)", re.I)),
    ("bib-syntax", re.compile(r"(---line \d+ of file|Illegal, another|expecting a `,')", re.I)),
]

WARN_PATTERNS = [
    ("undefined-reference", re.compile(r"Reference `([^']*)' on page \S+ undefined", re.I)),
    ("undefined-citation", re.compile(r"Citation `([^']*)' (?:on page \S+ )?undefined", re.I)),
    ("undefined-reference-group", re.compile(r"There were undefined references", re.I)),
    ("multiply-defined-label", re.compile(r"Label `([^']*)' multiply defined", re.I)),
    ("font-missing", re.compile(r"Font shape `?[^']*'? ?undefined|Font Warning", re.I)),
    ("rerun", re.compile(r"(Rerun to get|Label\(s\) may have changed|Please \(re\)run|Rerun LaTeX|rerunfilecheck)", re.I)),
    ("package-warning", re.compile(r"^(?:Package|Class) \S+ Warning:")),
]

RERUN_SIGNALS = [
    re.compile(r"Rerun to get", re.I),
    re.compile(r"Label\(s\) may have changed", re.I),
    re.compile(r"There were undefined references", re.I),
    re.compile(r"Please \(re\)run (LaTeX|Biber|BibTeX)", re.I),
    re.compile(r"Package rerunfilecheck Warning", re.I),
    re.compile(r"Rerun LaTeX", re.I),
]

FILE_LINE_RE = re.compile(
    r"^(?P<file>(?:[A-Za-z]:)?(?:\.{0,2}/)?[^\s:][^:\n]*?\.(?:tex|sty|cls|def|clo|ltx|cfg|fd))"
    r":(?P<line>\d+):\s*(?P<msg>.*)$")
FILE_LINE_BARE_RE = re.compile(
    r"^(?P<file>\.{0,2}/[^:\s]+):(?P<line>\d+):\s*(?P<msg>.*)$")

BANG_RE = re.compile(r"^!\s?(?P<msg>.*)$")
L_RE = re.compile(r"^l\.(?P<line>\d+)\s")
OVERFULL_RE = re.compile(
    r"(?P<kind>Overfull|Underfull) \\(?P<box>[hv])box \((?P<pt>[\d.]+)pt too (?:wide|high|short)\)"
    r"(?:.*?at lines? (?P<line>\d+))?", re.I)
MISSING_CHAR_RE = re.compile(r"Missing character: There is no (?P<what>.+?) in font", re.I)
BIB_LINE_RE = re.compile(r"---line (?P<line>\d+) of file (?P<file>\S+)", re.I)
BIB_WARN_RE = re.compile(r"^Warning--(?P<msg>.*)$")
BIBER_LEVEL_RE = re.compile(r"^(?P<level>INFO|WARN|ERROR)\s*-\s*(?P<msg>.*)$")

AUX_EXT = (".aux", ".bbl", ".toc", ".out", ".nav", ".snm", ".lof", ".lot", ".bcf", ".run.xml")


def read_log(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    return raw.decode("utf-8", errors="replace")


def rel(path, base):
    if not path:
        return ""
    p = path.replace("\\", "/")
    if os.path.isabs(p):
        try:
            return os.path.relpath(p, os.path.abspath(base) if base else os.getcwd()).replace("\\", "/")
        except ValueError:
            return os.path.basename(p)
    if p.startswith("./"):
        p = p[2:]
    return os.path.normpath(p).replace("\\", "/")


def classify(message, biblio=False):
    table = BIB_CLASSES if biblio else CLASS_PATTERNS
    for name, pat in table:
        if pat.search(message):
            return name
    if biblio:
        return "bibtex-other"
    if message.strip().startswith("!"):
        return "tex-other"
    return "tex-other"


def norm(msg):
    m = re.sub(r"\s+", " ", msg.strip().lower())
    m = re.sub(r"\d+", "#", m)
    return m[:80]


NOISE_PREFIXES = ("Overfull", "Underfull", "Missing character", "LaTeX Warning",
                  "LaTeX Font Warning", "Package ", "Class ", "!", "l.", "<", "(Font)",
                  "(rerunfilecheck)", "Type  H")

PATH_TOKEN_RE = re.compile(r"\((\.{0,2}/[^\s()]+|[A-Za-z]:/[^\s()]+|/[^\s()]+)")
CLOSER_LINE_RE = re.compile(r"^[\s\[\]\d,{}]*\)+\s*$")


def scan_file_stack(text):
    """Approximate the TeX file stack, line by line.

    TeX prose contains parentheses of its own ("Overfull \\hbox (12pt too
    wide)"), so a naive paren counter pops the stack at the wrong place. We
    only push on path-looking tokens and only pop on lines that consist of
    closers, and skip diagnostic lines entirely. File names come from
    -file-line-error when available; this stack is the fallback.
    """
    events = []
    stack = []
    pos = 0
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(NOISE_PREFIXES):
            pos += len(line) + 1
            continue
        rest = line
        for m in PATH_TOKEN_RE.finditer(line):
            token = m.group(1)
            if re.search(r"\.(tex|sty|cls|def|cfg|clo|ltx|fd|aux|bbl|toc|out|bib)$", token, re.I):
                stack.append(token)
                events.append((pos + m.start(), list(stack)))
            rest = rest.replace(m.group(0), "")
        if stack and CLOSER_LINE_RE.match(rest):
            for _ in range(rest.count(")")):
                if stack:
                    stack.pop()
            events.append((pos + len(line), list(stack)))
        pos += len(line) + 1
    return events


def current_file(events, offset):
    name = None
    for pos, stack in events:
        if pos > offset:
            break
        name = stack[-1] if stack else name
    return name


def undefined_token(lines, start, span=4):
    """The token TeX choked on appears right after the message: l.5 \tExtbf"""
    for j in range(start, min(start + span, len(lines))):
        m = L_RE.match(lines[j].strip())
        if not m:
            continue
        body = lines[j].strip()[m.end():]
        token = re.search(r"\\[A-Za-z@]+", body)
        return token.group(0) if token else None
    return None


def parse_latex(text, base):
    lines = text.splitlines()
    offsets = []
    pos = 0
    for line in lines:
        offsets.append(pos)
        pos += len(line) + 1
    events = scan_file_stack(text)

    errors = []
    warnings = []
    order = 0
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue

        m = FILE_LINE_RE.match(stripped) or FILE_LINE_BARE_RE.match(stripped)
        bang = BANG_RE.match(stripped)
        if m:
            msg = m.group("msg").strip()
            cls = classify(msg)
            entry = {
                "order": order, "class": cls, "file": rel(m.group("file"), base),
                "line": int(m.group("line")), "message": msg,
                "raw": stripped, "source": "latex",
            }
            if cls == "undefined-control-sequence":
                token = undefined_token(lines, i + 1)
                if token:
                    entry["token"] = token
            errors.append(entry)
            order += 1
            i += 1
            continue
        if bang:
            msg = bang.group("msg").strip()
            if not msg:
                i += 1
                continue
            if msg.startswith("==> Fatal error"):
                msg = msg.replace("==>", "").strip()
            cls = classify(msg)
            file_hint = None
            lnum = 0
            for j in range(i + 1, min(i + 10, len(lines))):
                lm = L_RE.match(lines[j].strip())
                if lm:
                    lnum = int(lm.group("line"))
                    break
                fm = FILE_LINE_RE.match(lines[j].strip())
                if fm:
                    file_hint = fm.group("file")
                    break
            err_file = rel(file_hint, base) if file_hint else rel(current_file(events, offsets[i]) or "", base)
            errors.append({
                "order": order, "class": cls, "file": err_file or "unknown",
                "line": lnum, "message": msg, "raw": stripped, "source": "latex",
            })
            order += 1
            i += 1
            continue

        # warnings
        handled = False
        if stripped.startswith("Overfull") or stripped.startswith("Underfull"):
            om = OVERFULL_RE.search(stripped)
            if om:
                warnings.append({
                    "class": "underfull" if om.group("kind").lower() == "underfull" else "overfull",
                    "file": rel(current_file(events, offsets[i]) or "", base),
                    "line": int(om.group("line")) if om.group("line") else 0,
                    "message": stripped[:240],
                    "pt": float(om.group("pt")),
                    "box": om.group("box"),
                })
                handled = True
        elif stripped.startswith("Missing character"):
            mc = MISSING_CHAR_RE.search(stripped)
            if mc:
                warnings.append({
                    "class": "missing-character", "file": rel(current_file(events, offsets[i]) or "", base),
                    "line": 0, "message": stripped[:240], "char": decode_char(mc.group("what")),
                })
                handled = True
        if not handled:
            for wcls, wpat in WARN_PATTERNS:
                wm = wpat.search(stripped)
                if wm:
                    payload = {"class": wcls, "file": rel(current_file(events, offsets[i]) or "", base), "line": 0, "message": stripped[:240]}
                    if wm.groups() and wm.group(1):
                        payload["key"] = wm.group(1)
                    lm2 = re.search(r"on input line (\d+)", stripped)
                    if lm2:
                        payload["line"] = int(lm2.group(1))
                    warnings.append(payload)
                    handled = True
                    break
        if handled:
            i += 1
            continue
        lm = re.search(r"^l\.(\d+)\s", stripped)
        if lm and errors and errors[-1]["line"] == 0:
            errors[-1]["line"] = int(lm.group(1))
        i += 1

    return errors, warnings


def parse_bibliography(text, base, source):
    errors, warnings = [], []
    last_error = None
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        bm = BIBER_LEVEL_RE.match(s)
        if bm:
            level, msg = bm.group("level"), bm.group("msg").strip()
            if level == "ERROR":
                cls = classify(msg, biblio=True)
                errors.append({"order": len(errors), "class": cls, "file": "", "line": 0,
                               "message": msg, "raw": s, "source": source})
                last_error = errors[-1]
            elif level == "WARN":
                cls = classify(msg, biblio=True)
                warnings.append({"class": cls, "file": "", "line": 0, "message": msg,
                                 "key": extract_bib_key(msg)})
            continue
        wm = BIB_WARN_RE.match(s)
        if wm:
            msg = wm.group("msg").strip()
            cls = classify(msg, biblio=True)
            entry = {"class": cls, "file": "", "line": 0, "message": msg, "key": extract_bib_key(msg)}
            (errors if cls not in ("bibtex-other",) and "error" in msg.lower() else warnings).append(entry)
            continue
        em = BIB_LINE_RE.search(s)
        if em:
            target = errors[-1] if errors else warnings[-1] if warnings else None
            if target is not None:
                target["line"] = int(em.group("line"))
                target["file"] = rel(em.group("file").rstrip(".)"), base)
                continue
        if "I couldn't open" in s or "Cannot find" in s:
            errors.append({"order": len(errors), "class": "missing-file", "file": "", "line": 0,
                           "message": s, "raw": s, "source": source})
    return errors, warnings


def decode_char(what):
    m = re.match(r"\^\^([0-9a-fA-F]{2})", what.strip())
    if m:
        code = int(m.group(1), 16)
        return "%s (U+%04X)" % (chr(code), code)
    return what.strip()


def extract_bib_key(msg):
    m = re.search(r"(?:entry for|for) ['\"]([^'\"]+)['\"]", msg)
    return m.group(1) if m else None


def dedupe(items, base_key):
    seen = {}
    out = []
    for it in items:
        key = base_key(it)
        if key in seen:
            seen[key]["count"] = seen[key].get("count", 1) + 1
            continue
        it["count"] = 1
        seen[key] = it
        out.append(it)
    return out


def mark_cascade(errors):
    """Mark errors that are consequences of an earlier error."""
    first_seen = {}
    for idx, err in enumerate(errors):
        if idx == 0:
            err["cascaded"] = False
            err["caused_by"] = None
            first_seen.setdefault((err["file"], err["line"], err["class"]), err)
            continue
        reason = None
        cause = None
        earlier = errors[:idx]
        if err["class"] == "fatal" and earlier:
            reason = "TeX aborted because an earlier error was not recoverable"
            cause = earlier[0]["id"]
        if err["file"].endswith(AUX_EXT) and earlier:
            reason = "error surfaced while reading a generated .aux/.bbl written by the failed run"
            cause = earlier[0]["id"]
        same = first_seen.get((err["file"], err["line"], err["class"]))
        if same is not None and reason is None:
            reason = "same location and class as %s (duplicate report)" % same["id"]
            cause = same["id"]
        if reason is None and err["line"]:
            same_line = [e for e in earlier if e["file"] == err["file"] and e["line"] == err["line"]]
            recovery_classes = ("missing-brace", "missing-math-shift", "alignment", "tex-other")
            if same_line and err["class"] in recovery_classes and same_line[0]["class"] != "fatal":
                reason = "TeX error-recovery artifact on the same line as %s; one root cause, several reports" % same_line[0]["id"]
                cause = same_line[0]["id"]
        if err["class"] == "tex-other" and str(err["message"]).startswith("Emergency") and earlier:
            reason = "Emergency stop follows an earlier hard error"
            cause = earlier[0]["id"]
        err["cascaded"] = reason is not None
        err["caused_by"] = cause
        err["cascade_reason"] = reason
        first_seen.setdefault((err["file"], err["line"], err["class"]), err)
    return errors


def summarize(errors, warnings, base, source_kind, first=None):
    by_class = {}
    for e in errors:
        by_class[e["class"]] = by_class.get(e["class"], 0) + 1
    hard = [e for e in errors if not e.get("cascaded")]
    undefined_refs = sorted({w.get("key") for w in warnings
                             if w["class"] == "undefined-reference" and w.get("key")})
    undefined_cites = sorted({w.get("key") for w in warnings
                              if w["class"] == "undefined-citation" and w.get("key")})
    multiply = sorted({w.get("key") for w in warnings
                       if w["class"] == "multiply-defined-label" and w.get("key")})
    overfull = [{"file": w["file"], "line": w["line"], "pt": w.get("pt")}
                for w in warnings if w["class"] == "overfull"]
    underfull = [{"file": w["file"], "line": w["line"], "pt": w.get("pt")}
                 for w in warnings if w["class"] == "underfull"]
    missing_chars = sorted({w.get("char") for w in warnings
                            if w["class"] == "missing-character" and w.get("char")})
    return {
        "errors_total": len(errors),
        "errors_hard": len(hard),
        "errors_cascaded": len(errors) - len(hard),
        "warnings_total": len(warnings),
        "by_class": by_class,
        "first_class": first["class"] if first else None,
        "warnings_only": first is None,
        "undefined_refs": undefined_refs,
        "undefined_cites": undefined_cites,
        "multiply_defined": multiply,
        "overfull": overfull,
        "underfull": underfull,
        "missing_characters": missing_chars,
        "max_overfull_pt": max([o["pt"] for o in overfull], default=0.0),
    }


def detect_kind(path, text):
    """Decide latex / bibtex / biber from content first, extension only as a fallback.

    Content matters because a fixture may be shipped with a neutral extension when
    the platform rejects .blg, and a renamed file must still parse correctly.
    """
    low = path.lower()
    head = text[:4000]
    if re.search(r"This is Biber", head, re.I) or re.search(r"^INFO - ", head, re.M):
        return "biber"
    if re.search(r"This is BibTeX", head, re.I) or re.search(
            r"^(?:Warning--|Database file #|I couldn't open database|I found no)", head, re.M | re.I):
        return "bibtex"
    if low.endswith(".blg"):
        return "biber" if "biber" in head.lower() else "bibtex"
    return "latex"


def parse(path, kind="auto", base=None):
    text = read_log(path)
    base = base or os.path.dirname(os.path.abspath(path))
    if kind == "auto":
        kind = detect_kind(path, text)
    if kind in ("bibtex", "biber"):
        errors, warnings = parse_bibliography(text, base, kind)
        source_kind = kind
    else:
        errors, warnings = parse_latex(text, base)
        source_kind = "latex"

    def warn_key(w):
        if w["class"] == "rerun":
            return ("rerun",)
        if w["class"] in ("undefined-reference-group", "package-warning"):
            return (w["class"], norm(w["message"]))
        return (w["class"], w["file"], w["line"], norm(w["message"]))

    warnings = dedupe(warnings, warn_key)
    errors = dedupe(errors, lambda e: (e["class"], e["file"], e["line"], norm(e["message"])))
    for idx, e in enumerate(errors):
        e["id"] = "E%d" % (idx + 1)
    errors = mark_cascade(errors)
    # first_error is the first hard error in LOG order, before the report is
    # re-sorted by location (a later line can still be the root cause).
    hard_in_log_order = [e for e in errors if not e.get("cascaded")]
    first = hard_in_log_order[0] if hard_in_log_order else None
    errors.sort(key=lambda e: (e["file"], e["line"], e["order"]))
    warnings.sort(key=lambda w: (w["file"], w["line"], w["class"]))

    rerun_reasons = []
    for sig in RERUN_SIGNALS:
        for m in sig.finditer(text):
            snippet = text[max(0, m.start() - 20):m.end() + 60].splitlines()[0][:160]
            rerun_reasons.append(snippet.strip())
            break
    rerun_reasons = list(dict.fromkeys(rerun_reasons))

    summary = summarize(errors, warnings, base, source_kind, first)
    payload = {
        "tool": "logparse",
        "version": "1.0",
        "source_file": os.path.basename(path),
        "source_kind": source_kind,
        "sha256": hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest(),
        "first_error": first,
        "errors": errors,
        "root_cause_ids": [e["id"] for e in errors if not e.get("cascaded")],
        "warnings": warnings,
        "rerun_required": bool(rerun_reasons),
        "rerun_reasons": rerun_reasons[:6],
        "converged_hint": (first is None) and (not rerun_reasons),
        "summary": summary,
    }
    return payload


def main(argv=None):
    ap = argparse.ArgumentParser(description="Structured parser for LaTeX/BibTeX/Biber logs.")
    ap.add_argument("--log", required=True, help="path to .log or .blg")
    ap.add_argument("--kind", default="auto", choices=["auto", "latex", "bibtex", "biber"])
    ap.add_argument("--base", default=None, help="directory used to relativise file paths")
    ap.add_argument("--out", default=None, help="write JSON here instead of stdout")
    ap.add_argument("--strict", action="store_true", help="exit 1 when a hard error exists")
    args = ap.parse_args(argv)
    if not os.path.isfile(args.log):
        sys.stderr.write("logparse: file not found: %s\n" % args.log)
        return 2
    payload = parse(args.log, args.kind, args.base)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.out:
        d = os.path.dirname(os.path.abspath(args.out))
        if d and not os.path.isdir(d):
            os.makedirs(d)
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        s = payload["summary"]
        sys.stderr.write("logparse: %d hard error(s), %d cascaded, %d warning(s), rerun=%s -> %s\n"
                         % (s["errors_hard"], s["errors_cascaded"], s["warnings_total"],
                            payload["rerun_required"], args.out))
    else:
        print(text)
    if args.strict and payload["summary"]["errors_hard"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
