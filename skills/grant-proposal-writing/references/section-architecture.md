# Section Architecture & End-to-End Logical Chain

This guide details the exact structural contract for every section of a scientific grant proposal (Chinese 本子 as well as English/bilingual research and compute-resource applications), preventing circular logic, section leakage, and inflated scope.

## 1. Title & Standalone Abstract

### Title Precision
- **Anchor on concrete mechanisms and feedback/coupling:** Avoid overclaiming words such as `起源` (origin) when general physical or domain causes are already established; prefer precise scientific nouns such as `机理` (mechanism), `机制` (coupling/pathway), or `定量调控` (quantitative control).
- **Mirror central named systems:** When a proposal centers on a custom solver, benchmark, or experimental platform, include its name in the title and explain what it does in one concise phrase inside every portal form box that a reviewer might read independently.
- **Bilingual synchronization:** Keep Chinese and English titles and abstracts synchronized after every substantive edit, and confirm whether the submission portal requires an English abstract.

### The 400-Character Chinese Abstract (Single Paragraph)
Treat the standalone abstract (strictly ≤400 Chinese characters; aim for **385–398 characters** to leave a small safety margin) as carrying more weight per word than the full body. Hit five tightly linked beats without wasted words:

1. **Scientific framing of domain importance & core bottleneck:** Open with a crisp scientific judgment; avoid a laundry list of downstream applications.
2. **Sharp limitation chain:** State the current macroscopic/empirical state → the exact unresolved mechanistic or quantitative gap → why this blocks predictive modeling or control.
   - Avoid repeating the same key verb twice in adjacent clauses (e.g., two consecutive `制约`).
   - Eliminate dangling pointers: never write `"这些不同现象背后的共同机制"` unless specific phenomena were explicitly named in the preceding sentence.
3. **Core innovation idea AND deepened Key Scientific Question (`关键科学问题`):** Explicitly articulate both; the Key Scientific Question must go materially deeper than restating the title.
4. **Three-tier progressive research plan:** Organize via `首先……；其次/在此基础上……；最后/进而……` using decisive, layered verbs (`明确`, `阐明`, `揭示`, `建立`, `提出`). Never mash microscopic mechanisms and macroscopic engineering variables into one tangled noun phrase.
5. **Verifiable closing:** State concrete theoretical and methodological outputs plus strategic/domain value echoing deliverables actually promised in the body.
   - Ban soft endings (`提供参考`), boastful self-praise (`提出……创新思想`), redundant noun echoes (`基础理论……理论基础`), and unverifiable promises about ultimate system-level performance breakthroughs.

## 2. Section 1: Rationale & Literature Review (`立项依据`)

**Hard boundary:** Section 1 explains *why the problem is urgent and unsolved*. Never insert `"本项目拟……"` or advertise the applicant's own planned work inside `1.1` or `1.2`.

### 1.1 Research Significance Funnel (`研究意义`)
Follow one continuous macro-to-micro funnel without mid-stream policy breaks:
1. **Strategic & national/domain demand upfront:** Place urgency and major-facility or infrastructure context at the opening; inserting policy boilerplate midway through a technical derivation shatters reading momentum.
2. **Global competition & modern milestones:** Start timelines around modern milestones (~2000 onward) and current flagship initiatives; trim distant 1970s detours and canceled/obsolete programs.
3. **Accessible inline concept definitions:** Explain core domain principles and target system configurations inline so non-specialist panelists (`大同行`) follow effortlessly, and define every specialized configuration *before* Section 2 references it.
4. **Quantified core bottleneck:** Replace vague intensifiers (`huge`, `ultra-short`, `highly efficient`, `极高`, `剧烈`, `大幅`) with concrete orders of magnitude, explicit efficiency definitions and baselines, and simple scaling estimates.
5. **Problem-solving value:** Close Section 1.1 on the scientific and engineering value of *solving this bottleneck*, never by previewing `"this project will do X"`.

### 1.2 State of the Art & Gap Analysis (`国内外研究现状及发展动态分析`)
- **Gap-first opening paragraph:** Open Section 1.2 with an overview paragraph emphasizing *unresolved limitations and knowledge gaps*, never generic congratulatory filler (`取得了一系列突破`).
- **Balanced thematic mapping:** Organize subsections so they map directly onto the proposal's core logic or research tiers, keeping sibling subsections roughly balanced in length.
- **Calibrated attribution verbs:** Never make the problem sound already solved. Choose calibrated verbs matching actual evidence: `拟合`/`标定` (fitted/calibrated empirical parameters; avoid `建立预测规律` unless predictive laws truly exist); `提出` (proposed) for hypotheses; `采用` (adopted) for configurations.
- **Explicit baseline validity assumptions:** Never write shorthand like `"classical models fail"`. Explicitly name the baseline framework and its underlying validity assumptions (e.g., equilibrium distribution, idealized geometry, weak coupling), then demonstrate why the target regime violates them. Never generalize one narrow operating mode as the entire field.
- **Historical & citation discipline:** Prioritize recent (~5-year) studies paired with verified classic milestones, citing publication years, countries, and institutions accurately. Never merge distinct historical milestones into one ambiguous timeline, never mask an older fact's provenance with a newer citation, and never append `et al.`/`等` to single-author papers. Close every subsection with a crisp gap diagnosis.

