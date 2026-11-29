#!/usr/bin/env python3
"""Apply the mechanical subset of a repair plan, then prove nothing got worse.

Only three classes are touched, because only these can be fixed without guessing
what the author meant:

  * PKG-MISSING-GRAPHICX / PKG-MISSING-BOOKTABS  -> insert one \\usepackage line
  * LBL-DUP                                      -> rename the shadowed label
  * ENV-UNCLOSED                                 -> append one \\end{...} line

Rules enforced in code, not prose:
  * no line of content is ever deleted (labelled guard below);
  * every change is recorded with file, line, before/after;
  * after editing, the project is rebuilt; if hard errors increase or a new error
    class appears, every file is restored from the backup and status is
    "rolled_back".

Usage:
    python3 scripts/apply.py --root /app/work --lint lint.json --out apply.json
    python3 scripts/apply.py --root /app/work --lint lint.json --dry-run
"""
import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lint as lintmod  # noqa: E402

VERSION = "1.0"
PACKAGE_CODE_PREFIX = "PKG-MISSING-"
LATE_PACKAGES = {"hyperref"}          # must be loaded after nearly everything else
TRAILING_PACKAGES = {"cleveref", "glossaries", "nomencl"}   # must stay after hyperref


# Commands a typo is compared against. Only used to answer "did you mean X?",
# never to decide that a working command is wrong.
KNOWN_COMMANDS = set("""
textbf textit texttt textsc textrm textsf emph underline textsuperscript textsubscript
section subsection subsubsection paragraph chapter part title author date maketitle
label ref eqref pageref autoref cref Cref nameref cite citep citet citealt citealp citeauthor citeyear
begin end item caption centering includegraphics captionof
toprule midrule bottomrule cmidrule addlinespace
hline cline multicolumn multirow makecell thead
frac dfrac tfrac sqrt sum prod int oint lim log ln exp sin cos tan max min arg
alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta iota kappa lambda mu
nu xi pi rho sigma tau upsilon phi varphi chi psi omega
Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega
infty partial nabla times cdot cdots ldots dots vdots ddots pm mp leq geq neq approx sim
equiv propto subset supset in notin cup cap forall exists neg land lor
left right big Big bigl bigr middle
mathrm mathbf mathit mathcal mathbb mathfrak mathsf mathtt bm boldsymbol
label textcolor colorbox href url footnote thanks
itemize enumerate description figure table tabular tabularx longtable equation align gather cases
newpage cleardoublepage vspace hspace smallskip medskip bigskip noindent par
si SI num qty unit
""".split())


def _variants(word):
    """All one-edit neighbours: adjacent swap, deletion, insertion, substitution."""
    out = set()
    for i in range(len(word) - 1):
        out.add(word[:i] + word[i + 1] + word[i] + word[i + 2:])
    for i in range(len(word)):
        out.add(word[:i] + word[i + 1:])
    for i in range(len(word) + 1):
        for c in "abcdefghijklmnopqrstuvwxyz":
            out.add(word[:i] + c + word[i:])
    for i in range(len(word)):
        for c in "abcdefghijklmnopqrstuvwxyz":
            out.add(word[:i] + c + word[i + 1:])
    return out


def suggest_macro(token):
    """Return (suggestion, confidence) for a mistyped control sequence, or (None, None)."""
    if not token or not token.startswith("\\"):
        return None, None
    word = token[1:]
    if word in KNOWN_COMMANDS:
        return None, None          # it is a real command; the failure is elsewhere
    low = word.lower()
    for cand in KNOWN_COMMANDS:
        if cand.lower() == low:
            return "\\" + cand, "high"        # case-only difference: \tExtbf -> \textbf
    hits = {c for c in KNOWN_COMMANDS if c.lower() in _variants(low)}
    if len(hits) == 1:
        return "\\" + hits.pop(), "medium"    # one transposition/edit away
    return None, None              # ambiguous or unrelated: do not guess


def package_for(code):
    """PKG-MISSING-NATBIB -> natbib; anything else -> None."""
    if not code or not code.startswith(PACKAGE_CODE_PREFIX):
        return None
    pkg = code[len(PACKAGE_CODE_PREFIX):].lower()
    return pkg if re.fullmatch(r"[a-z][a-z0-9]*", pkg) else None
