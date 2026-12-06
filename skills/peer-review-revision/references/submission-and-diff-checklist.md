# Submission Packaging, Diffs, and Galley-Proof Checklist

Run these operational checklists across baseline preservation, diff generation, cross-document consistency auditing, resubmission packaging, and post-acceptance production proofs.

## 1. Baselines, Version Control, and Diff Workflows

### Git-First Revision Hygiene
- **Branch and checkpoint every round:** Create a dedicated Git branch before major revisions and tag or commit exact submitted snapshots (recording SHA-256 checksums for frozen source files, figures, and data manifests). Rely on Git history; never spawn ad-hoc numbered folders (`v2_final_new`), and prune obsolete previews, screenshots, and temporary bundles once committed.
- **Maintain a single canonical deliverable set:** Edit canonical manuscript files in place under version control; avoid parallel diverged draft copies.
- **Rotate immutable baselines per round:** Preserve the exact previously submitted `.tex` and `.pdf` files as read-only baselines (for example, `main_org.tex`, `SM_org.tex`) for clean tracked-change generation.
- **Keep `.tex` diff hygiene separate from binary `.pdf` noise:** Recompiling PDFs causes Git to report binary `.pdf` changes even when `.tex` sources did not change; inspect `.tex` diffs independently before committing or uploading.

### Marked-Up Diffs (`latexdiff` and Side-by-Side HTML)
- **Automated `latexdiff` builds:** Generate fresh `main_diff.pdf` (and `SM_diff.pdf` when the supplement changed) directly against the preserved prior-round baseline *after* the final `.tex` edit, running cross-reference repair scripts where needed so equation, citation, and figure markers compile without `??`.
- **Skip unchanged Supplemental Material diffs:** When SM is untouched in a round, carry forward the previously submitted SM PDF unchanged and remove stale local SM baseline/diff files; do not regenerate empty diffs.
- **Dark-mode-readable side-by-side HTML diffs for author review:** After substantive prose or multi-model edits (especially when LaTeX stores one paragraph per physical line), generate offline sentence-by-sentence side-by-side HTML diffs comparing (1) original versus revised and (2) external auditor draft versus integrated revision, with word-level highlighting, line numbers, dark-mode-legible high-contrast light body text, clear red/green deletion/insertion styling, and explicit `"moved-only"` tags so structural shuffles are not mistaken for prose rewrites.
- **Optional temporary comparison drafts:** When restructuring a major referee response, placing a proposed draft temporarily above the original in the working source aids visual comparison; strip every comparison draft and comment block before compiling the final PDF.
- **Separate layout/template migration from scientific edits:** When reformatting for a new journal template, verify that abstract, body prose, figure assets, frozen data, and references stay hash-identical aside from float environments and line breaks, followed by automated page-by-page PDF text-equality and layout checks.

### Multi-Layer DOCX / Word Audit Protocol
- **Parse every feedback layer:** Reviewed Word files often mix formal comments, Tracked Changes (`ins`/`del`), manual strikethroughs, colored text, and inline bracketed notes (`[...]`). Extract all layers into one triage table before modifying master files.
- **Never blindly click "Accept All Changes":** Reviewer-annotated drafts frequently contain rough ungrammatical insertions, template examples, stale terminology from an older base file, or unverified factual leads. Apply confirmed edits onto the latest master file and verify factual clues against primary records.
- **Reconcile multi-reviewer snapshot conflicts:** When a second reviewer edits an older snapshot after an earlier reviewer's changes were locked, map every remark against the current baseline, surface direct contradictions explicitly, and ask the author to arbitrate.
- **Trace misplaced annotations and audit style drift:** Propagate general inline annotations placed in adjacent sections to every target table, section, and summary. After manual Word edits, diff paragraph styles against the prior checkpoint to catch accidental style drift (body paragraphs turned into headings, lost indentation, injected spacing, unwanted keep-with-next flags, or dropped superscript citation formatting).

## 2. Four-Way Consistency and Zero-Deletion-Scar Audit

Run this cross-document audit across **Main Text**, **Supplemental Material**, **Response Letter**, and **Cover Letter** before generating final PDFs:

