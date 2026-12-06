# English Academic Prose Hygiene & Style Bans

Use this reference when drafting, revising, or auditing English-language manuscripts, abstracts, figure captions, supplementary material, response letters, and technical notes.

## 1. Hard Punctuation, Rhythm, and Syntax Rules

### Zero Em-Dashes (`---` / `—`)
- **Zero-tolerance ban:** Never emit LaTeX `---` or Unicode `—` in main text, abstracts, captions, tables, appendices, cover letters, CVs, or peer-review response letters. Run a post-edit grep check verifying `0` em-dash occurrences.
- **Permitted dashes:** Keep en-dashes (`--` / `–`) for numeric ranges (`2.5–5.4 mm`, `Eqs. (1)–(3)`) and compound modifiers (`second-order`, `short-pulse`). Replace mathematical minus signs accidentally typed as hyphens in numeric ranges with range en-dashes.
- **Clean replacements:** Break em-dash clauses using commas, colons, semicolons, or separate sentences. Never swap an em-dash mechanically into a cluttered parenthetical aside.

### Non-Increasing Parentheses `()` Budget
- Reserve parentheses for mathematical expressions, equation and subpanel references matching venue house style (`Fig. 6(a)–(c)`), and first-use acronym definitions that actually recur in the text.
- During any revision or polishing pass, keep the total prose `()` count flat or decreasing. Never introduce net new parentheticals without author approval.
- Keep figure captions completely free of prose parentheticals. Fold inline parameters, sample timings, cohort notes, and asides into direct clauses or standalone sentences.
- Remove nested parentheses `(... (...))` and drop one-off acronyms that are never reused, especially inside abstracts.

### Sentence Length, Comma Ceiling, and Paragraph Rhythm
- **One-comma default ceiling:** Target at most one comma per prose sentence outside mathematics and thousands separators. Aim for direct forward-flowing sentences of roughly 15–25 words.
- **Split overloaded run-ons:** When a single 50–95 word sentence packs experimental ordering, clock scope, baseline comparison, and statistical uncertainty together, split it into crisp sequential sentences carrying one clear point each.
- **Avoid choppy staccato and monolithic walls:** Do not replace fluent prose with robotic 5-word stubs (`We did X. It did Y. This did Z.`). Break monolithic 250–340 word technical or supplementary blocks logically by benchmark, case, or stage, and weave stranded one-sentence paragraphs back into their parent argument.
- **Vary sentence architecture:** Eliminate consecutive identical sentence openings (such as six of eight sentences beginning with `In ...`) and break repetitive `Subject + Verb + 3-item list` cadence across neighboring sentences.
- **Mechanical punctuation hygiene:** Replace slash word pairs (`inward/outward`) with conjunctions (`inward and outward`). Check punctuation after display equations so a sentence continuing in lowercase (`where ...`) is never preceded by a stray period. Remove accidental double spaces, double articles, and capital letters immediately after colons introducing incomplete clauses. Use formal prepositions (`discussion of`, not `discussion on`).

## 2. Structural & Lexical AI-Cliché Kill List

Diagnose structural monotony first. AI prose clichés usually emerge when text patches over missing logical arcs, cold-starts into raw numbers, or repeats a canned paragraph skeleton.

