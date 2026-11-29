---
name: latex-build-repair
description: >
  Compile-fix loop for LaTeX manuscripts with evidence at every step. Use when a
  .tex project must build under a specific template, when a .log reports errors
  such as "Undefined control sequence", "Missing $ inserted", "Extra alignment
  tab", "File ... not found" or "Runaway argument", when citations/references
  stay undefined after multiple passes, when overfull boxes or missing glyphs
  block submission, or when a build must be reproducible on another machine.
  Detects main file, engine and bibliography backend; records every compile
  round; separates the first root cause from cascade noise; produces an ordered
  repair plan with blast radius and a deletion guard; writes result.json that
  keeps the case output_contract intact. Works without TeX by falling back to
  static checks, and never fabricates a successful build.
---

# latex-build-repair

A repair loop for LaTeX projects that must end in **compilable, editable source**
plus **evidence** that another person can replay. It is not a "run pdflatex and
paste the error" wrapper: it computes a root-cause chain, decides whether the
build actually converged, and refuses to buy a green build with deleted content.

## When to use it

Trigger on any of these:

- a `.tex` tree has to build under a journal/conference/thesis template;
- a `.log` shows a hard error and you need the *first* cause, not the seventh line;
- references or citations are still `??` after two passes;
- a table overflows, a glyph is missing, a font is substituted;
- someone must rebuild your PDF and get the same artifact;
- a manuscript was moved into a template and must keep its required fields.

Do **not** use it to write the paper's science, to invent references, or to
"make it compile" by removing failing content.

## Platform execution contract

| Item | Value |
|------|-------|
| Case input | `/input/case.json`, `task.md`, `environment/resources.yaml` |
| Working dir | `/app/work` |
| Deliverables | `/app/output`, must contain `result.json` |
| `result.json` | keeps `case_id` and **every** field of `output_contract` |
| Budget | 900 s wall clock, 64 model requests, 16384 tokens per response |
| Skill resources | ≤ 50 UTF-8 text files, ≤ 500 KB each, ≤ 2 MB total, no symlinks |

Budget discipline: the build gets at most ~60 % of the wall clock. If the
deadline is close, stop starting new rounds, emit `status: partial` and say what
was not verified. A partial result with honest limits scores better than a
fabricated `complete`.

All commands below use `python3`. If `python3` is not on PATH, run
`command -v python3 || command -v python` first and use the interpreter it
prints. Nothing here needs third-party Python packages or network access.

## Seven-step workflow

### 1. Intake (≤ 60 s)

```bash
python3 scripts/lint.py --root /app/work --out /app/output/lint.json
```

Read `lint.json.summary` first. It tells you whether the defect is structural
(unbalanced brace/environment), semantic (label, citation, column count) or
cosmetic. Lint runs without TeX, so it also works when the image has no engine.

If the case supplies a template manifest, pass it: `--manifest template.json`.
The manifest is a list of required commands/environments, not a hard-coded
journal name.

### 2. Build with rounds (≤ 300 s)

```bash
python3 scripts/build.py --root /app/work --out /app/output/build.json --deadline 300 --max-rounds 4
```

What it decides, and records why:

- **engine** — `% !TeX program` magic comment, then `fontspec`/`xeCJK`/
  `unicode-math`/`polyglossia` (⇒ XeLaTeX), then fallback pdfLaTeX;
- **bibliography backend** — `\addbibresource`/`\printbibliography` ⇒ biber,
  `\bibliography` ⇒ bibtex;
- **runner** — `latexmk -pdf -interaction=nonstopmode -file-line-error` when
  present, otherwise an explicit `engine → bib → engine → engine` sequence.

Each round records command, exit code, seconds, log path, log hash, whether a PDF
exists, whether the log still asks for a rerun, and the aux/bbl hashes.

### 3. Read the log, not the list (≤ 120 s)

```bash
python3 scripts/logparse.py --log /app/work/main.log --out /app/output/log.json
```

`first_error` is the first *hard* error. Everything after it that is an
`Emergency stop`, a `Fatal error`, the same line again, or fallout in a
generated `.aux`/`.bbl` is marked `cascaded: true` with `caused_by`. Fix the
root cause; ignore the numbered noise.

`.blg` files are parsed too (BibTeX `Warning--`, biber `WARN -`/`ERROR -`). The type is decided by content, not by extension, so a bibliography log renamed to `.blg.txt` still parses as biber/bibtex.

### 4. Plan, don't patch blindly (≤ 120 s)

```bash
python3 scripts/fixplan.py --lint /app/output/lint.json --log /app/output/log.json \
    --build /app/output/build.json --out /app/output/fixplan.json
```