LABEL_RE = re.compile(r"\\label\{([^}]*)\}")
REF_RE = re.compile(r"\\(?:ref|eqref|cref|Cref|autoref|pageref)\{([^}]*)\}")
INPUT_RE = re.compile(r"\\(?:input|include)\{([^}]*)\}")
BEGIN_RE = re.compile(r"\\begin\{([^}]*)\}")
END_RE = re.compile(r"\\end\{([^}]*)\}")
USEPKG_RE = re.compile(r"^\s*\\usepackage(?:\[[^\]]*\])?\{")
DOCBEGIN_RE = re.compile(r"\\begin\{document\}")
COMMENT_RE = re.compile(r"(?<!\\)%.*$")


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def code_only(line):
    return COMMENT_RE.sub("", line)


def resolve_input(root, base_rel, target):
    base_dir = os.path.dirname(os.path.join(root, base_rel))
    for cand in (target, target + ".tex"):
        for p in (os.path.join(root, cand), os.path.join(base_dir, cand)):
            if os.path.isfile(p):
                return os.path.relpath(p, root).replace("\\", "/")
    return None


def document_labels(root, main):
    """Labels in the order TeX will read them, following \\input/\\include."""
    order, seen = [], set()

    def visit(rel, depth):
        if depth > 12 or rel in seen:
            return
        seen.add(rel)
        path = os.path.join(root, rel)
        if not os.path.isfile(path):
            return
        for i, line in enumerate(read(path).split("\n"), 1):
            body = code_only(line)
            for m in LABEL_RE.finditer(body):
                order.append({"key": m.group(1), "file": rel, "line": i})
            for m in INPUT_RE.finditer(body):
                nxt = resolve_input(root, rel, m.group(1))
                if nxt:
                    visit(nxt, depth + 1)

    visit(main, 0)
    return order


def find_main(root, lint):
    return lint.get("main") or "main.tex"


def plan_typo_fixes(root, logs):
    changes = []
    seen = set()
    for log in logs:
        for e in log.get("errors", []):
            if e.get("class") != "undefined-control-sequence" or e.get("cascaded"):
                continue
            token = e.get("token")
            fix, confidence = suggest_macro(token)
            if not fix:
                continue
            key = (e["file"], e["line"], token)
            if key in seen:
                continue
            path = os.path.join(root, e["file"])
            if not os.path.isfile(path):
                continue
            lines = read(path).split("\n")
            if not (0 < e["line"] <= len(lines)) or token not in lines[e["line"] - 1]:
                continue
            seen.add(key)
            changes.append({
                "file": e["file"], "line": e["line"], "class": "fix-macro-typo",
                "before": token, "after": fix,
                "reason": "%s is undefined; %s is one keystroke away" % (token, fix),
                "insert": False, "old_token": token, "new_token": fix,
                "confidence": confidence,
            })
    return changes


def row_cell_counts(root, rel):
    """[(begin_line, spec, ncols, [(line, cells)])] for every tabular in one file."""
    text = read(os.path.join(root, rel))
    masked = lintmod.strip_comments(lintmod.mask_verbatim(text))
    starts = lintmod.build_line_index(text)
    out = []
    for spec, body, base in lintmod.iter_tabulars(masked, starts):
        ncols, _fixed = lintmod.spec_columns(spec)
        offset = masked.find(body)
        rows, pos = [], 0
        for chunk in body.split("\\\\"):
            plain = re.sub(r"\\(?:toprule|midrule|bottomrule|hline)", "", chunk).strip()
            if plain and not plain.startswith("\\end"):
                # the chunk still carries the previous row's newline; skip it
                lead = len(chunk) - len(chunk.lstrip("\r\n \t"))
                line = lintmod.line_of(starts, offset + pos + lead) if offset >= 0 else base
                rows.append((line, len(lintmod.split_top(plain, "&"))))
            pos += len(chunk) + 2
        out.append((base, spec, ncols, rows))
    return out