### Structural Patterns to Dismantle
1. **The 5-part AI paragraph chassis:** Watch for paragraphs following `aphorism/slogan opener ("X can pass while Y fails")` -> `stacked contrast` -> `theatrical 5-word stub ("Yet X hides critical blind spots")` -> `suspense-colon reveal ("located the cause:")` -> `moralizing textbook closer ("must therefore satisfy...", "offers a repeatable pathway...")`. Rewrite directly around the observed mechanism and evidence.
2. **Formulaic contrast & summary templates:** Ban `"rather than"` as a stylistic crutch across manuscripts. Cut `"X, not Y"`, `"Not because X. Because Y."`, `"not only ... but also"` crutches, and summary formulas like `"Taken together, X and Y indicate that the primary bottleneck is rarely A, but rather maintaining [abstract phrase]: B, C, and D"`.
3. **Symmetrical binary scaffolds & mechanical bridges:** Remove overly neat pairings (`"On the mathematical end ... On the physical end ..."`, `"Outside X ... / Inside X ..."`), escalating teasers (`"A subtler error arises when..."`), repetitive `X: Y` colon-list summaries, theatrical Q&A subheadings, and clunky section bridges (`"Whereas Section A relies on..., Section B therefore uses..."`, `"Further details supporting Fig. X are as follows."`).
4. **Inanimate teleological openers:** Replace purpose-clause infinitives attached to inanimate tools with active human subjects.
   - *Bad:* `To document empirically how the drift behaves, a deterministic script scanned all logs.`
   - *Clean:* `We audited all run logs with a deterministic script to measure the drift.`
5. **Trailing participial glosses:** Cut bolted-on `-ing` commentary tails (`", providing workflow-level evidence for..."`, `", while preserving..."`, `", raising an open question about..."`). Convert genuine technical facts into a semicolon clause or a clean next sentence; delete pure commentary.
6. **Non-contrasting `, while`:** Readers parse `, while` as contrast (`whereas`) and recognize its overuse as an AI cadence tell. Use `, and` or separate sentences when presenting parallel facts.
7. **Cross-document boilerplate cloning & synonym cycling:** Never copy-paste identical workflow summary sentences across the Cover Letter, Abstract, Introduction, and Discussion. Fix one canonical noun per technical concept; do not cycle synonyms (`errors` / `catches` / `defects` / `anomalies` for the same set).

### Lexical Kill List & Clean Replacements

| Flagged Pattern / Cliché | Category | Clean Scientific Replacement |
|---|---|---|
| `delve`, `tapestry`, `testament`, `pivotal`, `paramount`, `underscores`, `paradigm` | LLM stock hype | Concrete technical verb or noun (`examine`, `evidence`, `central`, `shows`, `framework`) |
| `Crucially,`, `Notably,`, `Equally important,`, `Viewed more broadly,` | Filler intensifiers | Delete opener; let the quantitative claim lead directly |
| `remains an open next step`, `offers a repeatable pathway`, `provides a direct route to` | Canned textbook closers | Stop on the concrete finding, or state the exact open measurement |
| `pitfalls`, `pin down`, `buys in practice`, `Built atop`, `back of pocket` | Informal / AI idioms | `failure modes` / `errors`, `determine`, `reduces cost by`, `built on`, `back-of-the-envelope` |
| `critical blind spots`, `closed-loop workflow`, `evidentiary`, `Ledger of` | Buzzword shells | Name the exact missed failure mode, pipeline, `evidence`, `record` |
| `intercepted`, `forbids`, `hidden behind a plausible plot`, `silently failed` | Melodramatic verbs | `detected`, `excludes`, `masked in the plotted metric`, `failed without raising an error` |
| `arrays match bitwise`, `clean run`, `bookkeeping`, `executable readouts` | Software-log diction | `both schemes produce bitwise-identical waveforms`, `uninterrupted baseline run`, `accounting`, `solver outputs` |
| `changes what a scientist would infer` | Wordy abstraction | `changes the inferred parameters` |
| `Ten errors survived manual audit` | Meaning inversion | `Manual audit confirmed ten errors` |
| `remapping and merging clumping` | Garden-path noun/gerund stack | Rewrite with an explicit subject, verb, and object |
| `had not been assembled across decades` | Sweeping overclaim | `had rarely been unified in a single benchmark` |

## 3. Anti-Defensive Scientific Voice & Epistemic Calibration

Real scientific papers state concrete questions, report verified measurements, and leave genuine open ends and testable predictions visible. Over-defensive writing reads as automated boilerplate and invites referee skepticism.