Items are ordered **blocking → convergence → cosmetic**. Every item carries
`root_cause`, `minimal_edit` (a description, not an applied change), `risk`,
`blast_radius` (which files and which `\ref` sites are affected), `verify`, and
`needs_human`.

Apply one item at a time, smallest edit first. After each edit rebuild; do not
batch unrelated fixes, because one of them may be the cause of the others.

### 5. Prove convergence, then guard the diff (≤ 180 s)

A build is stable only when **all** hold:

1. exit code 0;
2. a PDF exists;
3. the log no longer asks for a rerun;
4. no undefined reference or citation remains;
5. `.aux` (and `.bbl` when a bibliography is used) is byte-identical to the
   previous round.

`build.json.convergence.criteria` lists each check with its boolean, so the
verdict is auditable rather than asserted.

```bash
python3 scripts/fixplan.py --lint /app/output/lint.json \
    --guard /app/work/before.tex /app/work/after.tex --out /app/output/guard.json
```

The guard fails (exit 2) when an edit drops citations, `\ref`s, figures, tables,
equations, labels, or more than 10 % of the body text. This is the machine-
checkable version of "don't delete content to pass the build".

### 6. Apply the mechanical subset (≤ 120 s)

Diagnosis is not a deliverable. Five classes can be fixed without guessing what
the author meant, and only these are attempted:

| Class | What the script writes |
|-------|------------------------|
| `PKG-MISSING-<PKG>` (graphicx, booktabs, natbib, hyperref, xcolor, siunitx, amsmath, amssymb, multirow, bm, tabularx, longtable, makecell) | one `\usepackage{...}` line in the preamble; `hyperref` is placed after the other packages |
| `undefined-control-sequence` with a token | replaces the token when exactly one known command is one keystroke away (`\tExtbf` → `\textbf`); case-only differences are `high` confidence, transpositions `medium` |
| `TAB-COLCOUNT` where **every** row agrees and the spec disagrees | appends the missing column letters to the spec (`{lrr}` → `{lrrr}`) |
| `LBL-DUP` | renames the **shadowed** label; keeps the definition every `\ref` already resolves to |
| `ENV-UNCLOSED` | one `\end{...}` before `\end{document}` or at end of file |

```bash
python3 scripts/apply.py --root /app/work --lint /app/output/lint.json \
    --log /app/output/log.json --build /app/output/build.json \
    --verify --out /app/output/apply.json
```

Rules enforced in code, not prose:

- **no line of content is ever deleted** — the guard compares the diff and rejects
  any deletion or any rewritten line whose only allowed change is a label token;
- every change is recorded with file, line, before and after;
- when `--verify` is given, the project is rebuilt; if hard errors increase or a
  new error class appears, files are restored from `.apply-backup/` and `status`
  becomes `rolled_back`.

`TAB-COLCOUNT` hides two different faults. When every row agrees and only the spec
disagrees, the spec is the typo and it is fixed. When the spec matches most rows and
one row deviates, the answer depends on what the author meant — delete the extra
cell or widen the table — so the row is reported in `advisories` with its line
number and the two options, and nothing is rewritten.

The typo table only *suggests*: a token that is a real command is never touched,
and a token with two plausible neighbours is reported rather than rewritten. The
package list is a table, not a chain of `if`s: adding a row in
`lint.PACKAGE_RULES` both reports the problem and makes `apply.py` able to fix it.
Only commands with a single known provider are listed — a command several packages
define is reported as unsupported rather than guessed at.

Renames carry `needs_human: true`: keeping the later definition preserves current
`\ref` targets, but if the earlier one was the intended target, the two names
must be swapped by hand. Everything outside these three classes belongs to the
agent or the author — `apply.py` will not touch it.

### 7. Report (≤ 60 s)

```bash
python3 scripts/report.py --case /input/case.json --build /app/output/build.json \
    --lint /app/output/lint.json --plan /app/output/fixplan.json \
    --apply /app/output/apply.json --log /app/output/log.json \
    --outputs-dir /app/output --out /app/output/result.json
```

`result.json` copies every `output_contract` field verbatim. If a skill field
would collide with a contract key, the contract wins and the skill value moves
to `skill_fields` — never a silent overwrite.

## Output fields

