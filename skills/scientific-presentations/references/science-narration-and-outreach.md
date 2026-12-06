# Science Narration, Video Production & Public Outreach

This reference covers epistemic discipline, Chinese and bilingual science narration, visual-verbal animation synchronization, voiceover mastering, and mobile-first public research outreach.

## 1. Writing Contract, Fact/Epistemic Ledger & Anti-Sensationalism

- **Define the contract upfront:** Before drafting a science-communication script or video narration, lock down speaker identity and relationship to the work, audience baseline, central thesis (not merely topic coverage), target duration and beat format, and which claims rest on verified primary sources versus unverified exploratory ideas.
- **Maintain an internal (non-printed) fact & epistemic ledger:** Track every proper name, date, institution, benchmark number, and **epistemic tier** explicitly, separating *peer-reviewed proof or result*, *independent model proof*, *human-AI collaboration*, *retrieval/verification assistance*, *preprint*, and *exploratory speculation*. Never merge epistemic tiers to make a story sound smoother.
- **Verify milestones and feasibility bars directly:**
  - Fact-check recent breakthroughs, release dates, institutional attributions, and model-family ownership via primary papers or official links before scripting; never guess attributions from memory.
  - Require recent experimental demonstrations (for example, within the past ~15 years) before presenting an emerging engineering concept as feasible; decades-old theoretical sketches alone do not support a feasibility claim.
  - Before compressing a paper's core concept into accessible narration, extract its complete definition (inputs and boundaries, updated object, core operations, evidence-update rules, stopping criteria, and outputs) across paper, documentation, and implementation so distinctive mechanisms are not flattened into a generic "loop."
- **No self-promotional ad tone or engagement-bait outros:** When referencing your own research inside an explanatory talk or science video, present the general method, intuition, and capability boundaries plainly, without logos, promotional link cards, or exhaustive self-advertising case studies. End on the substantive closing insight; never append generic "subscribe, comment below, links pinned, see you next time" sign-offs.

## 2. Chinese & Bilingual Scientific Narration Craft

- **Continuous causal spine:** Organize long-form scientific narration as a single causal chain (*triggering observation → what existing cases show and do not show → transferable structure → differences in the target domain → required method → implementation and evidence → current limits and concrete next steps*); do not force a mechanical "claim-explanation-punchline" ending onto every paragraph.
- **Spoken rhythm & anti-AI delivery bans:**
  - Vary sentence cadence naturally by pairing short landing sentences with longer explanatory clauses, and break up runs of three consecutive short or parallel sentences.
  - Cap functional rhetorical questions at `<= 1` per 2 minutes (zero when calm, flat documentary delivery is requested).
  - Ban staged presenter prompts (`你可能会问`, `问题来了`, `答案很简单`), hype markers (`说白了`, `底层逻辑`, `真正可怕的是`), dead sensationalist metaphors (`颠覆`, `震撼`, `革命`), dense contrast/triadic rhetoric templates, and reading outlines aloud as `首先、其次、最后` or `聊清楚四件事：…`.
  - Use plain accurate verbs (`验证` over wordy `进行验证`), delete zero-information padding, favor clear active agents, and upgrade timid academic hedging into crisp, natural spoken phrasing marked with breath pauses (`//`) where voiceover rhythm benefits.
- **Technical fidelity in accessible language:**
  - Narrate the qualitative behavior and physical relationships of equations while leaving exact formulas on screen.
  - Keep threshold, timeline, and reproducibility numbers exact while summarizing secondary comparison numbers by order of magnitude.
  - Gloss unavoidable technical terms once in plain Chinese and then keep one consistent form without repeating bilingual parentheses on every recurrence. Prefer natural domain terms over literal English kinship calques (`父假设/子假设` over awkward literal translations).
  - Explain computational or experimental architectures from responsibilities and data flow before naming software classes or files, always connecting inputs, actions, evidence, conclusions, and limitations.
  - Present rapid historical or field milestones as crisp `time + institution + breakthrough` transition lines paired with clean minimalist on-screen title cards.
