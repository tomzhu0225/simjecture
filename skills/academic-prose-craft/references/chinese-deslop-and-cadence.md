# Chinese Academic De-Slopping (`去AI味`) & Natural Technical Cadence

Use this reference when drafting, revising, or auditing Chinese-language papers, grant proposals, technical reports, abstracts, dissertation summaries, and formal Chinese correspondence.

## 1. De-Slopping Philosophy & Register Boundaries

1. **Diagnose structure before vocabulary:** When Chinese academic prose sounds stiff or robotic, inspect the argument skeleton first. Missing top-down motivation, cold-starting into raw metrics, abrupt topic jumps, and unmotivated claims force LLM-style glue phrases to appear. Repair information architecture before tuning words.
2. **Structural rewriting, never shallow synonym swapping:** Evaluate patterns by syntactic structure, repetition density, register fit, and information gain. Never fix a pattern by rotating one cliché into a rarer synonym (`看似……本质……` -> `乍看……究其根本……`), and fix overlapping patterns on the same span once so text is never over-edited.
3. **Preserve formal scholarly register and standard terminology:** Natural Chinese technical writing achieves readability through explicit subjects, direct verbs, and clear causal order, never through casual chat, slang, fake typos, emojis, or ungrounded first-person remarks. Retain established domain terms and widely recognized English abbreviations (`API`, `SDK`, `CLI`, `PR`, `CI/CD`, `token`, `latency`) when target readers use them natively and Chinese calques add zero clarity.
4. **Human-draft-first & surgical preservation (`糙稿` / `保义改写`):** For high-stakes Chinese applications or short technical narratives where authentic voice matters, start from the author's rough draft and restrict editing to genuine grammar errors, missing objects, referent clarity, CJK–Latin spacing, cross-field consistency, and length caps. Preserve authentic human textures such as natural idiomatic expressions or simple repeated connectors (for example, consecutive `但是`); do not smooth them into sterile synonym-cycled text.
5. **Cross-model review loop:** On critical Chinese abstracts, grant rationales, or major section reorganizations, run a targeted review pass focused strictly on natural Chinese expression, logical bridges, and subject-predicate fluency before presenting a unified Before/After diff.

## 2. Mandatory Audit of Contrastive Antithesis (`不是/并非……而是……`)

The single most recognizable AI-prose tic in contemporary Chinese technical writing is overused negative-contrast antithesis (`不是……而是……`, `并非……而是……`, `不再……而是……`, `没有……而是……`) paired with sibling escalation skeletons (`不仅……更/还……`, `与其……不如……`, `既是……也是……更是……`, `从 X 到 Y 再到 Z`).

### Final-Acceptance Audit Protocol (Chinese Papers & Proposals)
Before finalizing any Chinese manuscript or proposal, search every occurrence of `不是`, `并非`, and `而是` across the full document and report: total count, retained locations with explicit justification, and rewritten locations.

- **Retain ONLY when one of four analytical conditions holds:**
  1. Distinguishing two genuinely confusable technical concepts;
  2. Explicitly rebutting a documented literature view or established misconception;
  3. Performing targeted critique against an explicit target named in adjacent prose;
  4. Defining an indispensable scope boundary whose removal would cause conceptual ambiguity.
- **Rewrite EVERY occurrence that:**
  - Serves only for rhetorical emphasis or generic paragraph transition;
  - Can be stated directly as a positive, causal, or qualified factual sentence;
  - Repeats within the same or adjacent paragraphs;
  - Lacks genuine analytical discrimination between concrete referents.
- **Short talks, slide scripts, and outreach copy:** Eliminate `不是……而是……` and sibling contrast templates outright.

### Concrete Structural Rewrites

| AI Contrastive Pattern | Direct Natural Chinese Rewrite |
|---|---|
| `该瓶颈不是源于 A，而是源于 B。` | `该瓶颈的关键在于 B。` / `该瓶颈主要由 B 引起。` |
| `其变化并非只体现为 A，而是表现为 B。` | `A 是其中一个层面；在本文数据中，更核心的变化体现在 B。` |
| `问题不在于 X，而在于 Y。` | `该现象主要表现为 Y，其原因在于……` |
| `既是 X，也是 Y，更是 Z。` | Split into two grounded factual sentences stating what the method achieves and under what condition. Do not merely strip `既/也/更` while leaving three abstract layers jammed into one clause. |

**Logical fidelity guardrail:** Never upgrade an exclusion (`并非由于投入不足`) into an unverified affirmative claim (`一直保持高强度投入`), and never upgrade `反映了优化效果` into `完成了优化`.

## 3. Eight Chinese AI-Prose Pattern Families

Audit Chinese drafts structurally across all eight families:

1. **Content specificity & density:** Cut synonym padding that states the same claim twice across adjacent sentences, vague scope fillers (`相关领域`, `广泛影响`, `某种意义`, `各类场景`), sourceless consensus (`业内人士`, `研究表明`, `普遍认为`), ungrounded grandiloquence (`里程碑`, `时代转折`, `系统性升级`, `不可估量`, `重大意义`), and forced upbeat stitching (`尽管存在挑战，但仍值得期待`, `既要 X 又要 Y`). Lead with concrete actors, conditions, mechanisms, and scales.
2. **Evidence & inference calibration:** Cut fake reveals (`看似 X，本质 Y`, `表面 X，背后 Y`), empty connector staircases (`这意味着 -> 这说明 -> 进一步 -> 由此可见` adding zero new facts), mechanical pseudo-causal glue (`A 决定了 B，因此需要检验 C`, `因而会影响`, `可见`), and mismatched scale leaps (`从 X 到 Y` where X and Y do not share one real axis).
3. **Discourse architecture & banning mechanical `总分总`:** Delete task-echoing and stage-direction openings (`基于你的需求`, `下面将从三方面`, `以下先评价……再分别考察……`, `本文通过……进行了……`, `接下来将……`, `在本次任务中……`), arbitrary three-level outlines (`首先、其次、最后` or forced `Bold Label: Explanation` bullet lists mixing categories), identical paragraph chassis (`claim -> explanation -> elevation`), and repetitive summary closers (`综上所述`, `总之`, `为……提供了完备的动力学依据`). Stop on the last informative result, boundary, or judgment.
4. **Simplified Chinese syntax & main-clause rescue:** Pull grammatical subjects and main verbs out from under stacked prepositional openings (`在……背景下 / 基于…… / 通过……`) and Europeanized multi-layer pre-modifiers. Trim mechanical pronoun chains (`它 / 该 / 其`) and consecutive passive (`被`) chains while preserving nouns needed for disambiguation. Fix clause syntax directly; never hide tangled clauses behind dashes or parentheses.
5. **Weak-verb nominalizations & lexical precision:** Replace bloated roundabout predications (`为……提供了重要途径` -> `是……的重要途径`) and weak-verb + abstract-noun frames (`进行 / 实现 / 推动 / 构建 / 体现 + 抽象名词`, stacked `性 / 化`) with direct operational verbs, while keeping established technical nouns (`兼容性`, `初始化`, `守恒型`). Cut empty actorless generalizations (`提出更高要求`, `形成重要支撑`, `具有重要意义`, `提供有益启示`, `现实价值`, `有效路径`).
6. **Rhythm, triadic padding & attitude tags:** Dissolve padded three-item noun stacks and empty anticipation tags (`值得注意的是`, `总体来看`, `进一步而言`, `与此同时`, `显而易见`, `原因很具体：`, `本质上`, `正是`, `问题来了`). Ban rhetorical-question openings/subheadings and fake conversational hypotheticals (`比如……如果……碰到……`). Write declaratively (`平铺直叙`).
7. **Genre, register & formatting fit:** Strip misplaced customer-service phrasing (`您`, `希望对你有帮助`) from formal papers. Convert decorative bullet lists or tables back into flowing paragraphs whenever they do not aid execution or comparison, losing zero fields. Strip dense per-bullet bold labels from summaries; keep bold emphasis selective (highlighting only thesis claims, key quantitative gaps, or standalone outcome takeaways, cutting over-dense bolding roughly in half).
8. **Artifacts, placeholders & format leaks:** Treat model cutoff traces, prompt echoes, provenance parentheticals (`（依据所提供CV）`, `（均为示意）`), unfilled placeholders (`XX`, `[姓名]`, `待作者填写`), and stray Markdown formatting in plain-text or DOCX deliverables as single-occurrence blockers.

### Grantese, Buzzword, and Translationese (`翻译腔`) Replacement Table

| Flagged Chinese Pattern / Calque | Issue | Clean Operational Chinese Replacement |
|---|---|---|
| `闭环`, `痛点`, `锚定`, `深度赋能`, `范式革新`, `深度融合`, `战役`, `硬指标卡关` | Promotional buzzwords / AI grantese | Name the concrete mechanism, bottleneck, interface, or criterion directly |
| `重塑`, `贯通`, `打通……链条`, `工程贯通`, `深耕`, `涌现` | Inflated verbs / overused calques | `重构` / `改进`, `衔接`, `长期从事`, `出现` / `产生` (describe exact mechanism) |
| `绝不`, `极其`, `极易`, `首次`, `尚无`, `超快`, `极速`, `严密` | Extreme adverbs / unverified superlatives | `需`, `容易`, `可能`, or state exact quantitative scale and baseline |
| `为……提供了重要途径` | Roundabout nominalization | `是……的重要途径` |
| `前向模型` / `参数后验` (for broad readers) | Literal English calques | `正演模型` / `反演参数分布` |
| `X基` (`*-based` calque) | Stiff English morphology | `基于 X 的……` |
| `标记点` (*markers*), `剖面` (*profile* for non-specialists), `响应` (*response*) | Context-blind calques | `采样点`, `结构` / `分布`, `稳定性` / `演化` (match exact physical quantity) |
| `演化 + 宾语`, `突破……预测`, `给出不同答案`, `推远一些`, `刷榜` | Non-idiomatic collocations / slang | `求解` / `模拟 + 宾语`, `改进……预测`, `得到不同结果`, `扩展至更广范围`, `优化` |
| `代理模型` (when colliding with *agent*) | Ambiguous translation | `快速预测模型` / `替代模型` |
| `代码` / `高算` (in formal grant/paper prose) | Informal shorthand | `算法` / `程序`, `高性能计算平台` |
| `编译`, `命名节点`, `数组`, repeated `缓存` (in scientific claims) | Software-log diction | Describe the physical model, quantity, or workflow stage |
| Redundant English parenthetical after clear Chinese term | Visual clutter | Keep only standard acronyms or first-mention disambiguation when terms conflict (for example, `离散伴随方程 (discrete adjoint equation)` vs. `伴随方程`) |