| Field | Meaning |
|-------|---------|
| `case_id` | echoed from the case input |
| `status` | `complete` / `partial` / `missing_runtime` / `failed` |
| `status_reason` | one sentence, machine-selected |
| `build` | engine, version, backend, commands, rounds, packages, artifact hashes |
| `compile_evidence` | first error, errors before/after, convergence criteria and reasons, cascades suppressed |
| `changes` | applied edits (file, line, before/after summary, basis) — filled from `--changes` |
| `lint_summary` | counts and `by_code` histogram |
| `pending_fixes` | what remains, with `needs_human` count |
| `sources` | every input/output file with sha256 |
| `uncertainty` | what could not be verified and why |
| `artifacts` | deliverable files with size and sha256 |
| `policy_compliance` | the four hard constraints plus the guard result |

## Example session (synthetic — not an official case result)

Trimmed real output of `python3 examples/demo.py` on the bundled broken project.
The project has no TeX available here, which is why the build degrades:

```
[1/5] build.py --dry-run
      status=missing_runtime runner=none engine=pdflatex(magic comment in the main file) bib=bibtex
      next commands: pdflatex -interaction=nonstopmode -file-line-error main.tex ; bibtex main ; ...
      static preflight: 8 error(s), 0 warning(s)
```

```
[3/5] logparse.py x7
      undefined-control-sequence.log   kind=latex  hard=2 cascaded=5 warn=0 rerun=False
        first: undefined-control-sequence at sections/method.tex:14 - Undefined control sequence.
```

```
[4/5] fixplan.py
      19 item(s): 8 blocking, 5 convergence, 6 cosmetic; 3 need a human
        FIX-003 [blocking] sections/method.tex:14 the macro name is unknown: usually a typo, or a macro
             edit: compare the token against neighbouring commands; if it belongs to a package, load ...
```

```
report: status=missing_runtime, contract_fields=4, artifacts=14
```

(The counts above come from the bundled six-project fixture set merged into one
plan, so 19 items is larger than any single project would produce.)

Note the honesty: no engine was found, so the status is `missing_runtime`, not
`complete`, and `compile_evidence.available` is `false` with a reason.

## Guardrails (enforced in code, not just prose)

1. **Never delete content to pass the build.** The guard checks citations, refs,
   figures, tables, equations, labels and body length.
2. **Never switch document class or engine to dodge one error.** Report it as a
   decision instead; changing engine changes font metrics and line breaking.
3. **Never load a package that has not been confirmed available.** Such items are
   `needs_human: true`, and the version must be recorded in `build.json`.
4. **Stop when the fix changes meaning.** Numbers, symbols, claims and
   attributions are human decisions; the plan says so and halts.

## Limitations and failure handling

| Situation | Behaviour |
|-----------|-----------|
| No TeX engine | `missing_runtime`; lint, logparse, fixplan and report still run |
| `latexmk` on PATH but unusable (e.g. missing perl) | `latexmk -v` is probed first; on failure the manual multi-pass runs and `runner_reason` records why. Never reports "failed" without a log |
| No PDF produced | `failed`; never reported as complete |
| PDF exists but errors remain | `partial` with the remaining hard-error count |
| Deadline reached | stops before the next round, `partial`, reason recorded |
| Log missing or empty | diagnosis marked `present: false`; round still recorded |
| Unparseable log line | kept verbatim in `message`; class becomes `tex-other` |
| Template field unknown | reported via manifest only; no journal names are hard-coded |
| Binary asset genuinely absent | reported; the plan says "restore or correct the path", never "delete the figure" |

The static linter cannot know which macros a class defines, and the log parser
cannot know which error a human would call "the real one" in every project. That
is why the two are separate tools whose outputs are merged with explicit
evidence, instead of one tool pretending to be complete.

## Files

```
SKILL.md                     this contract
README.md                    Chinese usage guide
references/error-catalog.md  error class -> root cause -> minimal fix -> forbidden -> verify
references/workflow.md       phases, decision rules, budget split, degradation matrix
scripts/build.py             orchestrator, rounds, convergence, fingerprint
scripts/logparse.py          .log / .blg -> structured JSON + cascade marking
scripts/lint.py              static checks, no TeX required
scripts/fixplan.py           ordered plan, blast radius, deletion guard
scripts/apply.py             applies the three mechanical classes, with rollback
scripts/report.py            result.json with contract preservation
scripts/audit.py             resource caps, encoding, path leakage self-check
scripts/selftest_build.py    fake-engine test of round/convergence/failure verdicts
scripts/selftest_apply.py    no-TeX test of apply planning, guard and rollback
examples/demo.py             offline end-to-end demo (--check asserts outcomes)
examples/broken-article/     project with 12 deliberately planted defects
                             (includes template-manifest.json as a manifest example)
examples/sample-logs/        4 .log + 3 .blg.txt fixtures in real TeX format
                             (the .txt suffix is required: the platform rejects .blg)
```

Version 1.0. No network, no third-party packages, no bundled binaries.