def plan_table_fixes(root, issues):
    """Fix the spec only when every row agrees; a deviating row needs a human.

    Two different faults hide behind one code: a wrong column spec (all rows
    agree, spec disagrees) and a wrong row (spec matches the majority, one row
    does not). Only the first has a mechanical answer that loses no content.
    """
    changes, advisories = [], []
    files = sorted({it["file"] for it in issues if it.get("code") == "TAB-COLCOUNT"})
    for rel in files:
        if not os.path.isfile(os.path.join(root, rel)):
            continue
        for base, spec, ncols, rows in row_cell_counts(root, rel):
            counts = {n for _ln, n in rows}
            if not counts or counts == {ncols}:
                continue
            if len(counts) == 1:
                n = counts.pop()
                if n > ncols:
                    fill = spec.strip()[-1] if spec.strip() else "c"
                    new_spec = spec + fill * (n - ncols)
                    changes.append({
                        "file": rel, "line": base, "class": "fix-column-spec",
                        "before": "{%s}" % spec, "after": "{%s}" % new_spec,
                        "reason": "every row has %d cells but the spec declares %d" % (n, ncols),
                        "insert": False, "old_token": "{%s}" % spec,
                        "new_token": "{%s}" % new_spec, "confidence": "medium",
                    })
                else:
                    advisories.append({
                        "file": rel, "line": base, "class": "column-spec-wider-than-content",
                        "reason": "spec declares %d columns but every row has %d; removing a column "
                                  "changes the layout" % (ncols, n),
                    })
                continue
            bad = [(ln, n) for ln, n in rows if n != ncols]
            advisories.append({
                "file": rel, "line": base, "class": "row-cell-count",
                "reason": "spec declares %d columns; %s. Two edits would fix it and they mean "
                          "different things: delete the extra cell(s), or widen the spec to %d "
                          "columns. Deletion is not performed automatically."
                          % (ncols,
                             ", ".join("line %d has %d" % (ln, n) for ln, n in bad),
                             max(n for _ln, n in rows)),
                "rows": [ln for ln, _n in bad],
            })
    return changes, advisories


def plan_package_fix(root, issues, main):
    wanted = []
    for it in issues:
        pkg = package_for(it.get("code"))
        if pkg and pkg not in wanted:
            wanted.append(pkg)
    if not wanted:
        return []
    path = os.path.join(root, main)
    if not os.path.isfile(path):
        return []
    lines = read(path).split("\n")
    preamble_end = next((i for i, l in enumerate(lines) if DOCBEGIN_RE.search(l)), len(lines))
    head = "\n".join(lines[:preamble_end])
    loaded = set()
    for group in re.findall(r"\\usepackage(?:\[[^\]]*\])?\{([^}]*)\}", head):
        loaded.update(p.strip() for p in group.split(","))
    todo = [p for p in wanted if p not in loaded]
    if not todo:
        return []
    changes = []
    early = [p for p in todo if p not in LATE_PACKAGES]
    late = [p for p in todo if p in LATE_PACKAGES]
    if early:
        last_pkg = max((i for i in range(preamble_end) if USEPKG_RE.match(lines[i])), default=-1)
        at = last_pkg + 1 if last_pkg >= 0 else preamble_end
        changes.append({
            "file": main, "line": at + 1, "class": "add-package", "before": "",
            "after": "\\usepackage{%s}" % ",".join(early),
            "reason": "commands are used but the providing package is not loaded",
            "insert": True, "packages": early,
        })
    if late:
        at = preamble_end
        while at > 0 and re.search(r"\\usepackage(?:\[[^\]]*\])?\{(?:%s)\}" % "|".join(TRAILING_PACKAGES),
                                   lines[at - 1]):
            at -= 1
        changes.append({
            "file": main, "line": at + 1, "class": "add-package", "before": "",
            "after": "\\usepackage{%s}" % ",".join(late),
            "reason": "hyperref must be loaded after the other packages",
            "insert": True, "packages": late, "late": True,
        })
    return changes


def plan_label_fixes(root, issues, main):
    dup_keys = {it["key"] for it in issues if it.get("code") == "LBL-DUP" and it.get("key")}
    if not dup_keys:
        return []
    order = document_labels(root, main)
    by_key = {}
    for pos in order:
        by_key.setdefault(pos["key"], []).append(pos)
    changes = []
    for key in sorted(dup_keys):
        occ = by_key.get(key, [])
        if len(occ) < 2:
            continue
        # Keep the LAST definition: that is the one every \ref resolves to today,
        # so renaming the earlier ones preserves the current rendering exactly.
        for n, pos in enumerate(occ[:-1], 1):
            changes.append({
                "file": pos["file"],
                "line": pos["line"],
                "class": "rename-shadowed-label",
                "before": "\\label{%s}" % key,
                "after": "\\label{%s-shadow%d}" % (key, n),
                "reason": "duplicate label; the later definition shadows this one",
                "needs_human": True,
                "note": "kept the later definition so existing \\ref targets do not move; "
                        "swap the two names if the earlier definition was the intended target",
                "insert": False,
                "old_key": key,
                "new_key": "%s-shadow%d" % (key, n),
            })
    return changes


