# Workflow, decision rules and budget

This file is the operating manual behind `SKILL.md`. It assumes the platform
contract: `/input/case.json`, work in `/app/work`, deliverables in `/app/output`,
900 s, 64 model requests, 16 384 tokens per response.

## Phase plan and budget split

| Phase | Wall clock | Model calls | Output | Stop condition |
|---|---|---|---|---|
| 0. Intake | 30 s | 1–2 | note of template, engine hints, file inventory | main file identified |
| 1. Static lint | 60 s | 1 | `lint.json` | summary read, top errors triaged |
| 2. Build | 300 s | 1–2 | `build.json` | converged, failed, or deadline |
| 3. Log triage | 90 s | 1–2 | `log.json` | first root cause named |
| 4. Repair loop | 300 s | 6–12 | edited sources + `changes.json` | convergence proven or budget exhausted |
| 5. Guard + report | 120 s | 1–2 | `result.json` | contract fields present |

Cumulative budget is 900 s. `build.py --deadline N` receives **only the build
slice** (default 300 in the workflow, 900 if the caller passes nothing), so it can
never eat the reporting budget. If a phase overruns, cut the *cosmetic* stage
first, never the evidence stage.

## Phase 0 — intake

1. Read `case.json` for `case_id`, `output_contract`, and any template manifest.
2. List the tree; find `\documentclass`. If several candidates, prefer the one
   with `\begin{document}` and `\end{document}`.
3. Record: engine hints (`% !TeX program`), bibliography backend, class name,
   number of `\input`/`\include` children, whether `figures/` exists.
4. If the case ships a `.log` from a previous run, parse it before building —
   it is free evidence.

Decision rule: if the tree has no `\documentclass` anywhere, this is a fragment
case. Report it as such; do not invent a main file.

## Phase 1 — static lint (always runs)

`lint.py` answers questions that do not need TeX:

- is the structure sound (braces, environments, math delimiters)?
- do `\label`/`\ref`/`\cite` agree with each other and with the `.bib`?
- do table rows match their column specs?
- are referenced files present?
- is the encoding and CJK setup coherent?
- are template-required fields present (only if a manifest was supplied)?

Decision rules:

- **Any `error` in BRACE/ENV/MATH/DOC classes** → fix before building. A build
  with unbalanced braces produces a log whose first error is meaningless.
- **`error` in LBL/REF/CITE classes** → these compile but are wrong output; put
  them in the convergence stage, not the blocking stage.
- **`info`** → never fix during the loop; they are reported and suppressed.

## Phase 2 — build with explicit rounds

Preferred command:

```
latexmk -pdf -interaction=nonstopmode -file-line-error main.tex
```

Fallback when latexmk is absent:

```
pdflatex -interaction=nonstopmode -file-line-error main.tex
bibtex main            # or: biber main
pdflatex -interaction=nonstopmode -file-line-error main.tex
pdflatex -interaction=nonstopmode -file-line-error main.tex
```

Do **not** pass `-halt-on-error` while repairing: you want every independent
error in one log, not one error per run. Do not add `-shell-escape` unless the
template genuinely needs it (minted, svg); record that decision.

Round accounting (all written to `build.json.rounds[]`):

| Field | Why it matters |
|---|---|
| `command` | reproduction: another person runs exactly this |
| `returncode` | exit 0 is necessary but not sufficient |
| `seconds` | budget attribution |
| `log`, `log_sha256` | evidence the diagnosis belongs to this round |
| `pdf_exists` | guards against "converged but no artifact" |
| `rerun_required` | whether another pass is informationally useful |
| `aux_sha256`, `bbl_sha256` | the actual convergence signal |
| `diagnosis.errors_hard` / `errors_cascaded` | before/after numbers for the report |

## Phase 3 — log triage

Order of operations:

1. `first_error` — this is the only item you are allowed to treat as *the* cause.
2. `errors[]` where `cascaded == false` — additional independent defects.
3. `warnings[]` — convergence (refs/cites) and cosmetic (boxes/glyphs).
4. `summary.by_class` — a histogram tells you whether you are in a syntax storm
   (many `missing-brace`) or a content problem (many `undefined-reference`).

Rules:

- Never fix an error whose `caused_by` points at an earlier error.
- A `.aux`/`.bbl` error almost always means the previous run wrote a broken
  generated file; delete only the generated file, never the source.
- If `first_error.file` is `.aux`, look at the line it quotes: it is usually a
  `\section{...}` from your source echoed into the aux. The real file is the one
  named in the quoted line.

## Phase 4 — repair loop

For each plan item, in `fixplan` order:

1. Read the surrounding 5 lines of the location, not just the line.
2. Apply the smallest edit that satisfies `minimal_edit`.
3. Rebuild. Compare `errors_hard` before/after.
4. If the count did not drop, revert the edit and re-plan; do not stack a second
   guess on top of the first.
5. If `needs_human` is true, stop and record the decision instead of guessing.

Batching rule: at most one *class* of change per round, and never a preamble
change together with a body change. A preamble change can alter line breaking
everywhere, so it needs its own clean rebuild.

### When a fix is allowed to touch prose

- allowed: rephrasing a sentence that overflows the margin, as long as numbers,
  symbols and claims are unchanged;
- not allowed: dropping a clause, a citation, a table row, a figure or an
  equation to reduce warnings;
- not allowed: replacing a symbol with a similar-looking one to dodge a font
  error;
- not allowed: `\resizebox`/`\scalebox` around a table to hide overflow.

## Phase 5 — convergence, guard, report

Convergence is a conjunction, not a feeling:

```
converged = exit0 ∧ pdf ∧ ¬rerun ∧ ¬undefined_refs ∧ ¬undefined_cites
            ∧ aux_stable ∧ bbl_stable
```

`aux_stable` needs two rounds to evaluate. A document with no cross-references at
all may converge in one round; the code records that shortcut explicitly in
`convergence.reasons` so it is auditable.

Then run the guard on every edited file pair. A guard blocker means the "fix"
deleted content: revert and re-plan.

Finally `report.py`. Two fields decide the reviewer's trust:

- `compile_evidence.errors_before/errors_after` — the actual delta;
- `uncertainty` — what you could not verify. Empty uncertainty on a
  `missing_runtime` run is a red flag, not a virtue.

## Decision table

| Observation | Action | Never |
|---|---|---|
| First error in `.aux` | Delete generated files, rebuild once, then re-read | Edit the `.aux` |
| `errors_hard` unchanged after an edit | Revert, re-plan, inspect context | Apply a second speculative patch |
| Only `undefined-reference` remains | Rebuild twice, then check label existence | Delete the `\ref` |
| Only `overfull` remains | Rebalance columns or rephrase | Scale the table down |
| Template field missing | Add from the template skeleton | Copy another paper's front matter |
| Missing package | Confirm, install, record version | Swap the document class |
| Same key cited twice with different spellings | Fix the key and check the bibliography entry | Cite both spellings |
| Deadline within 60 s | Stop, write `partial`, list what is unverified | Skip the guard to save time |

## Degradation matrix

| Missing capability | Degraded behaviour | Status |
|---|---|---|
| TeX engine | static-only evidence, explicit `plan` of commands | `missing_runtime` |
| latexmk | explicit engine/bib sequence | still `complete` if converged |
| bibtex/biber | report `undefined-citation` as unresolved | `partial` |
| `.log` after a run | round marked `present: false` | `partial` |
| `.bib` file | citations reported, not resolved | `partial` |
| writing permission for PDF | `failed`, reason recorded | `failed` |
| case.json | `case_id: unknown`, contract empty, note added | `partial` |

## Evidence checklist before submitting

- [ ] `result.json` exists, parses, keeps `case_id` and every contract key.
- [ ] `status` matches reality (`missing_runtime` is not `complete`).
- [ ] `build.rounds[]` has at least one entry when an engine existed.
- [ ] `compile_evidence.first_error` names file and line, not just a message.
- [ ] `errors_before > errors_after` (or both zero with a reason).
- [ ] `build.tool_versions` records engine and `kpsewhich` first lines.
- [ ] `artifacts[]` hashes cover the PDF and the edited sources.
- [ ] `uncertainty[]` is non-empty when anything was skipped.
- [ ] Guard ran on every edited file and passed.
- [ ] No absolute path from the author's machine appears in any shipped file.
