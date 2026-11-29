#!/usr/bin/env python3
"""Static LaTeX linter: no TeX installation required.

Checks structure, math delimiters, labels/refs/citations, tabular column
counts, preamble hygiene, figure targets, encoding, and (optionally) a
template manifest of required fields.

Usage:
    python3 scripts/lint.py --root path/to/project --out lint.json
    python3 scripts/lint.py --root . --manifest template.json --out lint.json

Output: JSON with files_scanned, main, issues[], summary.
Every issue: severity (error|warning|info), code, file, line, message, hint.
"""

import argparse
import json
import os
import re
import sys

SEV_ORDER = {"error": 0, "warning": 1, "info": 2}

VERBATIM_ENVS = {
    "verbatim", "verbatim*", "Verbatim", "lstlisting", "minted", "alltt",
    "comment", "filecontents", "filecontents*",
}

NUMBERED_ENVS = {
    "equation", "equation*", "align", "align*", "gather", "gather*",
    "multline", "multline*", "eqnarray", "eqnarray*", "flalign", "flalign*",
    "alignat", "alignat*", "figure", "figure*", "table", "table*",
    "theorem", "lemma", "corollary", "proposition", "definition",
    "remark", "example", "assumption", "algorithm", "algorithm2e",
    "lstlisting", "subfigure", "subtable",
}

MATH_ENVS = {
    "equation", "equation*", "align", "align*", "gather", "gather*",
    "multline", "multline*", "eqnarray", "eqnarray*", "flalign", "flalign*",
    "alignat", "alignat*", "aligned", "gathered", "split", "cases",
    "matrix", "pmatrix", "bmatrix", "vmatrix", "Vmatrix", "smallmatrix",
}

CJK_RANGES = [(0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF)]


def read_text(path):
    """Return (text, encoding_issue). text is best-effort decoded."""
    with open(path, "rb") as fh:
        raw = fh.read()
    issue = None
    if raw.startswith(b"\xef\xbb\xbf"):
        issue = ("bom", "file starts with a UTF-8 BOM")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        issue = ("non-utf8", "invalid UTF-8 at byte %d" % exc.start)
        text = raw.decode("utf-8", errors="replace")
    return text, issue


def mask_verbatim(text):
    """Blank out verbatim material, keeping offsets and newlines intact."""
    out = list(text)
    for env in VERBATIM_ENVS:
        pat = re.compile(r"\\begin\s*\{%s\}(.*?)\\end\s*\{%s\}" % (re.escape(env), re.escape(env)), re.S)
        for m in pat.finditer(text):
            for i in range(m.start(), m.end()):
                if out[i] != "\n":
                    out[i] = " "
    masked = "".join(out)
    # \verb<d>...<d>
    for m in re.finditer(r"\\verb\*?([^A-Za-z\s*])", masked):
        delim = m.group(1)
        end = masked.find(delim, m.end())
        if end != -1:
            for i in range(m.start(), end + 1):
                if masked[i] != "\n":
                    out[i] = " "
            masked = "".join(out)
    return "".join(out)


def strip_comments(text):
    out = []
    for line in text.splitlines(True):
        cut = None
        for i, ch in enumerate(line):
            if ch == "%":
                bs = 0
                j = i - 1
                while j >= 0 and line[j] == "\\":
                    bs += 1
                    j -= 1
                if bs % 2 == 0:
                    cut = i
                    break
        if cut is None:
            out.append(line)
        else:
            out.append(line[:cut] + "\n" if line.endswith("\n") else line[:cut])
    return "".join(out)


def build_line_index(text):
    starts = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            starts.append(i + 1)
    return starts


def line_of(starts, pos):
    lo, hi = 0, len(starts) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if starts[mid] <= pos:
            lo = mid
        else:
            hi = mid - 1
    return lo + 1


def load_manifest(path):
    if not path:
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