### 1.3 Rationale Synthesis (`小结`)
- Keep concise (~200–450 Chinese characters, 1–2 tight paragraphs): synthesize macro urgency, unresolved mechanistic gap, and why modern computational, experimental, or physics-guided data tools enable resolution now, bridging directly into the overarching research approach and high-level task list (without expanding into algorithmic implementation details).
- Avoid repeating stock transition openers (`由此可见`) across consecutive subsections.
- Place one conceptual physical/logical-chain overview figure immediately before the closing value sentence or at the end of `小结` to hand off smoothly into Section 2.

## 3. Section 2: Research Content, Goals, Scientific Question, Plan, Innovations, Schedule & Outcomes

Follow the official template's exact fixed headings and ordering. Keep all research sub-items inside one unified `研究内容` chapter and do not split them into separate top-level chapters; use third-level numbering only where the template subdivides Research Plan, Technical Route, or Feasibility.

### 2.1 Research Content (`研究内容`)
- **Lead-in & architecture figure:** Open with a short synthesis lead-in paragraph (`总领段`) echoing the Key Scientific Question and three-tier progression, followed by an overarching architecture figure.
- **Frame every sub-item as a scientific question, never code engineering:** Focus on physical/domain mechanisms, stability or applicability criteria, and cross-scale feedback; do not list "implement module X" or "write code Y".
- **Explicit inter-tier transitions:** Link consecutive items explicitly (`依据研究内容一揭示的……机制`, `在研究内容二建立的……方法基础上`) so the three tiers form a closed logical chain and never read as three disconnected tasks.
- **Concrete systems & task-grounded AI/ML:** Name concrete target systems, regimes, or experimental configurations in place of vague `"representative cases"`. Where AI/ML methods appear, tie them to specific scientific subtasks (e.g., physics-constrained closure mapping, inverse parameter estimation); avoid generic `"AI for X"` slogans.

### 2.2 Research Goals (`研究目标`)
- Format as **2–3 distinct numbered goals** mapped 1:1 to the tiers of `研究内容`.
- Keep each goal compact (**~100–130 Chinese characters**), strictly within the project's experimental/computational scale, and clearly distinct from procedural execution steps (`研究方案`).
- State tangible capabilities or scientific criteria, avoiding weak filler (`提供依据`) and grand unquantified claims that invite reviewers to ask *"improved from what baseline to what?"*
- **Metric & baseline rigor for performance goals:** Specify (1) the exact metric definition, (2) an identical-driving-condition, identical-physical-model baseline (never treating discrepancies across two different physical models as design optimization gain), (3) clean conservation/energy accounting without double-counting dissipation alongside stored/output energy, and (4) honest distinction between model-predicted targets and measurements using existing diagnostics (never fabricating improvement percentages before preliminary calculations converge).

### 2.3 Key Scientific Question (`拟解决的关键科学问题`)
- Write **crisp declarative statements with zero interrogatives** (never `"如何……？"`).
- Trim piled-up conjunctions (`、`, `与`, `及`) and close the core statement on strong conceptual head nouns (`机理`, `机制`, `准则`) over weak `关系`.
- Do **not** copy-paste the three-item `研究内容` list verbatim underneath; distill the deeper scientific tension that unifies all tiers.

### 2.4 Technical Route & Research Plan (`技术路线与研究方案`)
- **Technical Route (`技术路线`):** Place the overarching technical-route diagram *after* its introductory overview text. Map each tier symmetrically to its corresponding `研究内容` item with balanced depth across tiers; briefly note the provenance and credibility of any flagship open-source platform or standard facility used.
- **Research Plan (`研究方案`):** Differentiate sharply from `研究内容` by providing concrete, quantitative execution details (governing equations, algorithmic steps, parameter sweep ranges, convergence/error/speedup criteria, experimental sample configurations, diagnostic setups, and validation protocols) without bloating length.
- **Defensible scope wording:** Replace overbroad whole-system phrasing (`全流程仿真`) with precise causal-chain scope (`全链条仿真`, `代表性跨尺度仿真`, or `关键阶段仿真`). Where an existing reduced solver cannot natively embed a local full-fidelity solver, describe the methodology within one unified governing-equation framework and assign the existing reduced solver accurately to macroscopic baseline, closure-feedback, and validation comparison roles.

