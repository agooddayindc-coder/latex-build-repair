# broken-article: planted defects (for reviewers)

This project is intentionally wrong. Nothing here is a real paper. The demo
only reads it; no file is modified.

| # | Where | Planted defect | Which tool should catch it | Expected code / class |
|---|-------|----------------|----------------------------|-----------------------|
| 1 | `main.tex` | `\citet` / `\citep` used but natbib is not loaded | TeX at compile time (not lint) | `undefined-control-sequence` |
| 2 | `main.tex` | `\citep{ghost2020}` has no entry in `refs.bib` | lint + BibTeX | `CITE-UNDEF` / `undefined-citation` |
| 3 | `main.tex` | `\usepackage{graphicx}` missing although `\includegraphics` is used | lint | `PKG-MISSING-GRAPHICX` |
| 4 | `sections/method.tex` | `\tExtbf` typo | TeX at compile time | `undefined-control-sequence` |
| 5 | `sections/method.tex` | `\label{sec:intro}` duplicates the one in `main.tex` | lint + LaTeX | `LBL-DUP` / `multiply-defined-label` |
| 6 | `sections/method.tex` | `figures/flow` does not exist | lint + TeX | `FIG-MISSING` / `File ... not found` |
| 7 | `sections/method.tex` | tabular has 4 columns, last row has 5 cells | lint + TeX | `TAB-COLCOUNT` / `Extra alignment tab` |
| 8 | `sections/results.tex` | `$R = 0.42` opens math and never closes it | lint + TeX | `MATH-DOLLAR-ODD` / `Missing $ inserted` |
| 9 | `sections/results.tex` | `\begin{itemize}` is never closed | lint + TeX | `ENV-UNCLOSED` |
| 10 | `sections/results.tex` | `\ref{fig:missing}` has no label | lint + LaTeX | `REF-UNDEF` / `Reference ... undefined` |
| 11 | `sections/results.tex` | 6-column tabular without `p{}`/`X` | lint | `TAB-WIDTH-RISK` |
| 12 | `refs.bib` | `chen2021`, `dataset2018` are never cited | lint | `BIB-UNUSED` |

Expected lint totals (as shipped, `python3 scripts/lint.py
--root examples/broken-article`): **8 errors, 0 warnings, 6 infos**. The exact
codes are asserted by `python3 examples/demo.py --check`. Adding
`--manifest template-manifest.json` adds one `TPL-MISSING` warning (keywords),
which is also asserted.

Why some defects are compile-time only: a static checker cannot know which
macros a document class defines. That is exactly why the skill pairs lint with
the log parser instead of pretending static analysis is sufficient.