# command/environment -> providing package. Only rules with a unique provider are
# worth reporting: a command that several packages define cannot be auto-fixed.
# "provides" lists the packages that satisfy the rule (the first one is inserted).
PACKAGE_RULES = [
    {"package": "graphicx", "provides": ["graphicx", "graphics"], "severity": "error",
     "pattern": r"\\includegraphics\b",
     "message": "\\includegraphics is used but graphicx is not loaded in the preamble",
     "hint": "add \\usepackage{graphicx}; without it the command is undefined"},
    {"package": "booktabs", "provides": ["booktabs"], "severity": "warning",
     "pattern": r"\\(?:toprule|midrule|bottomrule|cmidrule)\b",
     "message": "booktabs rules are used but booktabs is not loaded in the preamble",
     "hint": "add \\usepackage{booktabs}; otherwise \\toprule/\\midrule are undefined"},
    {"package": "natbib", "provides": ["natbib", "biblatex"], "severity": "error",
     "pattern": r"\\(?:citet|citep|citealt|citealp|citeauthor|citeyear|citeyearpar)\b",
     "message": "author-year citation commands are used but natbib is not loaded",
     "hint": "add \\usepackage{natbib}, or switch the commands to \\cite for a plain style"},
    {"package": "hyperref", "provides": ["hyperref", "url"], "severity": "error",
     "pattern": r"\\(?:href|url)\b",
     "message": "\\href/\\url is used but hyperref is not loaded",
     "hint": "add \\usepackage{hyperref}; load it late, after nearly every other package"},
    {"package": "xcolor", "provides": ["xcolor", "color"], "severity": "error",
     "pattern": r"\\(?:textcolor|colorbox|fcolorbox|definecolor)\b",
     "message": "colour commands are used but xcolor is not loaded",
     "hint": "add \\usepackage{xcolor}"},
    {"package": "siunitx", "provides": ["siunitx"], "severity": "error",
     "pattern": r"\\SI\b|\\si\b|\\num\b",
     "message": "\\SI/\\si/\\num come from siunitx, which is not loaded",
     "hint": "add \\usepackage{siunitx}, or write the unit in plain text with a non-breaking space"},
    {"package": "multirow", "provides": ["multirow"], "severity": "error",
     "pattern": r"\\multirow\b",
     "message": "\\multirow comes from the multirow package, which is not loaded",
     "hint": "add \\usepackage{multirow}"},
    {"package": "bm", "provides": ["bm"], "severity": "error",
     "pattern": r"\\bm\b",
     "message": "\\bm comes from the bm package, which is not loaded",
     "hint": "add \\usepackage{bm}, or use \\boldsymbol from amsmath"},
    {"package": "amssymb", "provides": ["amssymb", "amsfonts"], "severity": "error",
     "pattern": r"\\mathbb\b|\\mathfrak\b",
     "message": "\\mathbb/\\mathfrak come from amssymb (amsfonts), which is not loaded",
     "hint": "add \\usepackage{amssymb}"},
    {"package": "amsmath", "provides": ["amsmath", "mathtools"], "severity": "error",
     "pattern": r"\\begin\{(?:align|align\*|gather|gather\*|split|cases|matrix|pmatrix|bmatrix|vmatrix)\}",
     "message": "this math environment is provided by amsmath, which is not loaded",
     "hint": "add \\usepackage{amsmath}"},
    {"package": "tabularx", "provides": ["tabularx"], "severity": "error",
     "pattern": r"\\begin\{tabularx\}",
     "message": "tabularx environment used but the package is not loaded",
     "hint": "add \\usepackage{tabularx} and give the target width as the first argument"},
    {"package": "longtable", "provides": ["longtable"], "severity": "error",
     "pattern": r"\\begin\{longtable\}",
     "message": "longtable environment used but the package is not loaded",
     "hint": "add \\usepackage{longtable}"},
    {"package": "makecell", "provides": ["makecell"], "severity": "error",
     "pattern": r"\\makecell\b|\\thead\b",
     "message": "\\makecell/\\thead come from the makecell package, which is not loaded",
     "hint": "add \\usepackage{makecell}"},
]