### Patterns to Cut (Defensive Over-Closure)
- **Preemptive referee debates:** Cut `Because X, a natural concern is whether...`, `To ensure no conclusion depended on...`, `Using X requires an explicit boundary...`, `No result relies on trusting...`, `We note explicitly...`, `so that X is not mistaken for Y`, `does not by itself`, `this work does not...`, `unlike a hand-derived...`.
- **Redundant exclusions & meta-preambles:** Delete `and no unproven placeholders` after stating standard assumptions; delete `complements rather than replaces`, `deliberately`, `without requiring...`, and `This document provides only... strictly supporting...`.
- **Self-diminishing artifact labels:** Once reproducibility packages are complete, replace self-undercutting modifiers (`reduced`, `representative`, `pre-release`, `unreleased`, `packaged`) with accurate neutral phrasing (`processed`, `benchmark`, `scored`, `provenance records`).
- **Repetitive caveats:** Do not repeat the same limitation across Introduction, Results, Discussion, and every caption. State scope boundaries clearly once in positive terms, and omit defensive prose paragraphs when a compact table footnote already communicates a minor sample-size fact (for example, `n = 1`).

### Positive-Scope Rewrites Without Overclaiming

| Defensive / Weak Phrasing | Overclaiming Phrasing (Avoid) | Calibrated Scientific Phrasing |
|---|---|---|
| `We report the diagnostic without claiming full trajectory accuracy, as it only checks conservation.` | `Conservation confirms full trajectory fidelity.` | `The diagnostic checks global energy conservation over the full run; local phase error is evaluated separately in Table 2.` |
| `The method works without requiring periodic boundary conditions.` | `The method handles arbitrary boundaries unconditionally.` | `The formulation applies to open, Dirichlet, and periodic boundaries.` |
| `This term is included in Eq. (4), therefore the gap is smaller.` | `This term completely eliminates all discrepancy.` | `Without this term the energy gap is 1.2%; including it reduces the residual to 10^{-10}.` |

### Strict Causal, Logical, and Scope Guardrails
1. **Passive constraint vs. active driver:** Never describe a passive structural connection, geometry, or boundary condition as "driving" a transport process or flow. Write that it provides a boundary pathway making a nonzero steady-state behavior admissible, and separate what is established from what remains unknown.
2. **Prospective vs. implemented tense:** Use indicative present or past tense strictly for verified implemented capabilities and completed runs. Use explicitly prospective phrasing (`in the proposed extension`, `would`, `could`) for planned features, and separate implemented benchmarks from prospective suites.
3. **Multi-factor attribution:** Never attribute an outcome difference to a single factor (such as longer runtime or one physical term) when multiple variables changed simultaneously; report the observed difference neutrally.
4. **Exact comparators & bounds:** Check strict inequalities (`more than a factor of three below`) against every subgroup; if any control falls under three, write `well below` or report the exact range. Do not treat cached prompt tokens as direct proof of context bloat; cite concrete avoidable overhead.
5. **Mathematical fallacies:** Never infer a ratio bound ($B/A \le u_2/u_1$) from two separate upper bounds ($A \le u_1$, $B \le u_2$) without an explicit lower bound on the denominator. Never equate tightening an analytical inequality with computational solver optimality absent a total-work cost model, accuracy target, and competitor class.
6. **Verify continuous hypotheses:** When a cited theorem requires a continuous enclosure, never claim discrete finite-point numerical sampling satisfies it unless the between-sample remainder is explicitly bounded.
7. **Evidence-matched verbs:** Use `directly reduces` over weak `can reduce` when an exact scaling relation holds. Qualify single-case results with `under these conditions` or `in this realization`, use `consistent with` before sensitivity confirmation, and label unoptimized diagnostic lists as `candidate configurations` or `reference magnitudes`.

## 4. Terminology, Units, Notation, and Cold-Reader Scan