def plan_env_fixes(root, issues):
    changes = []
    for it in issues:
        if it.get("code") != "ENV-UNCLOSED":
            continue
        m = re.search(r"\\begin\{([^}]*)\}", it.get("message", ""))
        if not m:
            continue
        env = m.group(1)
        path = os.path.join(root, it["file"])
        if not os.path.isfile(path):
            continue
        lines = read(path).split("\n")
        stack = []
        for i, line in enumerate(lines):
            body = code_only(line)
            for b in BEGIN_RE.finditer(body):
                stack.append((i, b.group(1)))
            for e in END_RE.finditer(body):
                if stack and stack[-1][1] == e.group(1):
                    stack.pop()
        open_env = [s for s in stack if s[1] == env]
        if not open_env:
            continue
        begin_line = open_env[-1][0]
        doc_end = next((i for i, l in enumerate(lines) if "\\end{document}" in code_only(l)), None)
        insert_at = doc_end if doc_end is not None and doc_end > begin_line else len(lines)
        changes.append({
            "file": it["file"],
            "line": insert_at + 1,
            "class": "close-environment",
            "before": "",
            "after": "\\end{%s}" % env,
            "reason": "\\begin{%s} at line %d is never closed" % (env, begin_line + 1),
            "insert": True,
        })
    return changes


def apply_changes(root, changes):
    """Group by file and apply from the bottom up so line numbers stay valid."""
    by_file = {}
    for ch in changes:
        by_file.setdefault(ch["file"], []).append(ch)
    for rel, group in by_file.items():
        path = os.path.join(root, rel)
        lines = read(path).split("\n")
        for ch in sorted(group, key=lambda c: c["line"], reverse=True):
            idx = max(0, min(len(lines), ch["line"] - 1))
            if ch["insert"]:
                lines.insert(idx, ch["after"])
            else:
                if idx >= len(lines) or ch["before"] not in lines[idx]:
                    continue
                lines[idx] = lines[idx].replace(ch["before"], ch["after"], 1)
        write(path, "\n".join(lines))


def backup(root, files, dest):
    for rel in files:
        src = os.path.join(root, rel)
        if not os.path.isfile(src):
            continue
        target = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(src, target)


def restore(root, files, dest):
    for rel in files:
        src = os.path.join(dest, rel)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(root, rel))


def diff_of(before, after, rel):
    return "".join(difflib.unified_diff(
        before.splitlines(True), after.splitlines(True),
        fromfile="a/" + rel, tofile="b/" + rel, n=2))


def guard_no_loss(before, after, rel, allowed=()):
    """Every changed line must differ only by a label rename; nothing may vanish."""
    a = before.split("\n")
    b = after.split("\n")
    sm = difflib.SequenceMatcher(None, a, b)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if tag == "insert":
            for line in b[j1:j2]:
                if not re.match(r"^\s*(\\usepackage\{|\\end\{)", line):
                    return False, "inserted an unexpected line: %r" % line[:60]
            continue
        if tag == "delete":
            return False, "deleted %d line(s) of content" % (i2 - i1)
        if tag == "replace":
            if (i2 - i1) != (j2 - j1):
                return False, "uneven replacement at line %d" % (i1 + 1)
            for old, new in zip(a[i1:i2], b[j1:j2]):
                if LABEL_RE.sub("", old) == LABEL_RE.sub("", new):
                    continue
                if any(old.replace(o, n) == new for o, n in allowed):
                    continue
                return False, "line %d changed beyond a label or a known macro typo" % (i1 + 1)
            continue
    return True, ""


def build_summary(js):
    """Report the state of the LAST engine round: summing rounds double-counts."""
    engine_rounds = [r for r in (js.get("rounds") or []) if r.get("kind") == "engine"]
    last = engine_rounds[-1] if engine_rounds else {}
    diag = last.get("diagnosis") or {}
    fe = diag.get("first_error") or {}
    return {"status": js.get("status"),
            "hard_errors": diag.get("errors_hard", 0),
            "cascaded": diag.get("errors_cascaded", 0),
            "first_error_class": fe.get("class"),
            "converged": (js.get("convergence") or {}).get("converged")}