class Linter(object):
    def __init__(self, root, manifest=None):
        self.root = os.path.abspath(root)
        self.manifest = manifest or {}
        self.issues = []
        self.files = []
        self.main = None
        self.labels = {}      # key -> (file, line)
        self.refs = []        # (key, file, line)
        self.cites = []       # ([keys], file, line)
        self.bib_files = []   # (path, file, line)
        self.bib_keys = set() # key -> (file, line)
        self.bib_key_loc = {}
        self.file_packages = {}
        self.bib_keys_all = []
        self.used = set()
        self.used_first = {}

    # ---------- helpers ----------
    def add(self, severity, code, file, line, message, hint="", key=None):
        issue = {
            "severity": severity,
            "code": code,
            "file": relpath(file, self.root),
            "line": int(line) if line else 0,
            "message": message,
            "hint": hint,
        }
        if key:
            issue["key"] = key
        self.issues.append(issue)

    def rel(self, p):
        return relpath(p, self.root)

    # ---------- discovery ----------
    def discover(self):
        tex = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if d not in (".git", "node_modules", "__pycache__", "demo-out"))
            for name in sorted(filenames):
                if name.lower().endswith(".tex"):
                    tex.append(os.path.join(dirpath, name))
        self.files = tex
        best = None
        for p in tex:
            text, _ = read_text(p)
            masked = strip_comments(mask_verbatim(text))
            if "\\documentclass" in masked:
                has_body = "\\begin{document}" in masked
                score = (1 if has_body else 0, text.count("\\documentclass"))
                if best is None or score > best[0]:
                    best = (score, p)
        if best:
            self.main = best[1]
        self.bib_files_found = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__", "demo-out")]
            for name in sorted(filenames):
                if name.lower().endswith(".bib"):
                    self.bib_files_found.append(os.path.join(dirpath, name))

    # ---------- per-file lexical checks ----------
    def check_file(self, path):
        text, enc_issue = read_text(path)
        if enc_issue:
            kind, detail = enc_issue
            if kind == "bom":
                self.add("warning", "ENC-BOM", path, 1, detail,
                         "strip the BOM: python3 -c \"p=r'file.tex';d=open(p,'rb').read();open(p,'wb').write(d.lstrip(b'\\xef\\xbb\\xbf'))\"")
            else:
                self.add("error", "ENC-NON-UTF8", path, 1, detail,
                         "re-save the file as UTF-8; a legacy 8-bit encoding breaks hyphenation and citation keys")

        body = strip_comments(text)
        masked = mask_verbatim(body)
        starts = build_line_index(text)

        # braces
        stack = []
        i = 0
        while i < len(masked):
            ch = masked[i]
            if ch == "\\":
                i += 2
                continue
            if ch == "{":
                stack.append((i, line_of(starts, i)))
            elif ch == "}":
                if stack:
                    stack.pop()
                else:
                    self.add("error", "BRACE-EXTRA", path, line_of(starts, i),
                             "closing brace without a matching opening brace",
                             "check the preceding \\newcommand / \\caption argument")
            i += 1
        for pos, ln in stack:
            self.add("error", "BRACE-UNCLOSED", path, ln,
                     "opening brace is never closed",
                     "count braces from this line; a missing } usually breaks everything after it")

        # environments
        env_stack = []
        pat = re.compile(r"\\(begin|end)\s*\{([^{}]*)\}")
        for m in pat.finditer(masked):
            kind, name = m.group(1), m.group(2).strip()
            ln = line_of(starts, m.start())
            if kind == "begin":
                env_stack.append((name, ln))
            else:
                if not env_stack:
                    self.add("error", "ENV-END-MISMATCH", path, ln,
                             "\\end{%s} without a matching \\begin" % name,
                             "delete the stray \\end or add the \\begin")
                elif env_stack[-1][0] != name:
                    open_name, open_line = env_stack[-1]
                    self.add("error", "ENV-MISMATCH", path, ln,
                             "\\end{%s} closes \\begin{%s} opened at line %d" % (name, open_name, open_line),
                             "environments must nest strictly; reorder the \\end or restore the missing \\end{%s}" % open_name)
                    for idx in range(len(env_stack) - 1, -1, -1):
                        if env_stack[idx][0] == name:
                            del env_stack[idx:]
                            break
                else:
                    env_stack.pop()
        for name, ln in env_stack:
            self.add("error", "ENV-UNCLOSED", path, ln,
                     "\\begin{%s} is never closed" % name,
                     "add \\end{%s} before the next section or at the end of the file" % name)

        # math delimiters
        count_dollar = 0
        i = 0
        while i < len(masked):
            if masked[i] == "\\":
                i += 2
                continue
            if masked[i] == "$":
                count_dollar += 1
            i += 1
        if count_dollar % 2:
            first = masked.find("$")
            self.add("error", "MATH-DOLLAR-ODD", path, line_of(starts, first),
                     "odd number of $ delimiters (%d) in this file" % count_dollar,
                     "find the unpaired $; prefer \\( \\) for inline math so the intent is explicit")
        for op, cl, code in (("\\[", "\\]", "MATH-DISPLAY-ODD"), ("\\(", "\\)", "MATH-INLINE-ODD")):
            n_open = len(re.findall(re.escape(op), masked))
            n_close = len(re.findall(re.escape(cl), masked))
            if n_open != n_close:
                first = masked.find(op)
                self.add("error", code, path, line_of(starts, first),
                         "%d %s but %d %s" % (n_open, op, n_close, cl),
                         "unbalanced display/inline math pair")

        # align column consistency
        for env in ("align", "align*", "aligned", "flalign", "flalign*", "alignat", "alignat*"):
            for start, end in find_env_spans(masked, env):
                body_txt = masked[start:end]
                base = line_of(starts, start)
                rows = [r for r in split_top(body_txt, "\\\\") if r.strip()]
                amps = [len(split_top(r, "&")) - 1 for r in rows]
                if len(amps) > 1 and len(set(amps)) > 1:
                    self.add("warning", "MATH-ALIGN-COLS", path, base,
                             "alignment rows use different numbers of &: %s" % amps,
                             "every row of an align block needs the same & structure; a missing & shifts the whole column")

        # labels / refs / cites
        for m in re.finditer(r"\\label\s*\{([^{}]*)\}", masked):
            key = m.group(1).strip()
            ln = line_of(starts, m.start())
            if key in self.labels:
                prev_file, prev_line = self.labels[key]
                self.add("error", "LBL-DUP", path, ln, key=key,
                         message="label '%s' already defined at %s:%d" % (key, self.rel(prev_file), prev_line),
                         hint="rename one label; duplicate labels silently point references at the wrong target")
            else:
                self.labels[key] = (path, ln)
            if not self.in_numbered_context(masked, m.start()):
                self.add("warning", "LBL-OUTSIDE-NUMBERED", path, ln,
                         "label '%s' is not inside a numbered environment, \\section or \\caption" % key,
                         "\\ref to this key may print the enclosing counter or '??'")

        for m in re.finditer(r"\\(ref|eqref|cref|Cref|autoref|pageref|nameref|vref|subref)\*?\s*\{([^{}]*)\}", masked):
            for key in [k.strip() for k in m.group(2).split(",") if k.strip()]:
                self.refs.append((key, path, line_of(starts, m.start())))

        cite_pat = re.compile(
            r"\\(cite|citep|citet|citealp|citealt|citeauthor|citeyear|parencite|textcite|autocite|footcite|smartcite|nocite)\*?"
            r"(?:\[[^\]]*\]){0,2}\s*\{([^{}]*)\}")
        for m in cite_pat.finditer(masked):
            raw = m.group(2)
            keys = [k.strip() for k in raw.split(",") if k.strip()]
            ln = line_of(starts, m.start())
            if not raw.strip():
                self.add("error", "CITE-EMPTY", path, ln,
                         "\\%s{} has no citation key" % m.group(1),
                         "fill in the key or delete the command; an empty \\cite breaks the bibliography pass")
            self.cites.append((keys, path, ln))

        for m in re.finditer(r"\\bibliography\s*\{([^{}]*)\}", masked):
            for name in [n.strip() for n in m.group(1).split(",") if n.strip()]:
                target = name if name.lower().endswith(".bib") else name + ".bib"
                self.bib_files.append((target, path, line_of(starts, m.start())))
        for m in re.finditer(r"\\addbibresource\s*(?:\[[^\]]*\])?\s*\{([^{}]*)\}", masked):
            self.bib_files.append((m.group(1).strip(), path, line_of(starts, m.start())))

        # preamble hygiene (the preamble lives in the main file only)
        if path == self.main and "\\begin{document}" not in masked:
            self.add("error", "DOC-NO-BEGIN", path, 1,
                     "no \\begin{document} in this file",
                     "if this is a fragment, it must be \\input/\\include-d from a main file")
        if path == self.main and "\\end{document}" not in masked:
            self.add("error", "DOC-NO-END", path, 1,
                     "main file has no \\end{document}",
                     "trailing material after the body is dropped; add the terminator")

        pkgs = []
        for m in re.finditer(r"\\usepackage\s*(?:\[[^\]]*\])?\s*\{([^{}]*)\}", masked):
            for name in [n.strip() for n in m.group(1).split(",") if n.strip()]:
                pkgs.append((name, line_of(starts, m.start())))
        seen = {}
        for name, ln in pkgs:
            if name in seen:
                self.add("warning", "PKG-DUP", path, ln,
                         "package '%s' loaded twice (first at line %d)" % (name, seen[name]),
                         "drop the later \\usepackage; a second load with different options triggers option clashes")
            else:
                seen[name] = ln
        self.file_packages[path] = [name for name, _ln in pkgs]
        for rule in PACKAGE_RULES:
            pkg = rule["package"]
            if pkg in self.used:
                continue
            m = re.search(rule["pattern"], masked)
            if m:
                self.used.add(pkg)
                self.used_first.setdefault(pkg, (path, line_of(starts, m.start())))

        # figures
        for m in re.finditer(r"\\includegraphics\s*(?:\[[^\]]*\])?\s*\{([^{}]*)\}", masked):
            target = m.group(1).strip()
            if not target:
                continue
            if not find_graphic(self.root, os.path.dirname(path), target):
                self.add("error", "FIG-MISSING", path, line_of(starts, m.start()),
                         "graphic '%s' not found (tried .pdf/.png/.jpg/.jpeg/.eps and relative paths)" % target,
                         "copy the asset into the project or fix the path; do not substitute a placeholder silently")

        # \input / \include targets
        for m in re.finditer(r"\\(input|include)\s*\{([^{}]*)\}", masked):
            target = m.group(2).strip()
            if not target:
                continue
            if not find_tex_input(self.root, os.path.dirname(path), target):
                self.add("error", "INPUT-MISSING", path, line_of(starts, m.start()),
                         "\\%s target '%s' not found" % (m.group(1), target),
                         "the file must exist as given or with a .tex suffix; a missing child leaves a silent gap in the PDF")

        # tabular columns
        for spec, body, base_line in iter_tabulars(masked, starts):
            ncols, wide_ok = spec_columns(spec)
            if ncols <= 0:
                self.add("warning", "TAB-SPEC", path, base_line,
                         "cannot parse column spec {%s}" % spec,
                         "expected characters from lcrXSPMBD with optional {width} groups")
                continue
            rows = [r for r in split_top(body, "\\\\")]
            for row in rows:
                stripped = re.sub(r"\\(hline|toprule|midrule|bottomrule|cline\s*\{[^}]*\}|cmidrule\s*(\([^)]*\))?\s*\{[^}]*\})", "", row).strip()
                if not stripped:
                    continue
                cells = split_top(row, "&")
                total = 0
                multi = False
                for cell in cells:
                    mm = re.match(r"\s*\\multicolumn\s*\{(\d+)\}", cell)
                    if mm:
                        total += int(mm.group(1))
                        multi = True
                    else:
                        total += 1
                if total > ncols:
                    self.add("error", "TAB-COLCOUNT", path, base_line,
                             "row has %d cells but the column spec defines %d (%s)" % (total, ncols, spec),
                             "this produces 'Extra alignment tab'; add a missing \\multicolumn span or drop the extra &")
                elif total < ncols and not multi:
                    self.add("warning", "TAB-COLCOUNT-LOW", path, base_line,
                             "row has %d cells but the column spec defines %d" % (total, ncols),
                             "LaTeX pads the row, but trailing cells are usually a sign of a lost &")
            if ncols >= 5 and not wide_ok:
                self.add("info", "TAB-WIDTH-RISK", path, base_line,
                         "%d-column tabular with no fixed-width column or resize strategy" % ncols,
                         "use p{}/tabularx X columns or \\small before resorting to \\resizebox")

        # CJK support
        has_cjk = any(lo <= ord(ch) <= hi for ch in masked for lo, hi in CJK_RANGES)
        if has_cjk:
            pre = masked.split("\\begin{document}")[0]
            if not re.search(r"\\(usepackage(\[[^\]]*\])?\{[^}]*(ctex|xeCJK|CJKutf8|fontspec)[^}]*\}|documentclass(\[[^\]]*\])?\{ctex)", pre):
                self.add("warning", "ENC-CJK-NOSUPPORT", path, 1,
                         "CJK characters are present but no CJK-capable package/class is loaded",
                         "add \\usepackage{ctex} (pdfLaTeX) or \\usepackage{xeCJK}+fontspec (XeLaTeX)")

    def in_numbered_context(self, masked, pos):
        window_start = max(0, pos - 400)
        window = masked[window_start:pos]
        for env in NUMBERED_ENVS:
            if re.search(r"\\begin\s*\{%s\}" % re.escape(env), window):
                return True
        if re.search(r"\\(sub)*section\*?\s*(\[[^\]]*\])?\s*\{", window):
            return True
        if "\\caption" in window or "\\item" in window:
            return True
        return False

    # ---------- cross-file ----------
    def check_preamble(self):
        """Package-level checks are global: the preamble lives in the main file."""
        if not self.main:
            return
        text, _ = read_text(self.main)
        masked = strip_comments(mask_verbatim(text))
        pkgs = self.file_packages.get(self.main, [])
        idx = pkgs.index("hyperref") if "hyperref" in pkgs else None
        if idx is not None:
            after = [p for p in pkgs[idx + 1:] if p != "cleveref"]
            if len(after) > 2:
                self.add("info", "PKG-HYPERREF-ORDER", self.main, 0,
                         "hyperref is loaded before %d later packages (%s)"
                         % (len(after), ", ".join(after[:4])),
                         "load hyperref late in the preamble; only cleveref/glossaries belong after it")
        loaded = set(pkgs)
        for rule in PACKAGE_RULES:
            pkg = rule["package"]
            if pkg not in self.used or loaded & set(rule["provides"]):
                continue
            where = self.used_first.get(pkg, (self.main, 0))
            self.add(rule["severity"], "PKG-MISSING-" + pkg.upper(), where[0], where[1],
                     rule["message"], rule["hint"])

    def check_crossrefs(self):
        for key, path, ln in self.refs:
            if key not in self.labels:
                self.add("error", "REF-UNDEF", path, ln, key=key,
                         message="\\ref target '%s' does not exist" % key,
                         hint="typo in the key, or the \\label is missing/removed; never 'fix' this by deleting the \\ref")
        used = set()
        for keys, _p, _l in self.cites:
            used.update(keys)
        for key, path, ln in self.refs:
            used.add("ref:" + key)
        for key, (path, ln) in sorted(self.labels.items()):
            if ("ref:" + key) not in used and not self.manifest.get("allow_unused_labels"):
                self.add("info", "LBL-UNUSED", path, ln, key=key,
                         message="label '%s' is never referenced" % key,
                         hint="either add the \\ref or delete the label (informational; no compile impact)")

        bib_keys = {}
        for bib_path in self.bib_files_found:
            text, _ = read_text(bib_path)
            for m in re.finditer(r"@([A-Za-z]+)\s*[{(]\s*([^,\s{}]+)\s*,", text):
                kind = m.group(1).lower()
                if kind in ("comment", "string", "preamble"):
                    continue
                key = m.group(2)
                bib_keys[key] = bib_path
        for keys, path, ln in self.cites:
            for key in keys:
                if key == "*":
                    continue
                if bib_keys and key not in bib_keys:
                    self.add("error", "CITE-UNDEF", path, ln, key=key,
                             message="citation key '%s' is not in any .bib file" % key,
                             hint="check spelling/case; BibTeX keys are case-sensitive")
        if bib_keys:
            for key in sorted(bib_keys):
                if key not in used:
                    self.add("info", "BIB-UNUSED", bib_keys[key], 0, key=key,
                             message="bib entry '%s' is never cited" % key,
                             hint="remove it or cite it; unused entries still appear in some styles")
        for target, path, ln in self.bib_files:
            candidates = [os.path.join(self.root, target), os.path.join(os.path.dirname(path), target)]
            if not any(os.path.exists(c) for c in candidates):
                self.add("error", "BIB-FILE-MISSING", path, ln,
                         "bibliography file '%s' not found" % target,
                         "fix the \\bibliography/\\addbibresource path; the .bbl cannot be produced without it")
        self.bib_keys_all = sorted(bib_keys)
        if self.cites and not self.bib_files and not bib_keys:
            path, ln = self.cites[0][1], self.cites[0][2]
            self.add("info", "BIB-NO-SOURCE", path, ln,
                     "citations are used but no .bib source or \\bibliography is declared",
                     "inline thebibliography is acceptable only for a handful of fixed references")

    def check_template(self):
        if not self.manifest:
            return
        main_text = ""
        if self.main:
            main_text, _ = read_text(self.main)
        masked = strip_comments(mask_verbatim(main_text))
        for item in self.manifest.get("required_commands", []):
            cmd = item.get("command") if isinstance(item, dict) else item
            sev = item.get("severity", "error") if isinstance(item, dict) else "error"
            hint = item.get("hint", "") if isinstance(item, dict) else ""
            if cmd and cmd not in masked:
                self.add(sev, "TPL-MISSING", self.main or self.root, 1,
                         "template requires %s but it is absent from the main file" % cmd, hint)
        for item in self.manifest.get("required_envs", []):
            env = item.get("env") if isinstance(item, dict) else item
            sev = item.get("severity", "error") if isinstance(item, dict) else "error"
            if env and ("\\begin{%s}" % env) not in masked:
                self.add(sev, "TPL-MISSING", self.main or self.root, 1,
                         "template requires the %s environment" % env,
                         "copy the template's skeleton rather than inventing a layout")
        for group in self.manifest.get("required_any", []):
            options = group.get("any_of", []) if isinstance(group, dict) else list(group)
            if options and not any(opt in masked for opt in options):
                self.add("warning", "TPL-MISSING", self.main or self.root, 1,
                         "none of the expected fields present: %s" % ", ".join(options),
                         "check the template's required front matter")

    # ---------- run ----------
    def run(self):
        self.discover()
        if not self.files:
            self.add("error", "PROJ-NO-TEX", self.root, 0, "no .tex file found under the project root",
                     "point --root at the directory that contains the manuscript")
        for path in self.files:
            self.check_file(path)
        self.check_preamble()
        self.check_crossrefs()
        self.check_template()
        self.issues.sort(key=lambda it: (SEV_ORDER[it["severity"]], it["file"], it["line"], it["code"]))
        summary = {
            "errors": sum(1 for i in self.issues if i["severity"] == "error"),
            "warnings": sum(1 for i in self.issues if i["severity"] == "warning"),
            "infos": sum(1 for i in self.issues if i["severity"] == "info"),
            "by_code": {},
        }
        for it in self.issues:
            summary["by_code"][it["code"]] = summary["by_code"].get(it["code"], 0) + 1
        return {
            "tool": "lint",
            "version": "1.0",
            "root": os.path.basename(self.root),
            "main": self.rel(self.main) if self.main else None,
            "files_scanned": [self.rel(p) for p in self.files],
            "bib_files": [self.rel(p) for p in self.bib_files_found],
            "issues": self.issues,
            "labels": {k: "%s:%d" % (self.rel(v[0]), v[1]) for k, v in sorted(self.labels.items())},
            "refs_used": [[k, self.rel(p), l] for k, p, l in self.refs],
            "cite_keys_used": sorted({k for keys, _p, _l in self.cites for k in keys}),
            "bib_keys": sorted(self.bib_keys_all),
            "summary": summary,
        }


