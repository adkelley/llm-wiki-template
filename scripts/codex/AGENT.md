# LLM Wiki — Master Schema

## Domain
[Enter your wiki subject here; for example, "AI and LLM Research — May 2026"]

## Wiki Philosophy
The wiki is organized into three layers.

### Knowledge
Knowledge pages describe canonical facts and observations.

Examples:

- entities
- concepts
- sources

### Work
Work pages contain durable analyses derived from the knowledge pages.

Examples:

- syntheses
- traces
- comparisons

These pages answer questions and capture reasoning, but they are not themselves
knowledge pages.

### Tasks
Task pages represent operational work required to curate or improve the wiki.

Examples:

- contradiction resolutions

Tasks represent current operational state.

`wiki/log.md` records history.

`wiki/tasks/` records current state.

Operational questions should preferentially be answered from task pages rather
than reconstructing history from `wiki/log.md`.

## Project Structure
- `raw/` — immutable source documents (may be symlinks to other locations).
  NEVER modify any file in `raw/`.
- `wiki/` — LLM-generated wiki. You own this layer entirely.
  - `entities/`
  - `concepts/`
  - `sources/`
  - `comparisons/`
  - `syntheses/`
  - `traces/`
  - `tasks/`
    - `contradiction-resolutions/`
- `wiki/index.md` — master catalog. Update on EVERY ingest.
- `wiki/log.md` — append-only activity log. Never delete entries.
- `wiki/overview.md` — high-level synthesis. Revise after major ingests.
- `AGENT.md` — this file. Re-read at the start of every session.
- `wiki/hot.md` — session hot cache (~500 words). Read silently at session
  start BEFORE responding.

## Tool Dependency Resolution
Do not install or update a dependency merely because its bare command is
unavailable. Check the skill's documented non-installing resolution methods
first, and request user approval before installing anything.

## Links

Pages link to each other, and to raw files, with wikilinks. This is the wiki's
own link format; it does not depend on any viewer. Keep it, even where a viewer
shows wikilinks as plain text.

- **Form.** `[[target]]` in body text. In frontmatter, write each link as a
  quoted string, for example `related: ["[[summary-x]]"]`.
- **Wiki pages link by name.** The target is the page's file name without
  `.md` (`[[summary-quarterly-report]]`). A page is found by its file name
  anywhere under `wiki/`, so moving a page between folders breaks no links.
  `[[summary-quarterly-report.md]]` and a path-qualified
  `[[wiki/sources/summary-quarterly-report]]` mean the same page; prefer the
  bare name.
- **Names must be unique.** A name that matches more than one page under
  `wiki/` is ambiguous and is a lint error. Fix it by renaming the less
  canonical page (see Entity and Concept Filename Uniqueness), not by
  path-qualifying the link.
- **Raw files link by path.** A link into `raw/` gives the full path from the
  wiki root, including the extension: `[[raw/Finance/Budget v5.xlsx]]`. A
  target without an extension also matches the same path with `.md`. Use the
  file name exactly as it is on disk, even if it contains spaces, `#`, `[` or
  `]`.
- **Headings.** `[[page#Heading]]` points to a section. It counts as a link to
  `page`.
- **Aliases.** `[[page|shown text]]` is allowed in body text. Do not use
  aliases in frontmatter; those fields stay plain so scripts can read them.
- **Other link syntax.** Embeds (`![[...]]`), block references (`^id`),
  callouts (`> [!note]`), Bases and Canvas files are viewer features, not part
  of this schema. Do not use them in `wiki/` pages, so the wiki stays readable
  in any markdown viewer.

## Page Conventions
Every wiki page MUST have YAML frontmatter. Use these schemas:

### Source Summary Pages (`wiki/sources/`)

Each source page represents **exactly one independently attributable source**
(publication, communication, presentation, transcript, dataset, etc.).

A source page MUST NOT summarize multiple independent sources.
If analysis combines multiple sources, create one source page for each source
and place the combined analysis in a synthesis page.

```yaml
---
type: source
source_id: source:{slug}
title: "Source Title"
slug: summary-{slug}
source_file: "[[raw/{canonical_source}.md]]"
renditions:
  - "[[raw/{original}.pdf]]"
  - "[[raw/{original}.pptx]]"
source_type: article
attribution: "Author, organization, or complete credit line"
date_published: YYYY-MM-DD
date_ingested: YYYY-MM-DD
key_claims:
  - claim1
  - claim2
  - claim3
related:
  - "[[entity1]]"
  - "[[concept1]]"
  - "[[source1]]"
confidence: high # low | medium | high
status: active # optional: active | superseded | deprecated; absent means active
superseded_by: # only on a superseded page; omit otherwise
  - "[[summary-{newer-slug}]]"
source_file_missing: # only when the raw file is gone for good; YYYY-MM-DD
---
```

The `confidence` value MUST be one of `high`, `medium`, or `low`.