- **Zero deletion scar tissue:** Whenever any experiment, dataset, figure panel, runtime tag, or subsection is deleted or moved, sweep Title, Abstract, Introduction, Methods, Results, Discussion, Conclusion, captions, tables, schematics, SM, bibliography, packaged code READMEs, and Response Letter to eliminate every vestigial mention, stale item count, and orphaned citation. Never mention deleted examples or prior draft history in revised text.
- **Cross-reference preservation and panel-move maps:** Before dropping, splitting, or relocating any figure panel, build a complete reference map across Main Text, captions, SM, and author replies, updating every author-controlled pointer while keeping verbatim reviewer quotes untouched. Preserve semantic LaTeX `\label{...}` keys across reorganizations, and keep original citation keys fixed during multi-reviewer drafting before sequentially renumbering with an explicit old-to-new mapping table upon final integration.
- **Citation co-movement:** Whenever sentences or paragraphs move during restructuring, move every citation strictly together with the exact claim it supports, splitting sentences whenever new unsupported clauses follow a cited statement.
- **Numerical, sign, and unit parity:** Recompute rounded figures, differences, percentages, sampling intervals, and unit conversions directly against frozen data manifests; verify sign conventions, subset versus full-set quantifiers, and simulation durations versus plotted time windows across Main Text, SM, figures, and Response Letter. If a text-only equation sign typo is corrected, explicitly verify and state whether executed code and numerical outputs were unaffected.
- **Response-to-manuscript verbatim sync:** Verify that every revised excerpt quoted in the response letter matches the compiled manuscript PDF character-for-character, every promised edit in every named section was actually applied, and no contested causal assertion conceded in the response letter lingers intact in the Main Text or SM.
- **Multi-round carryover error check:** Verify the exact number of referees in the current round, confirm referee labels match the latest editorial letter, delete any claim calling a prior-round addition "newly added in this revision", and scrub lingering references to panels moved out of the main text.
- **Fresh-eyes desk-screen read:** Read `Cover Letter -> Title -> Abstract -> Figure Captions -> Introduction -> Discussion` sequentially to catch cross-document drift, abstract-versus-results baseline contradictions, duplicate sentences within a paragraph, or abrupt closing topic jumps.

## 3. Resubmission Cover-Letter Hygiene

- **Keep routine resubmission cover letters lean:** Editors and reviewers rely on the Response Letter and marked-up diff; skip elaborate cover-letter salesmanship. If the portal requires cover-letter text on a routine round, write a short, courteous note highlighting the headline revision in plain, intuitive language (`"figures have been reordered to follow the narrative"`, avoiding opaque shorthand) and close with a concise standard suitability statement.
- **Draft from the finalized response letter:** Never recycle stale prior-round cover-letter text without scrubbing outdated round details or copy-paste leftovers from unrelated manuscripts (for example, referencing theorems in a paper without theorems).
- **Preserve multi-round format continuity:** Match prior rounds' salutation, margins, vertical one-item-per-line enclosure list, and compact typed-signature spacing.
- **Strip obsolete boilerplate and list strictly current files:** Remove initial-submission boilerplate (`"not under consideration elsewhere"`, `"no conflicts of interest"`), drop redundant `(diff)` suffixes where already obvious, trim enclosures strictly to files modified or submitted in the current round, and note explicitly when untouched components (such as Supplemental Material) remain unchanged.
- **Verify transfer and disclosure accuracy:** On transfers or resubmissions, disclose prior tracking IDs when applicable, declare companion preprints or related manuscripts under consideration with crisp non-overlap statements, and verify that portal-pasted abstracts match the manuscript verbatim.

## 4. Figure, Build, Visual, and Portal Deliverable QA

### Full-Package Rebuild and Automated Checks
Rebuild **every** submission PDF *after* the final `.tex` edit (clean manuscript, marked-up manuscript diff, clean SM, marked-up SM diff if changed, response letter, cover letter) and verify:

- [ ] **Fresh timestamps:** Every compiled PDF, cover-letter text copy, and source archive is newer than the latest `.tex` edit.
- [ ] **Zero LaTeX/BibTeX defects:** Zero compilation errors, zero `??` unresolved references or citations, zero duplicate labels, zero overfull or severe underfull hbox warnings (including around inline code tokens), and zero oversized float warnings.
- [ ] **Bibliography & ordering hygiene:** 100% bibliography match (`cited_entries == bibliography_entries`), sequential numbering for all figures, tables, and Supplementary Notes/Figures/Tables, and live resolving public code/data repository URLs (no authentication errors).
- [ ] **High-DPI visual page-by-page inspection:** Inspect every rendered page of every PDF at high DPI for blank or clipped pages, orphan/widow layout defects, float-order inversions, figure-caption co-location, overlapping bars/labels, legible typography (`> 6 pt` before manuscript scaling), consistent color-to-meaning semantics, and verified figures regenerated strictly from the current data archive (zero historical-plot version drift).
- [ ] **Clean production source upload (post-acceptance):** Strip commented-out old drafts while keeping essential template comments and verifying the rendered PDF is identical; remove stale diff/markup PDFs from the portal; upload separate figure files in exact caption order alongside clean `.tex`, `.bib`, and `.bbl` files.