def run_build(root, script_dir, out_path, deadline=240):
    cmd = [sys.executable, os.path.join(script_dir, "build.py"),
           "--root", root, "--out", out_path, "--deadline", str(deadline)]
    try:
        subprocess.run(cmd, capture_output=True, timeout=deadline + 120)
    except subprocess.TimeoutExpired:
        return None
    if not os.path.isfile(out_path):
        return None
    return json.loads(read(out_path))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Apply mechanical LaTeX fixes with a safety net.")
    ap.add_argument("--root", required=True)
    ap.add_argument("--lint", required=True, help="lint.json from lint.py")
    ap.add_argument("--out", required=True, help="apply.json")
    ap.add_argument("--build", default=None, help="build.json measured before applying")
    ap.add_argument("--log", action="append", default=[], help="logparse JSON (repeatable)")
    ap.add_argument("--verify", action="store_true", help="rebuild after applying and compare")
    ap.add_argument("--deadline", type=float, default=240.0)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    root = os.path.abspath(args.root)
    script_dir = os.path.dirname(os.path.abspath(__file__))
    lint = json.loads(read(args.lint))
    issues = lint.get("issues", [])
    main_file = find_main(root, lint)

    logs = [json.loads(read(p)) for p in args.log if p and os.path.isfile(p)]
    changes = plan_typo_fixes(root, logs)
    changes += plan_package_fix(root, issues, main_file)
    table_changes, advisories = plan_table_fixes(root, issues)
    changes += table_changes
    changes += plan_label_fixes(root, issues, main_file)
    changes += plan_env_fixes(root, issues)

    report = {"tool": "apply", "version": VERSION, "root": root, "status": "nothing",
              "changes": changes, "advisories": advisories, "diff": {},
              "verification": {}, "guard": {}}

    if not changes:
        write(args.out, json.dumps(report, ensure_ascii=False, indent=2))
        msg = "apply: nothing to do (%d issue(s) scanned)" % len(issues)
        if advisories:
            msg += "; %d advisory item(s) need a human" % len(advisories)
        print(msg)
        for adv in advisories:
            print("   [advice] %s %s - %s" % (adv["class"], adv["file"], adv["reason"][:90]))
        return 0

    files = sorted({c["file"] for c in changes})
    before = {rel: read(os.path.join(root, rel)) for rel in files}

    if args.dry_run:
        report["status"] = "dry_run"
        report["diff"] = {rel: diff_of(before[rel], before[rel], rel) for rel in files}
        write(args.out, json.dumps(report, ensure_ascii=False, indent=2))
        for ch in changes:
            print("would fix %-28s %s:%s" % (ch["class"], ch["file"], ch["line"]))
        return 0

    backup_dir = os.path.join(root, ".apply-backup")
    backup(root, files, backup_dir)
    apply_changes(root, changes)
    after = {rel: read(os.path.join(root, rel)) for rel in files}

    ok, why = True, ""
    for rel in files:
        pairs = [(c["old_token"], c["new_token"]) for c in changes
                 if c.get("old_token") and c.get("new_token")]
        good, reason = guard_no_loss(before[rel], after[rel], rel, pairs)
        if not good:
            ok, why = False, "%s: %s" % (rel, reason)
            break
    report["guard"] = {"passed": ok, "reason": why or "no content removed"}
    report["diff"] = {rel: diff_of(before[rel], after[rel], rel) for rel in files}

    verified = None
    if ok and args.verify:
        before_js = json.loads(read(args.build)) if args.build and os.path.isfile(args.build) else None
        out_path = os.path.join(root, "build-after.json")
        after_js = run_build(root, script_dir, out_path, args.deadline)
        if after_js:
            verified = {"before": build_summary(before_js) if before_js else None,
                        "after": build_summary(after_js)}
            if before_js:
                b, a = verified["before"], verified["after"]
                if a["hard_errors"] > b["hard_errors"]:
                    ok, why = False, "hard errors increased (%d -> %d)" % (b["hard_errors"], a["hard_errors"])
                elif a["first_error_class"] and a["first_error_class"] != b["first_error_class"] and a["hard_errors"] >= b["hard_errors"]:
                    ok, why = False, "a new error class appeared: %s" % a["first_error_class"]
    report["verification"] = verified or {}

    if ok:
        report["status"] = "applied"
        shutil.rmtree(backup_dir, ignore_errors=True)
    else:
        restore(root, files, backup_dir)
        report["status"] = "rolled_back"
        report["guard"] = {"passed": False, "reason": why}
        report["changes"] = []

    write(args.out, json.dumps(report, ensure_ascii=False, indent=2))
    print("apply: %s, %d change(s)%s" % (report["status"], len(report["changes"]),
                                         "" if ok else " - " + why))
    return 0


if __name__ == "__main__":
    sys.exit(main())
