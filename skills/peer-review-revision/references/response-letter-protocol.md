# Response-Letter Protocol and LaTeX Template

Follow this protocol whenever initializing, drafting, revising, or auditing a point-by-point response letter across single-round or multi-round journal peer review.

## 1. Round Initialization and Scaffolding

Keep scaffolding strictly separate from content editing:

1. **Initialize from a clean baseline:** Branch the repository, preserve the previously submitted `.tex` and `.pdf` files as immutable baselines, and archive superseded plans or diff outputs from earlier rounds.
2. **Import comments with blank responses:** Populate `response_letter.tex` with every Editor and Reviewer comment and leave every `\textbf{Response:}` block empty until the author reviews the A/B/C triage plan and approves proposed wording.
3. **Do not modify manuscript files during setup:** Round initialization prepares the response skeleton and triage matrix only.
4. **Verify verbatim fidelity programmatically:** Compare extracted reviewer text against the editorial decision letter at zero character diff (aside from cleaned structural chrome described below).

## 2. Verbatim Quoting and Structural Hygiene

- **Reproduce every comment word-for-word:** Quote all substantive editor and reviewer comments verbatim. Once imported, **never modify verbatim reviewer quotes**, even after a major overhaul replaces earlier models or renumbers figure panels; update only author-controlled cross-references inside your replies.
- **Strip redundant leading numbering inside quoted blocks:** When section headings already number items (`Comment 1`, `Comment 2`), remove duplicated leading prefixes (`1.`, `1)`, `(1)`) inside the quoted reviewer box so numbering never appears twice.
- **Strip administrative chrome:** Remove journal submission instructions, portal upload checklists, boilerplate footers, and `"Second Report"` / `"Nth Report"` banners from quoted blocks.
- **Use plain, stable headers:** Follow established multi-round section conventions (`Response to Editor`, `Response to Referee 1`, `General Comments`, `Comment 1`, `Comment 2`, ...). Do not invent descriptive sub-titles on comment headings. Split multi-part editorial preambles or multi-item reviewer evaluation questionnaires into clean `General Comment 1`, `General Comment 2`, etc.
- **Maintain clean visual separation:** Place reviewer comments in a distinct styled environment (for example, a light shaded box or indented italic block) and author replies in plain upright text with uniform spacing (for example, a consistent blank line after every bold `Response:` header). Remove all drafting placeholders, comparison-draft comments, and empty `\vspace` macros before building the final PDF.

## 3. Voice, Pronouns, and Grammatical Agreement

- **Authors are `we`/`our`; individual recipients are `you`/`your`:** Inside every section addressed to an individual editor or referee, write consistently in first-person plural (`we`, `our`) and direct second person (`you`, `your`, `your comment`, `as you correctly noted`). Never slip into third person (`the referee`, `the reviewer`, `their comment`) inside a direct reply block, paying special attention to the opening sentence of each comment (`We thank you for...`, never `We thank the referee for...`).
- **Match grammatical person in shared opening paragraphs:**
  - *Third-person framing (naming recipients):* `"We thank the Editor and the reviewers for their careful reading and constructive suggestions."`
  - *Direct-address framing (salutation):* `"Dear Editor and Reviewers, we thank you for your careful reading and constructive suggestions."`
  - Never mix `"the Editor and reviewers"` with `"your"` in the same clause, or switch between `"you"` and `"the referee"` across consecutive sections once direct address is established.
- **Mirror exact editorial designations:** Check the latest editorial decision letter for how each reviewer is labeled (`the Referee`, `Referee 1`, `Reviewer A`) and match that exact label across the response letter and cover letter.
- **Verify review-history references against the correspondence log:** Never guess or inflate review-round counts or elapsed durations (length checks and routine portal messages are not formal review rounds). Prefer accurate neutral phrasing such as `"through successive revisions"` or `"throughout the review process"`.

## 4. Tense, Citations, and Cross-Document Pointers