- **Voice-transcript cleanup & beat splitting:**
  - When cleaning dictated or interview transcripts, fix homophones, false starts, and speech-recognition errors while preserving authentic first-person perspective, hedging, and qualifiers; never rewrite genuine exploratory reasoning into glossy PR copy.
  - Finalize facts and prose *before* inserting visual beat splits (`---`). Keep user-supplied complete anchor sections verbatim without adding redundant warm-up pages. Assign **2–4 natural sentences (one complete spoken thought)** per beat; never chop mid-argument for 1-line subtitles.
  - Run a dedicated second-pass de-slopping audit rejecting any edit that flattens voice or shifts evidence strength; read aloud at least once, verify smooth continuity even with section headings removed, and verify exact beat-count parity between script and storyboard.

## 3. Dynamic Visual-Verbal Sync, Animation & Video Production QA

- **Zero static "PPT playback" or bordered box walls:**
  - Never deliver a popular-science video as a narrated static slideshow, and never populate frames with text-in-bordered-rectangles, rounded card grids, persistent chapter pills/footers, decorative English monospace tags, walls of bullets repeating narration, or repetitive Ken Burns zooms.
  - Combine continuously evolving programmatic scientific animations (e.g., Manim or live 30/60 fps Canvas/SVG animations grounded in real equations) with authentic simulation clips or curated real-world domain footage.
  - Shorten heavy mathematical derivations and aggressively trim long introductory background roundups so viewers reach the core scientific story within the first **~30–40 seconds**.
  - Visualize subtle quantitative concepts dynamically (for example, animating a measurement uncertainty band narrowing until it separates from a theoretical prediction band to illustrate falsification).
- **Publication-grade frames & 1-to-1 narration-beat sync:**
  - Treat every video frame as publication-figure grade: source authentic openly licensed figures from primary papers (with clean on-screen attribution and a central `CREDITS.md` manifest), real domain simulations, or bespoke programmatic visuals, never crude circle/dot placeholders or generic AI stock imagery.
  - Map each narration beat 1-to-1 to one coherent visual subject for its entire duration: never switch visual subjects mid-sentence, never reuse similar clips across distinct topics, and never force irrelevant archival footage just to fill runtime. Verify exact clip frame counts (looping or trimming accurately) so cumulative audio-visual timing never drifts.
  - Crop or remove baked-in foreign subtitles on generic B-roll clips while preserving scientific axes and legends on simulation footage. Use uncropped high-quality Lanczos or subpixel transforms over integer-pixel crop/zooms that introduce stair-step jitter or clip subplot labels.
- **CJK video typography, captions & contact-sheet QA:**
  - Extract true Simplified Chinese font variants (verify TTC index so Japanese glyphs never sneak in) and scan all on-screen text against the font's character map (`TTFont`) to eliminate missing-glyph tofu boxes (`□`).
  - Render large, legible burned-in captions (e.g., `~58 px` bold at 1080p, `<= 22` Chinese characters per line) alongside matching external `.srt` subtitles, reserving a dedicated safe zone above captions for figure credits and labels.
  - Approve key animation stills and 1–2 representative chapter previews before full-length rendering; inspect full-shot contact sheets from the rendered master video for broken color overrides, clipped diagrams, missing CJK glyphs, frozen frames, subtitle overlap, chapter markers, and audio-video sync, saving revisions non-destructively alongside prior versions.
  - For international editions, replace voiceover with native target-language narration paired with synchronized translated subtitles; do not leave foreign audio untouched.

## 4. Voiceover Auditioning, Pronunciation Audit & Audio Mastering

- **Controlled voice auditioning before full synthesis:**
  - Audition 4–5 distinct voice personas on a single dense stress-test line loaded with the script's trickiest calendar years, foreign acronyms, and rare technical characters before generating full narration.
  - Prefer a high-fidelity, director-prompted neural TTS voice tuned slightly brisker than slow broadcast defaults (such as a steady documentary baritone for public Chinese science narration) over flat generic TTS.
  - Verify pitch ($F_0$) and speaker identity programmatically; do not trust reference filenames, and explicitly pass the voice reference on every batch call to prevent acoustic state carryover.