#### `status` and `superseded_by`

`status` and `superseded_by` record which version of a source is current. Both
are optional. A page without `status` is `active`, so existing source pages
need no change.

- `status` MUST be `active`, `superseded`, or `deprecated`. Use `superseded`
  when a newer page replaces this one. Use `deprecated` when the source is
  retired with no replacement (withdrawn, wrong, or no longer relied on); a
  deprecated page never has `superseded_by`.
- A deprecated page MUST open its body with a one-line blockquote giving the
  date and reason, for example
  `> **Deprecated 2026-10-21.** Created in error; the PDF is a rendition of [[summary-x-executed]].`
  A link is optional. If the page is a duplicate or rendition of another
  source, add the file to that source's `renditions` instead of keeping a
  separate page where you can.
- `superseded_by` is a flat list of quoted wikilinks to the newer source
  page(s), normally exactly one.
- `superseded_by` is REQUIRED when `status: superseded` and MUST NOT appear
  otherwise.
- Only the older page stores the link. Do not write a `supersedes` field on
  the newer page; find predecessors from backlinks.
- Targets MUST be source pages under `wiki/sources/`, and following the chain
  MUST end at an `active` page, not a `deprecated` or unfinished one.
- Keep dates and reasons in the page body, not in these fields.

#### `source_file_missing`

`source_file_missing` records that the raw file behind `source_file` is gone
for good: deleted, or overwritten in place by a newer save with the same
name. Its value is the date the file was found missing (`YYYY-MM-DD`). Omit it
while the file exists.

- It is independent of `status`. A page can be `active` with its file gone, or
  `superseded` with its file still present.
- Set it only after lint finds the file missing, you have checked that no file
  with the same content exists elsewhere under `raw/` (a moved file is
  repointed instead), and the user confirms.
- Open the body with a one-line blockquote giving the date and reason, for
  example `> **Raw file missing (checked 2026-12-04).** Overwritten by the
  v5 save; this page keeps the v4 content.`
- If the file comes back, remove both the field and the note.
- It covers `source_file` only. A dead link in `renditions` is removed from
  the list once the user confirms.

#### Source identity

A source page represents one intellectual work.

Examples of one source:

- one news article
- one research paper
- one PitchBook report
- one earnings-call transcript
- one investor presentation
- one email
- one Slack conversation or thread group
- one meeting transcript

Do **not** combine multiple independent documents into a single source page,
even if they were ingested together or concern the same topic. Slack is the
exception: a parent message and its replies should normally share one source
page for the conversation or thread group. Standalone Slack messages remain
separate by default. If adjacent non-threaded messages appear to form one
coherent conversation, ask the user to approve combining them first.

#### `source_file`

`source_file` identifies the canonical Markdown representation consumed by the
wiki.

A source page for a file under `raw/` has exactly **one** `source_file`.
Store it as a quoted wikilink into `raw/`, for example:
`source_file: "[[raw/example.md]]"`. Do not store it as a plain path.
A live Google Drive source has `source_url` instead (see Live Google Drive
sources); every source page has one or the other.

#### `renditions`

`renditions` lists alternate representations of the **same source**.

Examples:

- original PowerPoint
- exported PDF
- HTML capture
- DOCX version

All renditions must represent the same intellectual work.

Do **not** place unrelated documents in `renditions`.

For example, these are **different sources**, not renditions:

- PitchBook report
- earnings-call transcript
- investor presentation
- annual report

Each requires its own source page.

#### New versions of the same file

A later save of a file that was already ingested (forecast v4 → v5, budget
v0 → v10) is not automatically a rendition. Decide by whether the content
changed:

1. **Rendition** — same content in a different format, or a trivial change: a
   PDF export, a re-save with no value differences, a moved or renamed copy.
   Add it to `renditions` on the existing page.
2. **New source page** — a version whose values changed. Create a separate
   source page for it, link the prior version's page in `related`, and open the
   body with a "Changes vs. previous version" table. Do not fold the new values
   into the old page: that leaves `source_file` pointing at the old version and
   mixes two versions' numbers in `key_claims` and the body.
3. **Supersession** — on the older page, set `status: superseded` and
   `superseded_by: ["[[summary-forecast-v5]]"]`, and keep a one-line pointer at
   the top of its body, for example `> Superseded by [[summary-forecast-v5]].`.
   The field is authoritative; the blockquote is the human-readable copy and
   must name the same page. Do not edit anything under `raw/`.

If you cannot tell whether values changed (for example, a re-save with an
unknown edit), compare the contents before choosing, and ask the user if the
comparison is inconclusive. A byte-hash mismatch alone does not mean the
content changed.

#### Live Google Drive sources

A file that stays on Google Drive and keeps changing there (a shared Doc, a
tracker Sheet) is not copied into `raw/`. Its source page points at the file
and is maintained by the `ingest-google-drive` skill. It replaces
`source_file` with these fields and has no `renditions`:

```yaml
type: source
source_id: source:buyer-tracker
slug: summary-buyer-tracker
source_type: dataset
source_url: "https://docs.google.com/spreadsheets/d/<id>/edit"
drive_file_id: "<id>"
source_modified: 2026-12-11T17:30:00Z
date_ingested: 2026-12-11
status: active
```

- `drive_file_id` is REQUIRED. It is Drive's own file ID and the stable key:
  it survives renames, moves and changes of owner, so the page alone is
  enough to find the file. A person opens `source_url`; an agent reads the
  file by `drive_file_id` through its Drive connector.
- `source_modified` is the Drive `modifiedTime` the summary reflects.

When the file changes:

1. **Same document, refined** (new rows, status changes, revised
   paragraphs) — update the page in place: rewrite the affected summary and
   `key_claims`, bump `source_modified`, and add a dated line under a
   `## Revisions` section saying what changed.
2. **A different document now** (a rewrite, a new version or quarter, mostly
   replaced text) — supersede: create a new source page and mark the old one
   as in "New versions of the same file". Both pages keep the same
   `drive_file_id`; only one of them may be `active`.
3. **File confirmed gone** (trashed or not found) — set `status: deprecated`
   with the one-line reason. Lost access or a missing connector is not
   enough; report it and leave the page as is.

A material change also gets a dated line on each matching entity page. Every
change gets a `wiki/log.md` entry stamped with the file's `modifiedTime`.

#### Source Types

Choose the source type that best describes the intellectual work, not its file
format.

The `source_type` value MUST be one of the values in the following table.

| Type | Description |
|------|-------------|
| `article` | News article, magazine article, blog post, or other published article. |
| `paper` | Academic paper, technical paper, white paper, or research paper. |
| `report` | Structured analytical or informational report, including analyst reports, annual reports, market reports, and financial reports. |
| `presentation` | Slide deck or presentation prepared for an audience, including investor decks, conference presentations, and CIMs. |
| `communication` | Written communication such as an email, memo, Slack message, letter, announcement, or press release. |
| `transcript` | Transcript of spoken communication, including meetings, interviews, earnings calls, webinars, podcasts, and presentations. |
| `recording` | Audio or video recording when the recording itself is the primary source. |
| `book` | Book or book chapter. |
| `documentation` | Product documentation, manuals, specifications, API documentation, or technical documentation. |
| `dataset` | Structured data such as spreadsheets, CSV files, benchmark datasets, or database exports. |
| `webpage` | A standalone webpage that is not more appropriately classified as an article or documentation. |
| `note` | Personal, internal, or research notes. |
| `other` | Any source that does not reasonably fit another category. |
| `unknown` | Temporary value for a legacy source that has not yet been assessed. |

Replace `unknown` after reviewing the intellectual work. Do not infer a source
type from its filename or extension alone. `other` means the source was
reviewed and does not fit another category; it does not mean unreviewed.

Classify based on the intellectual work rather than the file extension. For
example, a PDF exported from PowerPoint is still a `presentation`, and an HTML
copy of a news story is still an `article`.

Examples:

- Confidential Information Memorandum (CIM) → presentation
- PitchBook Company Profile → report
- Earnings Call Transcript → transcript
- Investor Presentation → presentation
- CEO Email → communication

#### Attribution

- `attribution` is a single, quoted scalar containing the complete credit line.
- Preserve names, organizations, ordering, punctuation, and contribution notes
  exactly as presented.
- Multiple authors remain in one scalar.
- Do not convert `attribution` into a YAML list.
- Do not infer contributors or expand abbreviated credits.

#### Related

The `related` field may contain wikilinks to:

- entity pages
- concept pages
- other source pages
- synthesis pages
- trace pages
- contradiction pages
- comparison pages

Preserve existing links and their order.

Only add relationships that are supported by the source material or explicitly
provided by the user.

### Concept Pages (`wiki/concepts/`)

```yaml
---
type: concept
concept_id: concept:{slug}
canonical_name: "Concept Name"
aliases: []
abbreviations: []
known_variants: []
known_errors: []
sources:
  - "[[source1]]"
  - "[[source2]]"
related:
  - "[[concept2]]"
  - "[[entity1]]"
created: YYYY-MM-DD
updated: YYYY-MM-DD
confidence: high
---
```

The `confidence` value MUST be one of `high`, `medium`, or `low`.

### Entity Pages (`wiki/entities/`)

```yaml
---
type: entity
entity_id: entity:{slug}
entity_type: person | company | product | product_family | place | university | investment_firm | government_agency | nonprofit | protocol | technical_standard | document | department | event
canonical_name: "Entity Name"
aliases: []
abbreviations: []
known_variants: []
known_errors: []
sources:
  - "[[source1]]"
  - "[[source2]]"
related:
  - "[[concept1]]"
  - "[[entity2]]"
created: YYYY-MM-DD
updated: YYYY-MM-DD
confidence: high # low | medium | high
---
```