- **Use completed tense exclusively:** Before submission, audit every sentence to replace future-tense promises (`"We will revise Section 3..."`, `"We plan to add..."`) with completed past or present-perfect actions (`"We have revised Section 3..."`, `"We added..."`).
- **Never use `\cite{...}` in standalone response letters:** Standalone response files do not share the manuscript's `.aux` numbering. Insert exact compiled reference numbers from the finalized manuscript PDF (`Ref. [14]`, `Refs. [14, 15]`), and re-verify every number after any bibliography addition or reordering.
- **Label Supplemental Material pointers explicitly:** Always distinguish supplement items (`Fig. S2 in the Supplemental Material`, `Section S3 of the Supplemental Material`) from main-text figures and sections so referees never confuse numbering.
- **Never misattribute response-only tests:** If an exploratory diagnostic or sensitivity check appeared only in a prior response letter and was not placed in the manuscript or supplement, refer to it explicitly as `"shown in our previous response"`, never as `"in the Supplemental Material"`.
- **Credit new versus preexisting text accurately:** Explicitly distinguish content that was already present in the prior version from newly added revision content, and credit the specific reviewer comment that prompted each new addition.

## 5. Prose Structure, Summaries, and Self-Containment

- **Prefer continuous prose with `\paragraph{...}` headers over bulleted lists:** For multi-part replies, organize distinct points using neutral `\paragraph{...}` headings over choppy `\item` bullet or enumerated lists. Place any concluding summary sentence outside sub-point blocks so it closes the full comment.
- **Assign each numbered comment a non-overlapping focus:** When two comments touch related themes, keep each reply clearly scoped. Cross-reference closely adjacent comments (`"as detailed in our response to Comment 2 above"`) to eliminate bloat.
- **Keep distant comments self-contained in long letters:** Referees rarely read long response letters linearly from page 1. When a comment refers to an explanation several pages away, state the core takeaway inline before pointing to the other comment so the reply stands on its own.
- **Summarize revisions concisely over pasting huge block quotes:** When a marked-up diff PDF accompanies the resubmission, summarize changes in prose with exact section numbers, subsection titles, and figure panels; omit long word-by-word diffs.
- **Rules when including short verbatim manuscript excerpts:**
  - Quote **main-text** revisions ahead of Supplemental Material revisions, since main-text edits carry stronger evidentiary weight.
  - Never re-quote wording that is already printed verbatim in the reviewer comment box immediately above.
  - Immediately re-sync every quoted manuscript excerpt whenever the underlying main-text prose is edited; verify verbatim parity against the compiled manuscript PDF before uploading.
  - When a corresponding update in the Supplemental Material uses adapted wording in place of the identical sentence, distinguish the main-text quote from `"a corresponding clarification in Section S2 of the Supplemental Material"`.
- **Draft General Comments and the Editor's Summary last:** Write overview replies and the Editor's `"Summary of Major Changes"` only after all numbered point-by-point responses are finalized, so summaries match finished edits with zero mentions of superseded models or discarded assumptions.

## 6. Audience Calibration, Tone, and Restrained Gratitude

- **Split tone by section:** Keep numbered point-by-point replies crisp, objective, and factual. Place genuine, measured appreciation in general opening sections.
- **Keep gratitude restrained, specific, and varied:** Express sincere thanks when critiques led to stronger tests or clearer framing (and consider a brief acknowledgment in the manuscript Acknowledgments when warranted). Avoid effusive, emotionally inflated praise, which feels contrived and undermines scholarly credibility.
- **Watch subtle diction pitfalls:**
  - Replace words carrying negative undertones (`"persistence"` -> `"detailed feedback"` or `"careful reading"`).
  - Never thank a conditional reviewer for `"your positive assessment regarding publication"`; acknowledge their evaluation factually.
  - Vary opening phrasing across consecutive revision rounds and between the Editor and Referee sections so identical sentences are never echoed verbatim.