def relpath(path, root):
    try:
        r = os.path.relpath(os.path.abspath(path), root)
        return r.replace("\\", "/")
    except ValueError:
        return os.path.basename(path)


def split_top(text, sep):
    """Split on a literal separator at brace depth 0."""
    parts, depth, buf, i = [], 0, [], 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            if text[i:i + len(sep)] == sep and depth == 0:
                parts.append("".join(buf))
                buf = []
                i += len(sep)
                continue
            buf.append(text[i:i + 2])
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
        if text[i:i + len(sep)] == sep and depth == 0 and not sep[0].isalpha():
            parts.append("".join(buf))
            buf = []
            i += len(sep)
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def find_env_spans(masked, env):
    spans = []
    pat = re.compile(r"\\begin\s*\{%s\}|\\end\s*\{%s\}" % (re.escape(env), re.escape(env)))
    open_at = None
    for m in pat.finditer(masked):
        if m.group(0).startswith("\\begin"):
            if open_at is None:
                open_at = m.end()
        else:
            if open_at is not None:
                spans.append((open_at, m.start()))
                open_at = None
    return spans


def iter_tabulars(masked, starts):
    for env in ("tabular", "tabular*", "tabularx", "longtable", "tabulary"):
        pat = re.compile(r"\\begin\s*\{%s\}(?:\s*(?:\[[^\]]*\]|\{[^{}]*\}))*" % re.escape(env))
        for m in pat.finditer(masked):
            head = masked[m.start():m.end()]
            spec_m = re.search(r"\{([^{}]*)\}\s*$", head)
            if not spec_m:
                continue
            spec = spec_m.group(1)
            end_pat = re.compile(r"\\end\s*\{%s\}" % re.escape(env))
            end_m = end_pat.search(masked, m.end())
            if not end_m:
                continue
            yield spec, masked[m.end():end_m.start()], line_of(starts, m.start())


