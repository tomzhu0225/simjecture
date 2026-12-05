---
name: scientific-markdown
description: Format scientific reports, study notes, claim statements, method summaries, and conclusions in clean Markdown with TeX equations and code identifiers.
---

# Scientific Markdown

Use clear, restrained Markdown in study reports (`RESULTS.md`), laboratory
notes, claim statements, and `lab.py` summary fields.

- Format code identifiers, file paths, estimator names, and exact scalar keys
  as inline code (for example, `` `energy_drift` `` or `` `result.json` ``).
- Write inline math as `$R = \mu_1/\mu_{20}$` and display equations between
  `$$` delimiters when equations improve clarity. (When embedding TeX inside a
  JSON string, escape backslashes properly.)
- Use short lists or compact tables to compare controls and outcomes; keep a
  single-sentence claim as plain text rather than forcing headings.
- Use fenced code blocks only for short excerpts explaining an interface or
  equation; keep full scripts and outputs in workspace files.
- Avoid raw HTML—the web interface sanitizes Markdown and renders TeX notation
  as MathML.

Keep estimator names, units, normalizations, sign conventions, measurement
windows, and decision thresholds in machine-readable JSON outputs and `lab.py`
method records alongside your formatted prose.