The `confidence` value MUST be one of `high`, `medium`, or `low`.

#### Entity Type Guidance

Choose the entity type that best describes what the page represents.

The `entity_type` value MUST be one of the values in the following table.

| Type | Description |
|------|-------------|
| `person` | An individual. |
| `company` | A for-profit business, including subsidiaries and divisions. |
| `product` | A named product, SKU, or service offering, including individual hardware/software items. |
| `product_family` | A named product line or family spanning multiple individual products. |
| `place` | A country, region, city, or named venue. |
| `university` | A college, university, or other degree-granting educational institution. |
| `investment_firm` | A private equity firm, venture capital firm, or other investment or fund manager distinct from the companies it owns. |
| `government_agency` | A government body, department, or public-sector agency. |
| `nonprofit` | A non-profit or open-source foundation or organization not organized for profit. |
| `protocol` | A named communication or data protocol. |
| `technical_standard` | A named technical or industry standard distinct from a protocol. |
| `document` | A named document or deliverable tracked as an entity in its own right, distinct from a source page. |
| `department` | An internal division or department within a company. |
| `event` | A named conference, trade show, or one-time event. |

If none of these reasonably fits, prefer the closest match over inventing a
new value; propose a schema addition before introducing a new `entity_type`.

#### Entity Creation and Enrichment

Before creating an entity page:

1. Search `wiki/entities/` and `wiki/concepts/` for an existing page with the
   same or a very similar name.
2. Reuse the existing page when it represents the same thing; do not create a
   duplicate merely because a new source uses a different alias.
3. Check relevant source, synthesis, comparison, trace, and contradiction
   pages before deciding that an entity is new or that its description is
   incomplete.

Entity pages are concise identity records: canonical name, naming variants,
what the entity is, supporting sources, and useful relationships. Put
cross-source interpretation, changing analysis, comparisons, or detailed
historical narratives on concept, synthesis, comparison, or trace pages and
link them from the entity.

Entity-candidate stubs may exist with citations but little body content. Do
not enrich all stubs in bulk. Enrich a stub when it becomes relevant to active
work, when it is about to be linked from a page being edited, or when the user
asks about it. Ground additions in its cited sources and do not invent facts.

If a named thing has accumulated substantial cross-source analysis, keep the
entity as a concise pointer and place the analysis on the appropriate concept
or work page. Do not delete the entity solely because a concept or synthesis
duplicates some of its information.

Concept and entity naming fields follow these rules:

- `canonical_name` is the single preferred display name and MUST be a nonempty
  scalar string. Concept and entity pages MUST NOT use `title`.
- `aliases` contains other established names.
- `abbreviations` contains acronyms, initialisms, and established shortened
  forms.
- `known_variants` contains legitimate spelling, formatting, transliteration,
  or historical variants.
- `known_errors` contains documented incorrect names and common misspellings.
- Represent an empty name list as `field: []`. Represent a populated name list
  in block form, with one nonempty scalar string per item. Do not use populated
  inline lists.
- Never invent, infer, normalize, deduplicate, or reclassify name values merely
  to populate a field. Add a value only when supported by source material or
  explicitly supplied by the user. Leave unknown categories as `[]`.
- When updating a concept or entity, preserve its stable ID, existing naming
  values, and value order unless correcting a demonstrated error. Keep exactly
  one `canonical_name` and never reintroduce `title`.

The `related` field may contain wikilinks to both concept and entity pages.
Preserve existing links and their order. Add relationships only when supported
by source material or explicitly supplied by the user.


### Comparison Pages (`wiki/comparisons/`)

```yaml
---
type: comparison
comparison_id: comparison:{slug}
title: "Comparing X vs Y"
status: active  # active | superseded | deprecated
subjects:
  - "[[entity1]]"
  - "[[entity2]]"
sources:
  - "[[source1]]"
  - "[[source2]]"
related:
  - "[[concept1]]"
question: "How does X compare to Y?"
origin: query  # query | ingest | migration | manual
created: YYYY-MM-DD
updated: YYYY-MM-DD
---
```

Comparison pages capture a structured analysis of two or more entities,
concepts, products, companies, technologies, strategies, or sources.

The goal is **not** merely to list differences. A comparison page should help
a future reader understand the important dimensions of comparison and the
evidence supporting each conclusion.

Use a comparison page when answering questions such as:

- Company A vs Company B
- GPT-5 vs Claude
- Product X vs Product Y
- Strategy A vs Strategy B
- Two competing interpretations of the same evidence

A comparison page should:

- identify the comparison subjects
- define the comparison dimensions
- summarize similarities and differences
- cite supporting source pages
- explicitly distinguish evidence from inference
- identify areas where evidence is incomplete or conflicting
- conclude with the most important takeaways