- **Write editor-decided late rounds for the handling editor:** When a decision letter indicates that the revision will likely be judged by the handling editor without returning to the referee:
  - Make every paragraph fully self-contained with explicit logical connectors so the editor does not need to reconstruct prior-round context.
  - Place concise, specific appreciation prominently in the `Response to Editor` (since the editor may be the sole reader of the final letter).
  - Keep minor compliance replies ultra-concise, and stop re-litigating already-settled debates.
- **Close with a brief, exact-category `Additional Changes` note (when applicable):** If author-initiated proofreading fixes appear in the marked-up diff, close with one short paragraph stating the exact categories (for example, `"minor typographical corrections, symbol formatting, and adjustments to figure citations and captions"`, distinguishing figure citations from captions) and confirming that all scientific results and conclusions remain unchanged. Avoid itemizing minor self-caught edits, which invites unnecessary scrutiny of the diff.

## 7. Compile-Ready LaTeX Response-Letter Template

Use this clean, standalone template. Keep `\cite{}` out of the document and replace compiled reference numbers manually against the final manuscript PDF.

```latex
\documentclass[11pt]{article}
\usepackage[margin=1in]{geometry}
\usepackage[T1]{fontenc}
\usepackage{lmodern}
\usepackage{amsmath,amssymb}
\usepackage{graphicx}
\usepackage{xcolor}
\usepackage[most]{tcolorbox}
\usepackage[hidelinks]{hyperref}

\setlength{\parskip}{0.55em}
\setlength{\parindent}{0pt}

% Distinct visual container for verbatim editor/reviewer comments
\newtcolorbox{reviewercomment}{
  colback=gray!7,
  colframe=gray!45,
  boxrule=0.5pt,
  arc=2pt,
  left=8pt,right=8pt,top=6pt,bottom=6pt,
  breakable
}

% Optional container for brief illustrative main-text revision quotes
\newtcolorbox{revisionquote}{
  colback=blue!3,
  colframe=blue!35!black,
  boxrule=0.4pt,
  arc=1pt,
  left=8pt,right=8pt,top=5pt,bottom=5pt,
  breakable
}

\newcommand{\responsehead}{\noindent\textbf{Response:}\par\medskip}

\begin{document}

\begin{center}
  {\Large\bfseries Point-by-Point Response to Reviewers}\\[0.4em]
  {\large Manuscript Title}\\[0.2em]
  {\normalsize Submitted to Journal Name}
\end{center}

\section*{Response to Editor}

Dear Editor,

We thank you and the reviewers for your careful evaluation of our manuscript and for the constructive guidance provided throughout the review process. We have revised the manuscript and Supplemental Material to address every point raised. Below we summarize the major revisions, followed by our point-by-point responses.

\paragraph{Summary of Major Changes.}
% Draft this paragraph LAST, after all numbered responses are finalized.
% Match scope to finalized figures, main text, and Supplemental Material.

\section*{Response to Referee 1}

\subsection*{General Comments}

\begin{reviewercomment}
% Paste exact verbatim preamble text here; strip portal boilerplate and report headers.
\end{reviewercomment}

\responsehead
We thank you for your thorough assessment and for highlighting the key physical and methodological points that strengthened the revised manuscript.

\subsection*{Comment 1}

\begin{reviewercomment}
% Paste exact verbatim comment here; strip redundant leading "1." or "1)".
\end{reviewercomment}

\responsehead
% Lead immediately with the direct bottom-line outcome and manuscript change.
% Place response figures upfront before detailed technical implementation subsections.

\paragraph{Implementation and Controls.}
% Group technical setup and verification checks under neutral headings.

\paragraph{Manuscript Revision.}
We have revised Section 3.2 (Methods and Results) and updated Fig. 2 (with supporting checks in Fig. S1 of the Supplemental Material) to clarify this point, citing compiled Ref. [12].

\begin{revisionquote}
% Optional: quote short, finalized main-text wording verbatim; sync after every edit.
\end{revisionquote}

\section*{Additional Changes}

During final proofreading, we corrected minor typographical errors, unified symbol formatting, and refined figure citations and captions for consistency across the manuscript and Supplemental Material. None of these adjustments affect the numerical results or scientific conclusions.

\end{document}
```
