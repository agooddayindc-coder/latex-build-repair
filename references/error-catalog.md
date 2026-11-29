# Error catalog

One row per class that `logparse.py` or `lint.py` can emit. `logparse` class
names are lowercase; `lint` codes are uppercase. The `verify` column always means
"rebuild and confirm the class disappears from the new log", never "the file looks
fixed".

Conventions: `<project>` is the case working directory, `<skill>` is the installed
skill directory. Commands use `python3`; if it is absent run
`command -v python3 || command -v python` first.

| Class / code | Log or source pattern | Root cause | Minimal fix | Forbidden shortcut | Verify |
|---|---|---|---|---|---|
| `undefined-control-sequence` | `Undefined control sequence.` + `l.NN \foo` | Macro does not exist: typo, or the defining package is not loaded | Compare with neighbouring macros; if package-provided, add that package to the preamble | Deleting the line or the paragraph that contains it | `<skill>/scripts/build.py --root <project>` then `logparse --strict` |
| `missing-math-shift` | `Missing $ inserted.` | A math delimiter was opened or closed in the wrong place | Close the `$`, or escape a literal `\$`; keep words unchanged | Rewriting the sentence to avoid the formula | Same; the formula must still render |
| `missing-brace` | `Missing } inserted.`, `Extra }`, `Too many }` | Brace group unbalanced; TeX reports where it noticed | Balance the group around the reported line | Adding a `}` at the reported line without checking scope | `lint.py` (BRACE-*) plus rebuild |
| `runaway-argument` | `Runaway argument?` + `File ended while scanning` | A command swallowed the rest of the file | Find the unterminated argument one command earlier and close it | Truncating the file at the error point | Rebuild; check the following section still appears in the PDF |
| `alignment` | `Extra alignment tab has been changed to \cr` | A row has more `&` than the column spec allows | Drop the extra `&`, or use `\multicolumn{n}{...}{...}` for a real span | Deleting the cell's value | `lint.py` TAB-COLCOUNT + rebuild |
| `env-mismatch` | `\begin{X} on input line N ended by \end{Y}` | Environments crossed or one `\end` is missing | Restore the matching `\end{X}`; split merged blocks | Removing the whole environment | Rebuild; the block must still be present |
| `missing-file` | ``File `x.pdf' not found``, ``I couldn't open database file`` | Asset or `.bib` absent at the referenced path | Restore the asset or correct the path | Deleting `\includegraphics` / `\bibliography` | `lint.py` FIG-MISSING / BIB-FILE-MISSING |
| `missing-package` | ``File `x.sty' not found`` | Package absent from the distribution | Confirm availability, install, or replace the feature | Swapping the document class | `kpsewhich x.sty` + record version in `build.json` |
| `PKG-MISSING-<PKG>` | static: a command with a single known provider is used, the provider is not loaded | Preamble misses the package | Add the `\usepackage` line; `apply.py` does it for the packages listed in `lint.PACKAGE_RULES` | Loading a package that may not exist in the target distribution | `lint.py` clears and the command stops being undefined |
| `font-missing` (warn) | ``Font shape `T1/cmss/m/n' undefined`` | Font shape not declared; substitution happened | Declare the family, or use the engine that ships it | Ignoring it when the PDF visibly changed | Compare PDF glyphs before/after |
| `capacity` | `TeX capacity exceeded, sorry [main memory size=...]` | Runaway recursion or extreme nesting | Simplify the recursive macro or nesting | Raising limits as the first response | Rebuild with the default limits |
| `math-syntax` | `Double subscript`, `Missing number, treated as zero`, `Bad math environment delimiter` | Token order or delimiter error in math | Fix order (`x_{i}^{2}`), keep the formula | Dropping the sub/superscript | Rebuild; compare rendered formula |
| `package-error` | `Package x Error: ...` | Wrong option or wrong load order | Read the quoted condition; change one option at a time | Removing the package | Rebuild; check the feature still works |
| `paragraph` | `There's no line here to end`, `Lonely \item` | Structural command outside its list/paragraph | Move it into the right context | Deleting the line break plus surrounding text | Rebuild; list still renders |
| `undefined-reference` / `REF-UNDEF` | ``Reference `x' on page 1 undefined``, `LaTeX Warning: There were undefined references` | No matching `\label`, or aux not yet converged | Add the `\label` at the target or fix the key; rebuild twice | Deleting the `\ref` | `build.json.convergence.criteria.no_undefined_refs` |
| `undefined-citation` / `CITE-UNDEF` | ``Citation `x' undefined``, ``Warning--I didn't find a database entry for "x"`` | Key absent from every `.bib`, or missing entry | Correct the key, or add the entry from supplied metadata | Inventing a plausible reference | `lint.py` CITE-UNDEF cleared + rebuild |
| `multiply-defined-label` / `LBL-DUP` | ``Label `x' multiply defined`` | Two `\label` share one key | Rename one and update all `\ref` sites | Deleting one label and its references | `lint.py` LBL-DUP cleared; check every ref site |
| `overfull` | `Overfull \hbox (12.3pt too wide) in paragraph at lines a--b` | Content wider than the text block | Rephrase, shorten the cell, or widen with `p{}`/`tabularx` | `\resizebox` around a whole table | `logparse` `max_overfull_pt` decreases |
| `underfull` | `Underfull \hbox (badness 10000)` | Too few break points | Rephrase or allow hyphenation | Forcing `\\` everywhere | Rebuild; check line spacing |
| `missing-character` | `Missing character: There is no é (U+00E9) in font ...` | Current encoding lacks the glyph | Load `T1` fontenc, or compile with XeLaTeX/LuaLaTeX + Unicode font | Replacing the character with ASCII | The glyph appears in the PDF text layer |
| `bib-field-missing` | biber `WARN - entry with key 'k' is missing a field 'year'` | Style requires a field the entry lacks | Add the field from source metadata, or change style | Inventing a year/DOI/pages | Rebuild; check the formatted reference |
| `bib-style-unsupported` | BibTeX `Warning--entry type for "k" isn't style-file supported` | `.bst` does not know the entry type | Map to `@misc` without changing metadata | Dropping the entry | Rebuild; reference still appears |
| `rerun` | `Rerun to get cross-references right`, `Label(s) may have changed` | Cross-reference state changed during the pass | Run another pass; do not edit anything | Editing files to "fix" a rerun request | `build.json.convergence.reasons` |
| `fatal` | `Emergency stop.`, `Fatal error occurred, no output PDF file produced` | Consequence of an earlier unrecoverable error | Fix the first hard error only | Treating the fatal line as the root cause | `logparse` marks it `cascaded: true` |
| `tex-other` | any unrecognised `!` line | Unclassified | Read the raw context and classify before editing | Guessing a fix | Manual inspection of `raw` |
| `BRACE-UNCLOSED` | static: `{` never matched | Missing `}` | Close the group before the next section | Adding braces until it compiles | `lint.py` |
| `ENV-UNCLOSED` | static: `\begin{x}` with no `\end{x}` | Missing terminator | Add `\end{x}` at the intended end | Deleting the block | `lint.py` |
| `MATH-DOLLAR-ODD` / `MATH-DISPLAY-ODD` | static: odd `$`, unbalanced `\[ \]` | Delimiter imbalance | Pair the delimiters; prefer `\( \)` | Removing the formula | `lint.py` then rebuild |
| `TAB-COLCOUNT` | static: a row's `&` count differs from the spec | spec typo, or one row typo | All rows agree → extend the spec (`apply.py` does it); one row deviates → delete the cell or widen, author's call | Deleting a cell to silence the warning | `lint.py` clears; the table still shows the same numbers |
| `TAB-WIDTH-RISK` | static: ≥5 columns, no `p{}`/`X` | Table cannot fit the text width | Use `p{}`/`tabularx`, or reduce font | `\resizebox` the table | Visual check of the PDF, `overfull` count |
| `PKG-MISSING-GRAPHICX` | static: `\includegraphics` without `graphicx` | Package not loaded | Add `\usepackage{graphicx}` after confirming availability | Removing the figures | Rebuild |
| `PKG-MISSING-BOOKTABS` | static: `\toprule`/`\midrule` without `booktabs` | Package not loaded | Add `\usepackage{booktabs}` | Replacing rules with `\hline` silently | Rebuild; rules still render |
| `PKG-DUP` | static: same package twice | Copy-paste in preamble | Keep one load with the needed options | Removing both | Rebuild; option clash message gone |
| `PKG-HYPERREF-ORDER` | static: hyperref before later packages | Wrong load order | Move hyperref to the end of the preamble | Removing hyperref | Rebuild; internal links still work |
| `FIG-MISSING` | static: target not found with any extension | Asset absent | Restore or correct the path | Placeholder image | File exists and appears in the PDF |
| `INPUT-MISSING` | static: `\input{x}` / `\include{x}` target absent | Child file missing or path wrong | Restore the child file or correct the path | Deleting the `\input` (silently drops a section) | `lint.py` INPUT-MISSING clears; the child's content appears in the PDF |
| `TPL-MISSING` | manifest: required command/env absent | Template requirement unmet | Add the field using the template skeleton | Copying front matter from another paper | Manifest check clears |
| `ENC-NON-UTF8` / `ENC-BOM` | static: decode failure / BOM | Legacy encoding | Re-save as UTF-8; strip BOM | Deleting accented characters | `lint.py` ENC-* clears |
| `ENC-CJK-NOSUPPORT` | static: CJK text, no CJK package | Wrong engine setup | `ctex` (pdfLaTeX) or `xeCJK`+`fontspec` (XeLaTeX) | Transliterating the text | Rebuild; glyphs render |
| `latexmk-unusable` | stderr: `MiKTeX could not find the script engine 'perl'`, no job `.log` written | `latexmk` is a Perl program: the wrapper exists on PATH but the interpreter does not | Run the manual multi-pass instead (`build.py` probes `latexmk -v` and falls back automatically) | Treating "latexmk exists" as "latexmk works"; reporting a build failure with no log to read | `build.py --no-latexmk --root <project>` writes a real `.log` and a first error |

## Cascade rules used by `logparse.py`

An error is marked `cascaded: true` when any of these holds:

1. it follows an earlier hard error **and** its file is a generated
   `.aux`/`.bbl`/`.toc`/`.out`/`.nav`/`.bcf`;
2. its class is `fatal` and an earlier hard error exists (TeX aborts because the
   previous error was not recoverable);
3. it repeats the same file, line and class as an earlier error;
4. it is a recovery artifact (`missing-brace`, `missing-math-shift`, `alignment`,
   `tex-other`) on exactly the same file and line as an earlier error.

Everything else stays a root cause, even if it appears late in the log. The
distinction matters: a missing figure reported on line 41 is *not* a cascade of a
typo on line 14, and treating it as one hides a real defect.