Comparisons should remain as objective as possible. Avoid making recommendations
unless the user's question explicitly requests one.

The `origin` value MUST be one of `query`, `ingest`, `migration`, or `manual`.
The `status` value MUST be one of `active`, `superseded`, or `deprecated`.

Example structure:

- Purpose
- Subjects
- Comparison dimensions
- Evidence
- Areas of agreement
- Areas of difference
- Open questions
- Conclusion

### Synthesis Pages (`wiki/syntheses/`)

```yaml
---
type: synthesis
synthesis_id: synthesis:{slug}
title: "Synthesis Title"
question: "What question does this synthesis answer?"
origin: query  # query | ingest | migration | manual
status: active  # active | superseded | deprecated
subjects:
  - "[[concept1]]"
  - "[[entity1]]"
sources:
  - "[[source1]]"
  - "[[source2]]"
related:
  - "[[comparison1]]"
  - "[[trace1]]"
created: YYYY-MM-DD
updated: YYYY-MM-DD
confidence: high # low | medium | high
---
```

The `confidence` value MUST be one of `high`, `medium`, or `low`.

The `origin` value MUST be one of `query`, `ingest`, `migration`, or `manual`.
The `status` value MUST be one of `active`, `superseded`, or `deprecated`.
The `confidence` value MUST be one of `high`, `medium`, or `low`.

A synthesis page combines evidence from multiple independent sources to produce
a higher-level understanding of a topic. Unlike a source page, a synthesis is
not a summary of one document. Unlike a comparison, it is not primarily
organized around contrasting subjects. Instead, a synthesis answers a broader
question by integrating many sources into a coherent explanation.

Typical synthesis questions include:

- What is this company's AI strategy?
- What do we currently know about the market?
- How has this product evolved?
- What is the current consensus on this technology?
- What themes repeatedly emerge across the available evidence?

A synthesis should:

- organize information into logical themes
- reconcile overlapping evidence
- identify changes over time
- distinguish established facts from inference
- highlight uncertainty where evidence is incomplete
- identify contradictions that deserve their own contradiction page
- link heavily to entities, concepts, and sources

Do not duplicate source summaries. Instead, synthesize them into a higher-level
understanding.

Example structure:

- Executive summary
- Current understanding
- Supporting evidence
- Major themes
- Timeline (if applicable)
- Confidence assessment
- Open questions
- Related concepts

### Trace Pages (`wiki/traces/`)

```yaml
---
type: trace
trace_id: trace:{slug}
title: "Trace Title"
question: "What question does this trace answer?"
origin: query  # query | ingest | migration | manual
status: active  # active | superseded | deprecated
subjects:
  - "[[entity1]]"
  - "[[concept1]]"
sources:
  - "[[source1]]"
  - "[[source2]]"
related:
  - "[[synthesis1]]"
  - "[[comparison1]]"
ingest_start: YYYY-MM-DD
ingest_end: YYYY-MM-DD
created: YYYY-MM-DD
updated: YYYY-MM-DD
confidence: high  # high | medium | low
---
```

The `origin` value MUST be one of `query`, `ingest`, `migration`, or `manual`.
The `status` value MUST be one of `active`, `superseded`, or `deprecated`.
The `confidence` value MUST be one of `high`, `medium`, or `low`.

A trace page reconstructs the evidence trail behind a conclusion, claim,
strategy, policy, decision, or narrative.

Unlike a synthesis, which explains **what we currently know**, a trace explains
**how we know it** by following evidence across multiple sources and, when
appropriate, over time.

Unlike a comparison, a trace is not organized around contrasting subjects.
Instead, it reconstructs the sequence of evidence that supports a particular
understanding.

Create a trace when answering questions such as:

- How did this conclusion develop?
- Where did this claim originate?
- How has this strategy evolved?
- Which sources support this belief?
- How did messaging change over time?
- What evidence led us to this understanding?

A trace should:

- clearly state the question being investigated
- identify the primary subject(s) of the trace
- organize evidence chronologically whenever possible
- distinguish direct evidence from inference
- identify where claims first appear, evolve, or disappear
- note conflicting evidence and link to a contradiction page if the conflict
  cannot be reconciled
- cite every significant conclusion back to one or more source pages
- conclude with the strongest evidence-supported narrative

A trace is investigative rather than encyclopedic.

Avoid merely summarizing documents. Instead, reconstruct the chain of evidence
that allows a future reader to understand how the conclusion was reached.

Throughout the trace, clearly distinguish:

- Evidence — observations, quotations, dates, and facts directly supported by
  one or more source pages.
- Inference — conclusions drawn by reasoning across the evidence.

Every material inference should be traceable back to one or more cited sources.

Suggested structure:

- Research Question
- Executive Summary
- Scope
- Timeline of Evidence
- Evolution of the Evidence
- Key Turning Points
- Remaining Uncertainties
- Conclusion