def spec_columns(spec):
    """Return (ncols, has_fixed_width). Understands p{}/m{}/b{}, *{n}{...}."""
    n = 0
    fixed = False
    i = 0
    while i < len(spec):
        ch = spec[i]
        if ch in " \t\n":
            i += 1
            continue
        if ch in "lcrXSPMBDpmb":
            if ch.upper() in ("P", "M", "B") or ch == "X":
                fixed = True
            n += 1
            i += 1
            if i < len(spec) and spec[i] == "{":
                depth, j = 0, i
                while j < len(spec):
                    if spec[j] == "{":
                        depth += 1
                    elif spec[j] == "}":
                        depth -= 1
                        if depth == 0:
                            break
                    j += 1
                i = j + 1
            continue
        if ch == "*":
            m = re.match(r"\*\{(\d+)\}\{", spec[i:])
            if m:
                count = int(m.group(1))
                inner_start = i + m.end()
                depth, j = 1, inner_start
                while j < len(spec) and depth > 0:
                    if spec[j] == "{":
                        depth += 1
                    elif spec[j] == "}":
                        depth -= 1
                    j += 1
                inner = spec[inner_start:j - 1]
                sub_n, sub_fixed = spec_columns(inner)
                n += sub_n * count
                fixed = fixed or sub_fixed
                i = j
                continue
            i += 1
            continue
        if ch in "@!><":
            i += 1
            if i < len(spec) and spec[i] == "{":
                depth, j = 0, i
                while j < len(spec):
                    if spec[j] == "{":
                        depth += 1
                    elif spec[j] == "}":
                        depth -= 1
                        if depth == 0:
                            break
                    j += 1
                i = j + 1
            continue
        if ch in "|{}":
            i += 1
            continue
        i += 1
    return n, fixed