### Cold-Reader Clarity Audit
Read the Abstract, Introduction, section openings, captions, and figure labels as a capable scientist outside your sub-group who has never seen the workspace:
- **Plain language before formal notation:** Explain physical intuition and workflow roles in plain words before introducing mathematical symbols or abbreviations.
- **No forward-referenced roles or figures:** Introduce every method, parallel workflow track, and symbol where it first appears; never leave a reader waiting for a later section to understand a label.
- **Zero internal workspace shorthand:** Strip experiment codes, campaign IDs, commit hashes, internal module slang (`numerical screens remain open` -> `numerical qualification remains incomplete`), and raw pipeline variable tags from running prose and figures.
- **No overloaded everyday verbs:** Avoid using the same verb in two distinct senses in adjacent sentences (for example, `fix` meaning both *determine* and *repair*). Avoid loaded misuses (`fabricated` when meaning `constructed`, `requires` when discrete checks only `motivate` a restriction, or `open-ended` for a fixed-step protocol).
- **Caption descriptive accuracy:** Match geometry and physics literally. For example, a power-law fit is straight in log-log space while the measured data curve away from that straight line; never imply an uninitialized physics variable when a diagnostic is simply omitted before the first update step.

### Terminology, Symbols, and Units
1. **Manuscript-wide canonical glossary:** Lock one term per concept across abstract, body, captions, tables, and supplement. Never conflate distinct technical terms:
   - *identifiability* (parameters) vs. *observability* (states);
   - *credible interval* (Bayesian posterior) vs. *confidence interval* (frequentist);
   - *standard deviation* vs. *variance*;
   - *conduction* vs. *breakdown* vs. *closure*;
   - *empirical sensitivity interval* vs. *formal statistical confidence interval*.
2. **Non-overloaded mathematical notation:** Never reuse the same letter for two distinct physical quantities in one manuscript (such as scalar wavenumber and rate constant, or wavevector and eigenvalue). Distinguish local values from spatial or temporal averages explicitly ($A_s$ vs. $\langle A_s \rangle$).
3. **Slash compound physical units:** Prefer slash notation (`m/s`, `kV/m`, `kg/m/s`) over negative exponents (`m s^-1`, `kg m^{-1} s^{-1}`) to match plot axes and ease reading. Conventional density units matching figures (`cm^{-3}`) and powers of ten (`10^{-4}`) remain acceptable.
4. **BIPM SI prefix & spacing hygiene:** Double-check SI prefix capitalization (`PW` = $10^{15}\text{ W}$, never confused with `pW` = $10^{-12}\text{ W}$). Place non-breaking spaces (`~` in LaTeX, `\u00A0` in DOCX) between numbers and units (`0.5~mm`).
5. **Scale anchoring & precision uniformity:** Pair every absolute tolerance or residual with the reference total in the exact same unit. Pick one rounding precision per repeated quantity globally and verify rounding arithmetic (`35.047%` rounds to `35.0%`, not `35.1%`). Move dense four-significant-figure number lists into tables so running prose centers on mechanisms and scaling.
6. **Dialect, serial comma, and dimension consistency:** Enforce uniform American (`behavior`, `modeling`, `canceling`) or British (`behaviour`, `modelling`, `cancelling`) spelling, uniform serial-comma convention, uniform dimension notation (`3D` vs. `three-dimensional` within the same paragraph), and parallel grammar across sibling subheadings across prose, captions, tables, and plotting scripts.
7. **Table header-to-cell contract:** Verify that every table cell fulfills the exact tense, scope, and quantitative promise of its column header. Never mix past-tense bug fixes (`caught before freezing`) into a column titled `Quantified impact if uncaught`.
8. **Global scrub after wording fixes:** Whenever an imprecise or contentious phrase is repaired in the Abstract or Cover Letter, sweep every section, caption, and appendix to purge lingering variants.