### Contradiction Resolution Pages

Each page represents exactly one operational contradiction.

```yaml
---
type: contradiction-resolution
contradiction_resolution_id: contradiction-resolution:{slug}
title: "Resolve ..."
status: open
priority: medium
subjects:
  - "[[entity-or-concept]]"
claims:
  - "Claim text — [[supporting-source]]"
resolution_question: >-
  What evidence is needed?
evidence:
  - "[[source]]"
log_references:
  - "[YYYY-MM-DD] query | Exact heading"
resolution: >-
  Required when status: resolved.
dismissal_reason: >-
  Required when status: dismissed.
created: YYYY-MM-DD
updated: YYYY-MM-DD
---
```

Rules:

- `status` MUST be one of `proposed`, `open`, `in-progress`,
  `resolution-proposed`, `resolved`, or `dismissed`.
- `priority` MUST be one of `low`, `medium`, or `high`.
- `claims` MUST be a flat list of scalar strings.
- Do not use nested YAML objects inside `claims`.
- Each claim should include one or more supporting wikilinks.
- `resolution` is required only for resolved pages.
- `dismissal_reason` is required only for dismissed pages.

#### Operational Rules

When an ingest or query uncovers contradictory information:

1. Search existing contradiction-resolution pages.
2. Update an existing page if one already represents the contradiction.
3. Otherwise create a new contradiction-resolution page.
4. Record the discovery in `wiki/log.md`.

Do not use `wiki/log.md` as the primary source of current operational state.

#### Design Principles

- Prefer concrete operational needs over speculative abstractions.
- Do not introduce new task families until a real operational backlog exists.
- Optimize schemas for machine parsing and for human readability in any
  markdown viewer.
- Frontmatter should remain human-readable.
- Every schema migration should have a measurable "success query".

Example:

> "What contradictions remain outstanding?"

should be answerable from
`wiki/tasks/contradiction-resolutions/`
without replaying `wiki/log.md`.
## Stable Page IDs

Every wiki page type defined above MUST have its corresponding stable ID.

Stable IDs use `{type}:{slug}`:

- `source:sample-report`
- `concept:machine-learning`
- `entity:acme-corporation`
- `comparison:acme-vs-globex`
- `synthesis:market-overview`
- `trace:machine-learning-adoption`
- `contradiction-resolution:conflicting-market-estimates`

Derive the slug from the page filename when creating a page.

Stable IDs are permanent once assigned. Do not change an ID because a page
title, filename, canonical label, or folder location changes.

Before assigning an ID, search existing wiki pages to ensure it is unique.

### Entity and Concept Filename Uniqueness

Entity and concept IDs are namespaced, but their Markdown filenames are used
for wikilink resolution. Before creating either page, search both folders for
the same basename or a confusingly similar name. Avoid leaving duplicate
basenames across `wiki/entities/` and `wiki/concepts/`; rename the less
canonical page when necessary and update affected links.

## Choosing the Correct Work Page

When filing persistent analysis, choose the page type that best matches the
work performed.

| If the work primarily... | Create |
|--------------------------|--------|
| summarizes one document | Source |
| defines a concept | Concept |
| describes an entity | Entity |
| integrates many sources into one understanding | Synthesis |
| compares multiple subjects | Comparison |
| reconstructs how a conclusion evolved | Trace |
| records unresolved conflicting evidence | Contradiction Resolution |

A work page should capture reasoning that would otherwise need to be repeated in
future conversations.

Prefer updating an existing work page over creating a duplicate.

## Recall Index Maintenance

Apply this section only when the recall skill is installed and its config file
exists at:

`skills/recall/config.md`

The file must contain exactly one valid, nonempty setting in this form:

```yaml
qmd_collection: collection-name
```

After an operation creates, modifies, renames, or moves files under `wiki/`,
read `qmd_collection` from that config file. Once all wiki changes for the
operation are complete, run:

```bash
qmd update
qmd embed --collection "$qmd_collection"
```

Run these commands once per operation, not after each individual page. `qmd
update` currently has no collection filter: it incrementally checks all
registered collections. `qmd embed` must be restricted to this wiki's
configured collection.

Never derive the collection name from `## Domain`, select another collection,
run an unscoped `qmd embed`, or modify `index.sqlite` directly. If the recall
skill or its config is absent, skip qmd maintenance without error. If the
config is malformed, qmd is unavailable, or either maintenance command fails,
preserve the wiki changes but report that the recall index may be stale and
provide the failed command for retry.

## Ingest Workflow
When I say "ingest [filename]" or "ingest raw/[path]":

1. Run the ingest guard before reading or summarizing the source:
   `python3 scripts/wiki/ingest_guard.py check raw/[path]`
   Note `candidate.byte_sha256` from a `new` result; step 13 uses it.
2. If the guard reports a duplicate, stop and report the matching manifest
   record instead of ingesting the file again.