def find_tex_input(root, base, target):
    cands = [target, target + ".tex"]
    for c in cands:
        for r in (base, root):
            if os.path.isfile(os.path.normpath(os.path.join(r, c))):
                return True
    return False


def find_graphic(root, base, target):
    exts = ["", ".pdf", ".png", ".jpg", ".jpeg", ".eps", ".PDF", ".PNG"]
    roots = [base, root, os.path.join(root, "figures"), os.path.join(root, "fig"), os.path.join(root, "images")]
    for r in roots:
        for ext in exts:
            cand = os.path.normpath(os.path.join(r, target + ext))
            if os.path.isfile(cand):
                return cand
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description="Static LaTeX linter (no TeX required).")
    ap.add_argument("--root", default=".", help="project root directory")
    ap.add_argument("--manifest", default=None, help="JSON template manifest of required fields")
    ap.add_argument("--out", default=None, help="write lint.json to this path")
    args = ap.parse_args(argv)
    if not os.path.isdir(args.root):
        sys.stderr.write("lint: root not found: %s\n" % args.root)
        return 2
    result = Linter(args.root, load_manifest(args.manifest)).run()
    payload = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        out_dir = os.path.dirname(os.path.abspath(args.out))
        if out_dir and not os.path.isdir(out_dir):
            os.makedirs(out_dir)
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(payload + "\n")
        s = result["summary"]
        sys.stderr.write("lint: %d error(s), %d warning(s), %d info -> %s\n"
                         % (s["errors"], s["warnings"], s["infos"], args.out))
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