### Journal Deliverables, Accessibility, and Portal Preview Parity
- [ ] **Complete venue deliverable bundle:** Check journal requirements for source archive plus embedded-figure PDF, marked-up diff PDF(s), point-by-point response letter, cover letter, highlight / graphical-abstract image (following publisher artwork policies, avoiding disallowed AI-generated cover art), and **Alt-Text accessibility descriptions** for all figures when required.
- [ ] **Portal metadata and SM description scrub:** Confirm portal Title, Abstract, author list/order, Data Availability (clearly distinguishing restricted raw data from public code/input repositories), and SM file descriptions match the finalized `.tex`, scrubbing any previously removed overclaiming terms (such as `"self-consistent"`) from stale portal SM blurbs. If asked about an optional SM-only-references checklist item when none exist, provide a concise two-sentence confirmation in the portal response box.
- [ ] **Portal-compiled preview PDF parity check:** Compare the publisher's compiled preview PDF page-by-page against the local build for page count, figure/caption count and order, reference count and order, unresolved placeholders, equations/accents, and raster parity. Separate benign compiler differences (engine line wrapping, build date, subtle transparency rendering) from genuine content regressions.

## 5. Production Galley-Proof Audit Protocol (Proof 1 and Proof 2)

Typesetting routinely introduces high-impact numerical and bibliographic errors. Treat page proofs as a formal verification gate:

### Mandatory Delivery Rules
- **Return corrections strictly on the formatted page proof:** Submit all edits exclusively through the official production proof web form (never return corrections marked on the earlier copyediting redline).
- **Never re-upload fresh TeX source files during proofing:** Re-uploading a manuscript source archive resets production and delays publication.
- **Pair copy-pasteable text with an annotated proof PDF:** Deliver a clean, copy-pasteable correction list citing exact printed article page and line numbers with verbatim corrected sentences, concise answers to every general and numbered publisher query, and explicit confirmation when Supplemental Material needs no re-upload, paired with an annotated proof PDF highlighting text fixes and metadata additions.
- **Attribute typesetting errors factually:** Reference objective documentary evidence (submitted manuscript, supplement, copyediting redline) without defensive or blaming language.

### Proof 1 Line-by-Line Verification Checklist
Audit every page against the accepted manuscript source, Supplemental Material, and copyediting redline:

- [ ] **Numerical exponents and magnitudes:** Check every printed exponent and order of magnitude (typesetting can silently corrupt values such as $10^{10}$ into $10^8$).
- [ ] **Math symbols and typography:** Verify every inequality sign, minus sign versus en-dash range, math parenthesis/delimiter, coordinate-plane label, unit, and equation numbering.
- [ ] **Prose glitches:** Catch hyphenation artifacts, duplicated syllables, dropped words, and accidental copyeditor wording shifts that alter scientific meaning.
- [ ] **Author and institutional metadata:** Verify every author's spelling, order, diacritics, affiliation links, corresponding contact email, and funding registry IDs and grant numbers (flagging completeness for corresponding-author sign-off).
- [ ] **References and DOIs:** Verify proper-noun and software-name capitalization in references, reference numbering parity, and 1-to-1 live DOI target resolution.
- [ ] **Unambiguous closure:** Omit requests for extra proofing rounds when corrections are clear and self-contained.

### Proof 2 Sign-Off Checklist
- [ ] **Item-by-item verification:** Check every Proof 1 correction and metadata addition against Proof 2 to confirm accurate incorporation with zero layout regressions.
- [ ] **Never issue an unqualified sign-off with missing items:** Verify externally authenticated metadata (such as author ORCID links). If a non-blocking metadata item (for example, pending coauthor ORCID email authentication) remains unresolved after checking publisher requirements, either resolve it or obtain explicit author approval authorizing publication to proceed without stalling scientific release.