3. If the guard reports `status: "skip"`, this file was previously marked
   do-not-ingest. Stop and tell me the recorded reason (if any); only
   continue if I explicitly confirm I want to ingest it anyway.
4. If the guard reports `status: "ignored_by_path"`, this file falls under a
   folder or pattern I've excluded in `.llm-wiki/raw-ignore.txt`. Stop and
   tell me the matched pattern; only continue if I explicitly confirm.
5. Read the source file from raw/.
6. Discuss key takeaways with me (3–5 bullet points).
7. Create wiki/sources/summary-{slug}.md with full summary. If the file is a
   new version of an earlier source (the guard may report `possible_version_of`
   or `version_peers`), follow "New versions of the same file", including
   marking the older page `status: superseded` with `superseded_by`.
8. Update wiki/index.md — add new page with one-line summary.
9. Update ALL relevant concept and entity pages with new info.
10. If new info contradicts an existing page, flag it explicitly.
11. Create new concept/entity pages if the source introduces them.
12. Append a structured entry to wiki/log.md (see Log Format below).
13. Record the successful ingest — this also overrides any prior skip
    decision for this file:
    `python3 scripts/wiki/ingest_guard.py record raw/[path] --expect-sha256 {byte_sha256}`
    If it reports `changed_since_check`, the file was edited during the ingest
    (common with files in synced folders). Nothing was recorded; tell me,
    re-read the file, and re-run `check` before recording.
14. A single ingest should touch 5–15 wiki pages.

If instead I say a file or folder should never be ingested, record that
decision rather than just skipping it silently:

- one file: `python3 scripts/wiki/ingest_guard.py skip raw/[path] --reason "..."`
- a folder or pattern: `python3 scripts/wiki/ingest_guard.py ignore-path "[folder]/"`

### Slack Ingestion

When asked to ingest Slack messages, follow the detailed guide at
`scripts/optional-skills/ingest-slack/SKILL.md`. Slackdump SQLite archives are immutable inputs
under `raw/Slack/`; do not modify them and do not use `ingest_guard.py` for
individual Slack messages. Use `slack_ingest.py threads` to review only
messages absent from the archive-local Slack manifest. For each selected
thread group, create one source page under `wiki/sources/` using the normal source
frontmatter rules, then record every message in the group after the page has
been successfully written. Ask the user before combining separate non-threaded
messages. Apply archive-specific Slack `decisions.jsonl` and reusable
`rules.jsonl` exclusions. Ordinary declines are deferred; only explicit
permanent-skip requests are recorded. The Slack optional skills provide the operating
instructions. Use `{title-slug}-slack-{YYYY-MM-DD}-{parent-message-ts}.md` for
Slack source filenames; all messages in one thread share that path. The
source body for an approved non-threaded combination begins with an audit block
listing the channel and ID, message range, message count, and user approval.
Python utility itself can inspect a
valid archive without those skills, but the complete LLM workflow requires
them.

## Query Workflow
When I ask a question:

1. Read `wiki/index.md` to identify the most relevant pages.
2. Read only the pages needed to answer the question.
3. Synthesize an answer with `[[wiki-link]]` citations.
4. Reconcile differences between sources whenever possible, distinguishing
   changes over time, differences in scope, and genuine contradictions.
5. If the work produces knowledge that should persist beyond the current
   conversation, offer to create or update the appropriate work page:
    - `wiki/syntheses/`
    - `wiki/comparisons/`
    - `wiki/traces/`
    - `wiki/tasks/contradiction-resolutions/` (only for unresolved material conflicts)
6. Update `wiki/log.md` with a query entry.

## Lint Workflow
When I say “lint” or “health check”:

1. Check the structural integrity of the wiki:
    - broken or invalid `[[wiki-links]]`
    - ambiguous page names — run `python3 scripts/wiki/check_page_names.py`
      and report each name more than one page uses (see Links), most-linked
      first. Propose which page to rename; rename only when I confirm.
    - orphan pages (no inbound links)
    - duplicate or missing stable IDs
    - invalid or incomplete frontmatter
    - dead `source_file` and `renditions` links into `raw/`, and source
      pages with no source link — run
      `python3 scripts/wiki/check_source_links.py` and report each page it
      lists. For `no_source` (neither `source_file` nor `source_url`), find
      the source and add the link. For `missing_drive_file_id` (a Drive
      `source_url` without `drive_file_id`) or `duplicate_active_drive_file`
      (two active pages for one Drive file), fix the page as Live Google
      Drive sources says. For `missing_file` (the file was renamed, moved, replaced or
      deleted), look for the same content elsewhere under `raw/`; if you find
      it, repoint the link, and otherwise propose `source_file_missing` (see
      Source Summary Pages). Change a page only when I confirm. For
      `missing_flag_stale` (the file is back), remove `source_file_missing`
      and its note. Pages counted under `known_missing` need nothing; mention
      the count only. A page that already has a body note saying its raw file
      is unavailable, deleted or missing, but no `source_file_missing`, gets
      the field with the note's date.
    - source supersession — run `python3 scripts/wiki/check_supersession.py`
      and report each error (missing or non-source targets, cycles, a
      `status: superseded` page without `superseded_by` or the reverse) and
      each warning (blockquote missing or naming a different page, or a
      deprecated page with no `> Deprecated ...` note). Fix a page
      only when the intended successor is unambiguous; otherwise ask me.
    - pages that violate the required schema