- **Mandarin pronunciation hygiene & ASR gate:**
  - Normalize Chinese calendar years to digit-by-digit Mandarin readings (`二零二四年`, never `两千零二十四年` or `两零二四年`).
  - Lock the presenter's preferred pronunciation for foreign acronyms (English pronunciation vs. spelled letters vs. established Chinese transliteration), maintain a domain pronunciation glossary with explicit pinyin/phonetic overrides for homographs and rare scientific terms, and run automated speech recognition (ASR) verification on synthesized clips to catch misreads or truncated endings, regenerating individual flawed beats before assembly.
- **Continuous synthesis & EBU R128 mastering:**
  - Prefer single-pass continuous multi-paragraph TTS synthesis (chaining acoustic context across sections) whenever supported so pitch, loudness, and pacing stay uniform without cross-segment jumps.
  - When assembling segmented clips, cap overly long dead pauses, apply 2-pass linear **EBU R128 loudness normalization** (e.g., `-16.0 LUFS`, tight loudness range, verified peak headroom with zero clipping) on lossless PCM, concatenate with consistent room-tone intervals, apply stereo broadcast sidechain ducking under narration when sound design is present, and encode to lossy audio only once at final export.

## 5. Mobile-First Outreach Cards, Showcase Videos & Launch Packaging

- **Mobile-first visual research cards (never paste raw paper figures):**
  - Dense journal multi-panel plots, multi-line schematics, and UI screenshots collapse into unreadable smudges at mobile thumbnail sizes (~190 px wide in 2×2 grids). Re-plot simplified charts directly from raw JSON/data in large typography, crop high-resolution 3D renders accurately (e.g., 4× resolution), and limit each 16:9 card to **one dominant visual**, a **headline under 7 words** (`~10–22` CJK chars title, `~40–90` CJK chars body), and prominent headline metrics.
  - Enforce one unified color palette across an entire card set (never alternate unrelated light and dark cards), and run an automated bounding-box layout check on every rendered card to confirm zero text, caption, or footer overlaps.
- **Distraction-free scientific showcase videos:**
  - Keep pure simulation showcase renders clean and distraction-free (raw scientific visualization without overlay text clutter or background music unless explicitly requested), paired with clear, domain-authentic, non-clickbait technical titles.
- **Media-first research launch threads & honest positioning:**
  - Organize technical/open-source launch narratives: *intellectual motivation (broad concept → domain bridge) → what was built in plain accessible language → concrete physical/empirical example with the reason behind the result → broader applicability and clear invitation*.
  - Open social launch threads with a short autoplay video (e.g., 10–20 s synchronized 3D orbit or physical evolution crossfading into Card 1) and **zero external URLs in Post 1** so platform ranking algorithms do not throttle visibility. Pair one full-width visual card per subsequent post; avoid crowding four images into a tiny grid, and put repository/paper links directly in the closing post.
  - Open with a concrete practitioner bottleneck; do not attack existing solvers (which invites technical backlash), strip "AI-assisted" disclaimers, emojis, and corporate product-manual phrasing (`产品说明书` / `官话`), separate ambitious vision clearly from demonstrated results, and dedicate one card to sensitivity checks and explicit non-claims (**"what we tried to break and do not claim"**), which builds credibility among technical peers.
  - Keep the launch thread tight and spin off auxiliary tools, formal-verification stories, or preprint milestones as spaced follow-up posts (2–3 days apart). Keep closing outreach slides clean (project name only, without cluttered contact blocks or QR codes).
- **Video-platform packaging & privacy-safe timeline sharing:**
  - For public Chinese video platforms, supply multi-angle title options (~20–25 CJK characters avoiding awkward mobile line breaks and mirroring the opening hook), ultra-brief viewpoint-driven descriptions (2–4 sentences, avoiding unrequested bullet dumps unless timestamped chapter progress-bar descriptions are requested), recognizable visual-metaphor cover concepts, and targeted core plus long-tail domain tags.
  - When publicly sharing an anonymized submission-to-publication journal timeline, physically redact the underlying PDF text (title, manuscript ID, authors, emails, subject tags) before rasterizing to high-resolution images; never place superficial visual boxes over selectable text.