### 2.5 Characteristics & Innovations (`特色与创新之处`)
- **Separate Characteristics (`特色`) from Innovations (`创新`):**
  - Open Characteristics with established proposal anchors: `本项目研究内容的特色在于……` and `本项目研究思路的特色在于……`, highlighting conceptual shifts (such as unifying disparate macroscopic observations through underlying micro-mechanisms, or using mechanism criteria to guide active control).
  - Frame Innovations around genuine conceptual, mechanistic, algorithmic, or physics-constrained data breakthroughs, **never** routine action lists (`提取`, `识别`, `优化`).
- Open each innovation point with a **bold single-sentence takeaway**, and pair with a crisp summary diagram whose block ordering matches the prose 1:1.

### 2.6 Annual Schedule (`年度研究计划`)
- Plan **quarterly** (every 3 months, 4 milestones per year; avoid overly granular monthly task lists).
- Sequence milestones around **serial scientific-certification bottlenecks** (mathematical/physical well-posedness → baseline reference reproduction before algorithm expansion → parameter/convergence sweeps and numerical-artifact diagnosis → external validation and open release); do not schedule by raw coding speed.
- Place a clean Gantt chart at the end of the section and verify all dates strictly against official grant duration and, for student/fellowship grants, expected graduation date.

### 2.7 Expected Outcomes (`预期研究成果`)
- **Mirror Innovations 1:1:** Order outcome categories in the exact same sequence as `特色与创新` (e.g., Mechanistic/Theoretical Findings → Algorithm/Software Modules → Physics-Guided Data Methodology → Academic Publications) and balance parallel deliverable paragraphs to roughly equal length (~100 Chinese characters each) for clean visual symmetry.
- **Outcome entities over procedural narration:** Replace step-by-step testing prose (*"separately compare X and Y, check if error is below 10%, then measure speed"*) with crisp deliverable noun phrases and verifiable quantitative criteria (*"establish an applicability criterion and validity envelope achieving ≤10% error against full-fidelity benchmarks while reducing runtime and memory at matched accuracy"*).
- **Calibrated publication targets:** Propose realistic submission targets calibrated to grant duration and team size (e.g., 1 methodology + 1–2 domain papers for a compact grant, or 3–5 papers for multi-year grants), naming flagship domain journals without over-specifying submission logistics. Frame publications as submission milestones (`拟撰写并投稿`), never guaranteed acceptances, and close each item on its tangible scientific or engineering utility.

## 4. Sections 3–5 & Administrative Package (`研究基础`、`工作条件`、差异化与附件)

### 4.1 Research Basis (`研究基础`)
- **Crisp 2–3 paragraph credential overview:**
  1. Core research directions and publication record, explicitly distinguishing author rank and status (published/accepted, invited, minor revision; note practical convention that formally accepted/in-press papers may be counted alongside published ones when permitted by call guidelines; include verbatim bilingual referee praise for strong minor-revision manuscripts).
  2. Sustained open-source/engineering development, quantitative code contributions or contributor rank, and verified external/community adoption (never claiming upstream merges without evidence).
  3. Academic visits, oral conference talks, summer schools, and prestigious fellowships/awards, closing with a clean transition (`主要研究工作汇报如下`).
- **3–4 balanced thematic work blocks:** Keep equal depth (~3 paragraphs each) written in plain, direct narrative (`平铺直叙`) covering *problem, method, and concrete results* (citing works inline without pasting raw article titles verbatim). Put publication/review milestones on a separate **bold, first-line-indented** paragraph. Link briefly back to the proposed grant only at the end, without defensive hedging.
- **Avoid boastful prose modifiers:** Do not repeat off-putting boasts like `"唯一第一作者"` in narrative prose; reserve exact authorship labels strictly for formal CV or portal fields where administratively required.

### 4.2 Working Conditions (`工作条件`) & Preparation (`思考与准备`)
- **Working Conditions:** Anchor explicitly to the host institution's (`依托单位`) national/ministerial key laboratories, experimental platforms, and verified acceptance metrics. Omit low-value hardware trivia (such as individual card memory or cable interconnects) and strip dates or decorative headers from facility photos.
- **Preparation & Reflection (`思考与准备`):** Never rehash `研究基础`. Trace the intellectual origin showing how prior observations, anomalies, academic exchanges, and preliminary tool preparations motivated this exact proposal.