## 4. Chinese Academic Grammar, Punctuation, and Typography Checklist

### Grammatical Spine & Collocation Checks
1. **Explicit subjects across consecutive clauses:** Audit multi-clause sentences for dropped subjects, especially after manual splicing or compression, and restore clear grammatical subjects.
2. **Subject-predicate and verb-object agreement:** Fix mismatches such as `机制……缺乏认识` -> `机制……尚未得到系统阐明`, broken comma-split structures (`将……，进行……`), missing target nouns after transitive verbs (`达到……的精度`), and accidental predicate deletion.
3. **Duplicated roots, prepositions, and modifiers:** Remove echoic repetitions (`综合包含了……等综合物理效应`, `在……下，在……下`, `给定……给定……`, `……的提出是……提出的`) and stacked hedges (`可能、或许、通常、一定程度上` -> one precise qualifier).
4. **Classifiers & subtle technical typos:** Match standard domain classifiers (`三种工况 / 电压`, never `三个工况`) and verify exact standard technical spellings (`守恒型` / `严格守恒`, never `保守恒`).
5. **Contradictory quantitative hedges:** Never combine `约` ("approximately") with `以内` ("within") in the same phrase (`约 X% 以内`). State either an explicit upper bound (`最大相对偏差在 Y% 以内`) or an approximate figure (`约为 Y%`).
6. **Sentence length rhythm:** Break overstuffed Chinese sentences exceeding 60–80 characters with nested modifiers into shorter clauses. Target at most ~50 characters per sentence in compact abstracts and summaries.

### Punctuation, Dashes, Fonts, and Author Conventions
- **Compound connectors & dashes:** Standardize compound technical chains and numeric ranges to half-width short hyphens (`A-B-C`, `0.5-2.0 mm` where matching Chinese grant house style, or range en-dashes matching journal rules). Avoid `---` and `——` in formal Chinese academic prose. In general non-academic Chinese prose, use `——` sparingly only for genuine structural turns and never swap it into nested parentheses.
- **Functional Chinese punctuation:** Use `、` for word-level lists; `，` for clause pauses; `；` only for parallel clauses containing internal commas or explicit hierarchy; `：` for explanations, lists, or verbatim quotes; `（）` strictly for non-essential asides (promote essential conditions to main clauses); `……` only for genuine omission, never fake profundity. Keep half-width punctuation inside code, URLs, emails, versions, filenames, and English spans.
- **Chinese author naming in Chinese manuscripts:** In Chinese running text, refer to Chinese-origin authors of English papers using their verified Chinese names (`某作者等`), avoiding romanized surnames (`Surname等`), while keeping original English bibliographic metadata intact in the reference list.
- **Font, spacing, and numeral uniformity:** Configure genuine Simplified Chinese fonts (`宋体` / `黑体` / `Noto Serif CJK SC`) in both documents and plotting scripts so PDFs never fall back to Japanese glyphs or missing-character boxes. Standardize CJK–Latin/digit spacing, unify quotation marks (`“”` vs. `""`), place non-breaking spaces between numbers and units (`0.5\u00A0mm`), and enforce consistent numeral form (`4级组件` throughout, never mixing `四级组件` and `4级组件`).
- **Terminology & bilingual localization hygiene:** Keep a manuscript-wide terminology unification table distinguishing overlapping physical, hardware, and topological terms (such as parallel channels `各路` vs. topological paths `路径`). In bilingual software or documentation localization, maintain one single-source terminology catalog without duplicate fallback dictionaries, and build translated strings from complete named-parameter sentence templates using proper full-width Chinese punctuation; never concatenate sentence fragments.

### Pre-Stop De-Slopping Verification
Before returning revised Chinese prose, verify all six invariants:
1. Every edit addresses a concrete structural, grammatical, or precision defect, never isolated keyword replacement.
2. Formal scholarly register and established domain terms remain intact.
3. Reordering and clause splits preserved every logical relation without upgrading exclusions into unsupported affirmative claims.
4. Converting lists or tables into prose dropped zero data cells or conditions.
5. Every name, metric, citation, and technical term traces verbatim to source records, with zero invented facts or unverified causal bridges.
6. The mandatory `不是/并非……而是……` count-and-justification audit passed with zero unjustified or consecutive occurrences remaining.