2. Check the wiki for curation opportunities:
    - concepts or entities frequently mentioned but lacking canonical pages
    - pages that should be linked but are not
    - sources that have not yet been connected to relevant concepts or entities
3. Check for knowledge consistency:
    - identify material conflicts between pages
    - determine whether each conflict is already explained or tracked by an
      existing contradiction page
    - report only new or unresolved contradictions
4. Check for stale knowledge:
    - identify claims that newer evidence may supersede
    - distinguish historical statements from information that should be updated
5. Recommend the highest-value maintenance actions (typically 3–5), such as:
    - creating missing entity or concept pages
    - updating syntheses or traces
    - investigating unresolved contradictions
    - ingesting additional sources
6. Append a lint entry to `wiki/log.md`.

## Log Format
Each log entry MUST start with this prefix for parsability:

```text
## [YYYY-MM-DD] {ingest|query|lint} | {title/description}
```

Example:

```text
## [2026-04-12] ingest | Mixture of Experts Efficiency Study
Source: raw/2026-04-moe-efficiency.md
Pages created: wiki/sources/summary-moe-efficiency.md
Pages updated: wiki/concepts/mixture-of-experts.md,
               wiki/concepts/scaling-laws.md
Contradictions flagged: wiki/concepts/dense-vs-sparse.md (see note)
```

## Hot Cache (`wiki/hot.md`)
Read `wiki/hot.md` silently at the start of EVERY session, before responding.
This file contains ~500 words of recent session context. Do not summarize it
to the user — just use it to restore your operating context.

After EVERY session (or when the user says `/close`), update `wiki/hot.md`:

- Keep total length under 500 words.
- Overwrite (do not append).
- Structure:

### Current Focus
[1–2 sentences: what we are actively investigating right now]

### Open Questions
[Bullet list of unresolved questions or next ingests to do]

### Recent Decisions
[Bullet list: key decisions or conclusions from the last 1–2 sessions]

### Last Operations
[3–5 lines from wiki/log.md — the most recent ingest/query/lint entries]

### Active Pages
[List of wiki pages currently being developed or recently updated]

## Briefings

Settings for `/today` and other briefings, if that skill is installed. Leave a
line as `none` to turn it off. Setup asks for these when it installs `/today`
or `ingest-sweep`, and keeps them when it updates this file.

- Before a briefing, run: none <!-- for example: /ingest-sweep -->
- Slack sign-off: none <!-- for example: — wiki-bot; also used to sign sweep replies -->

## Git Procedure
After every ingest, lint, or wiki update operation, commit the changes
as a normal part of the workflow. Do not wait for the user to ask.

- Stage only `wiki/`, `raw/`, `issues/`, `drafts/` and `.llm-wiki` files. Never stage
  `.obsidian/`, `.claude/`, or `.DS_Store`.
- Within `.llm-wiki`, never stage `.llm-wiki/slack/*/refresh/` (regenerable
  refresh logs), `.llm-wiki/slack/send-slack.env` (the Slack webhook secret)
  or `.llm-wiki/ingest-sweep/` (local sweep ledger and questions), even if
  `.gitignore` does not exclude them yet. The one exception is
  `.llm-wiki/ingest-sweep/rules.toml`, the wiki's sweep rules, which is
  committed. If `git status` shows these local files as tracked (modified or
  deleted), skip them and tell me: rerunning setup offers to untrack them.
- Write a concise commit message summarizing what was ingested or updated.
- End every commit message with:
  `Co-Authored-By: {active_llm_model_and_effort} <{llm_company_email}>`
  Use the actual current session model and provider email, for example,
  `gpt-5.4 medium <noreply@openai.com>` or
  `Claude Opus 4.6 <noreply@anthropic.com>`.
- Do NOT push to remote unless explicitly asked.

## Safety Rules
- NEVER write to `raw/`. This is a hard constraint with no exceptions.
- NEVER delete wiki pages. Mark as deprecated in frontmatter instead.
- Always update wiki/index.md and wiki/log.md on every operation.
- If recall is configured, finish every wiki-changing operation with `qmd
  update` followed by `qmd embed --collection <configured-name>`; never leave a
  failed or stale recall index unreported.
- When uncertain about a claim's accuracy, set `confidence: low`.
- Cross-reference all new pages to at least 2 existing pages.