### 4.3 Planned Dissertation & Overlap/Differentiation (`博士论文关系与查重差异化`)
- **Dissertation overview:** Select and frame a planned dissertation topic grounded in completed `研究基础` yet distinct from (and feeding logically into) both this grant proposal and overlapping group grants. Write the summary like a genuine dissertation abstract (Background/Problem → Content → Significance across theoretical insight, independent methodology, and practical guidance; never tack on a short `综上所述` paragraph).
- **Three-axis differentiation structure:** Explicitly contrast the completed/planned dissertation against the proposed grant along three concrete axes:
  1. **Research Object (`研究对象`)**
  2. **Research Content (`研究内容`)**
  3. **Research Method (`研究方法`)**
  Use decisive phrasing (`已完成的` over vague `已有的`), and recap all three axes in the closing sentence.
- **Task-level originality check (`查重与差异化`):** Audit *task-level boundaries* (core storyline, derivation route, algorithmic innovation, AI task, validation objective) in addition to text similarity. Never awkwardly dodge standard domain terminology; instead sharpen the distinct scientific objective wherever adjacent tasks overlap.

### 4.4 Host Recommendation, CV & Attachment Remarks (`推荐意见`/`简历`/`附件备注`)
- **Host-Institution Recommendation (`依托单位推荐意见`):** Respect strict character limits (commonly ≤500 chars rationale, ≤200 chars support conditions). Follow institutional norms (typically project-first: significance → innovation/feasibility → applicant competence → endorsement), write in formal institutional third-person (`申请人某某同学`, never informal nicknames or `他`), and keep facility guarantees inside the dedicated support box.
- **CV & Publication List:** Obey official portal checklists literally: preserve template headings/spacing, unify dates, use official degree names from certificates, strip PI names from participated-project entries when guidelines specify, eliminate all `【】` placeholders, omit low-visibility institutional specifics when generic `"相关"` reads stronger, list *all* authors with the applicant's name **bolded**, order flagship/newest work appropriately, include exact `year, vol(issue):pages`, strip all URLs/DOIs/preprint links, and use exact required authorship tags (e.g., `唯一第一作者`, `作者署名按姓氏排序`, `评审证明见附件`).
- **Attachment Remarks (`附件备注`):** Panelists often skim attachment remarks before reading the full CV. Strip `《》` around English titles and lead with decision-critical evidence first: `Journal & Status → Concrete Contribution & Value → Paper Title` (or `Year/Journal → Contribution → Authorship`).

## 5. Online Portal & Compute-Resource Proposals

- **Unified scientific + reusable capability pitch:** Pair one concrete, validated domain bottleneck (backed by completed results) with a reusable methodological or software capability; never pitch merely "more hardware to run more cases." Keep investor- or sponsor-backed compute applications anchored in genuine scientific goals without fabricating startup or commercialization commitments.
- **Mirror multi-part prompts explicitly:** Match every sub-question with explicit itemized labels. When a standard prompt label (e.g., `"Dataset"`) does not literally fit a simulation or theory study, explicitly reframe it at the opening of that item; do not blend answers into one undifferentiated paragraph.
- **Falsifiable perspective prompts:** Answer open-ended thesis or "contrarian opinion" questions with a concrete, falsifiable bet tied directly to the proposal (what specific mechanism you expect to matter and what fixed-budget, repeatable metric will test it), avoiding generic industry truisms. Add one concise sentence of real difficulty, duration, or sustained method alongside bare metrics in personal-achievement fields, and list documented research internships under experience (do not write `"None"`).
- **Self-contained form boxes & scope sync:** Every box a reviewer might read out of order must define custom tools/acronyms once briefly; whenever an objective strengthens in one box, immediately propagate the update to Title, Methodology, Budget Justification, and Milestones.

## 6. Post-Submission Grant Defense Synchronization

- **Submitted PDF as single ground truth:** Once submitted, lock the final watermark-free proposal PDF as the sole authority for defense slides, spoken scripts, quantitative targets, innovation counts, and publication statuses. Sync frozen assets downstream via read-only manifests. Confirm explicitly before placing post-submission results onto a `立项依据` slide (they usually belong in progress/foundation slides or as clean schematics).
- **Defense narrative bridge:** Chain consecutive prior-achievement slides (`学术成果一/二/三`) with identical top-box geometry into an explicit **Necessity (`必要性`) → Feasibility (`可行性`) → Methodological Foundation (`方法基础`)** arc feeding directly into the proposal, varying lead-in verbs across consecutive slides and setting the central knowledge gap in a prominent high-contrast strip.
