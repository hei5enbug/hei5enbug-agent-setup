---
name: document-to-confluence
description: >-
  Convert Markdown, HTML, PDF, DOCX, or Google Docs content into a Confluence page and keep the page
  synchronized with later source revisions. Use when importing, publishing, migrating, updating, or
  repairing documents in Confluence, including tables, links, images, attachments, diagrams, page
  structure, or text fidelity.
compatibility: >-
  Needs a readable source and a Confluence write path. Source extraction can use connected services,
  local converters, document parsers, PDF text extraction, or OCR. Without a required capability,
  produce the normalized content, body, and attachment plan that the user can publish manually.
  Diagram rendering needs a headless browser, and Mermaid source renders through Pele at an exact version.
  Image measurement uses the Python standard library.
---

# Document to Confluence

Use this English `SKILL.md` and its English references as the only executable sources.

Publish supported documents as Confluence pages while preserving their meaning, structure, relationships,
and useful visual content.

This skill separates source extraction from Confluence publishing. Select one source adapter, normalize
the source into the common document model, and then run one publishing workflow. Never skip normalization
by copying source markup directly into Confluence.

## Execution placement

Run each worker phase through the session's capability route; the main session keeps the phases marked
main, asks the user, and accepts the result.

| Phase | Owner |
|---|---|
| Source, target, update mode, and policy confirmation (Run configuration and Workflow 1) | main |
| Source and page-version reads, structure extraction, and normalization (Workflow 2–4) | `implementation` |
| Diagram rendering (Workflow 6) | `design` |
| Attachment upload and references (Workflow 6) | `implementation` |
| Body build, fidelity validation, and writing conventions (Workflow 5, 7, 8) | `implementation` |
| Version-protected save and read-back (Workflow 9–10) | `implementation` |
| Cleanup approval and final acceptance (Workflow 11) | main |

## Authority and resources

Higher-level Confluence instructions govern tool selection, credentials, comments, and destructive actions.
This skill reads no sibling skill and calls none.

Read only the references required for the current source and content:

| Reference | Read condition |
|---|---|
| `references/markdown.md` | The source is Markdown or Markdown text in the prompt. |
| `references/html.md` | The source is an HTML file, fragment, or rendered web document. |
| `references/pdf.md` | The source is a text PDF, layout PDF, or scanned PDF. |
| `references/docx.md` | The source is a DOCX file. |
| `references/google-docs.md` | The source is a native Google Doc. |
| `references/document-model.md` | Always, before converting extracted content. |
| `references/confluence-body.md` | Always, before building or repairing the Confluence body. |
| `references/attachments.md` | The document has images or other attachments. |
| `references/diagrams.md` | The document has diagrams or diagram source. |

If a required reference is absent, report the missing path and stop before the affected conversion or write.
Do not replace a missing contract with a guessed summary.

## Capability routing

Detect available capabilities before choosing mechanics. Prefer an existing connected or local tool that
preserves the required structure. Do not install a converter, run OCR through an external service, or upload
source content to another service without user authorization.

| Capability | Preferred path | Fallback |
|---|---|---|
| Confluence page access | Tool required by higher-level instructions | Produce the exact body and attachment plan for manual publishing. |
| Google Docs access | Authenticated Google Drive or Docs connector | Ask for an exported DOCX, HTML, or PDF file. |
| DOCX extraction | Structure-aware document converter or parser | Export through an available office application, then inspect the result. |
| PDF extraction | Text and layout extractor; OCR for image-only pages | Transcribe uncertain regions and mark them for user verification. |
| HTML extraction | DOM parser without executing untrusted scripts | Use visible static content and report content that requires rendering. |
| Diagram rendering | `scripts/render_diagrams.mjs`; Mermaid source through Pele per `references/diagrams.md` | Keep the source artifact and report that rendering remains. |
| Image measurement | `scripts/image_size.py` | Ask for verified pixel dimensions. |
| Body validation | `scripts/validate_body.py` | Apply the checklist in `references/confluence-body.md`. |
| Markdown text parity | `scripts/text_parity.py` for its supported subset | Compare source and normalized blocks manually. |
| Other source parity | Format-specific checks and block inventory | Compare the extracted model with the source side by side. |
| Column widths | `scripts/column_widths.py` | Estimate from the longest visible value and inspect the result. |

Keep the chosen method while the source, requirements, and available capabilities remain unchanged.
Re-evaluate it when one of those inputs changes.

## Run configuration

Resolve each value from the request and available evidence before asking the user. Ask only when the missing
choice would materially change the published result.

| Value | Required decision |
|---|---|
| Source | Exact file, URL, connected document, or prompt content and its format. |
| Source scope | Whole document, selected pages, named sections, or chosen tabs. |
| Target | Each existing page ID, or destination space and parent for a new page. |
| Update mode | Replace from source, merge selected sections, repair the current page, or adapted page: a people-facing version of agent-facing repository documents. |
| Included review data | Treatment of comments, tracked changes, annotations, speaker notes, and hidden content. |
| Staging directory | Writable, ignored repository path or a temporary directory accepted by the upload tool. |
| Layout | Page width, table layout, column widths, and image display widths. |
| Navigation | Page title and table-of-contents depth. |
| Language | Source language used for OCR, fonts, sentence boundaries, and text comparison. |

Before running an adapted page, read `references/adapted-pages.md`; for that page it replaces only the parts of steps
2, 5, 7, and 9 that it names, and the pre-save version check of step 9 still applies.

Confirm the target before the first external write. For updates, confirm the requested update mode when
replacing the whole page could discard content that has no source counterpart.

## Workflow

### 1. Apply Confluence policy

Follow the higher-level Confluence instructions before choosing or invoking any Confluence tool.
Discover the command or tool contract before a write. Record capability fallbacks that change the outcome.

### 2. Capture a stable source revision

Read the source with the selected format adapter. Record the strongest revision marker available:

- local file path, size, and modification time or content hash;
- Google Drive file ID and revision or modified time;
- URL and retrieval time for authorized HTML;
- page range and extraction method for PDF.

For an existing page, read the complete current body and version. A save replaces the body, so preserve
content outside the requested change and preserve existing macro identifiers.

Before extracting the source, find web edits. Compare that body with the baseline: the body built from the source
at the last publish, without kept web edits. Without that baseline, use the body of the last version this workflow
saved, found by its version message, when the tool can read it and the message names no kept web edit. Compare
text, link targets, image and attachment references, and block structure; ignore markup the editor adds without
changing content. Each difference is a web edit. Keep every web edit:

- When the source is a local Markdown or HTML file you may edit, port the edit into the source and record the new
  source revision.
- Otherwise, apply the edit when building the body in step 5, count it as an intentional difference in step 7,
  and report that the source lacks it.

Stop and ask the user which to keep when a web edit and the requested change alter the same block differently, or
a difference cannot be classified. Without a baseline, when the part of the page you will replace differs in content
from the source beyond what the request describes, show the user those differences and ask before continuing. Report
every web edit you kept.

### 3. Extract source structure

Use the selected source reference. Capture semantic content before presentation details:

- headings and their levels;
- paragraphs, lists, quotations, code, and callouts;
- tables, merged cells, captions, and footnotes;
- links and their targets;
- images, diagrams, attachments, and alternative text;
- ordering, grouping, and relationships between these blocks.

Do not infer unreadable text or missing structure. Keep uncertainty tied to the affected block and resolve
material uncertainty before publishing.

### 4. Normalize the document

Read `references/document-model.md`. Build a source-neutral block inventory with stable source locators.
Preserve words, numbers, hierarchy, ordering, table relationships, link intent, captions, and alternative text.

Remove source-application chrome, repeated headers or footers, and authoring-only controls only when the
source adapter establishes that they are not document content. Record intentional omissions.

### 5. Build the Confluence body

Read `references/confluence-body.md`. Map normalized blocks to supported Confluence structures.
Keep wording unchanged unless the user requested editing. Change containers and unsupported presentation,
not the source's meaning.

Use a native table-of-contents macro when navigation is useful. Apply one table-spacing and width rule
throughout the document unless the source requires a documented exception. Remove local filesystem paths
and replace unresolved relative links with useful page wording or a valid published destination.

### 6. Prepare diagrams and attachments

When diagrams exist, read `references/diagrams.md`. Render diagram source to images unless a working
Confluence macro is available and requested. Inspect every rendered image for overlap, clipping, missing
glyphs, routing errors, and excess whitespace before upload.

When attachments exist, read `references/attachments.md`. Upload each file before referencing it.
Measure raster images with `scripts/image_size.py` and preserve their aspect ratios. Do not invent attachment
IDs, media IDs, dimensions, or filenames.

### 7. Validate fidelity and body structure

Run `scripts/validate_body.py` and fix every finding in its declared scope.

For Markdown within the script's supported subset, run `scripts/text_parity.py`. For every other source,
compare the normalized block inventory with the source and the generated body. Check exact text and counts
for headings, paragraphs, lists, table rows and columns, links, images, diagrams, footnotes, and intentional
omissions. Inspect constructs that no tool can compare.

Re-read the source when its revision marker changes. Rebuild affected blocks and repeat validation.

### 8. Apply the writing conventions

Apply these conventions to every page this run writes. They govern placement and presentation only.
Content comes from the source and the user's request, so never add, remove, or reassign content on your own.
An explicit user limit, such as repairing only named problems, replacing one section, or publishing
unchanged, restricts the conventions to the permitted scope. Report the edits they would make outside that
scope instead of applying them. A web edit kept or ported in step 2 limits them the same way: do not apply a
convention that would undo it, and report that convention edit instead.

- **Change history.** On a page that describes current state, such as behavior, structure, or a procedure,
  move time-bound records that are not needed to interpret a nearby claim into a final section titled in the
  page language, such as "변경 이력" in Korean. These include progress of an ongoing operation, superseded
  observations, and dated change notes. Keep an as-of date, observation window, test result, or evidence
  limitation next to the claim it qualifies or supports when moving it would change the claim's meaning or
  apparent validity. Use a date column and a content column in chronological order, and keep the moved
  wording and facts. Add the section only when such records exist. Leave records in place on a page whose
  purpose is to record events, such as an incident report, meeting notes, or release notes.
- **Term explanations.** Render a glossary or term-definition list from the source, and term explanations
  the user requests, as one info panel titled in the page language, such as "용어 설명" in Korean. Place it
  immediately before the first body section, after any opening content such as a summary or table of
  contents. Do not create or move opening content to fit this position. Leave explanations inside body
  prose where they are. Group entries by topic when they are many. Write requested explanations for the
  readers the user names, and skip general development terms and terms those readers use in daily work.
  Include a qualifying term even when a table or paragraph also describes it. When the opening layout puts
  opening prose in an overview or background section, treat that section as opening content and place the
  panel at its end.
- **Expandable detail.** Preserve an expandable block that the source contains. Add one only when the user
  asks to collapse or restructure detail, and only for supporting detail that the visible conclusion does not
  need. Keep the decision, material conditions, evidence limitations, and the comparison basis visible. Give
  the block a descriptive title in the page language and keep its content and links. Use the markup in
  `references/confluence-body.md`. Treat the collapsed and expanded views as unverified until the saved page
  is read back. If a block added on request then does not show its title and content, replace it with visible
  content and report it; report a failed source block without removing its content.
- **Opening layout.** Apply this layout by default to a page this run creates. When republishing an existing
  page whose current body already uses it, keep it. Apply it to any other existing page only when the user
  asks for it. When the user asks to publish unchanged or limits the edit to named parts, apply none of it,
  including heading spacing, outside the permitted scope.
  - When the body has a table of contents, put the native macro first in the body and use its bullet-free
    style. Set its `maxLevel` to the deepest heading level the body uses, so lower-level headings appear
    indented under their parents. Do not add a heading such as "목차" above it. Replace a hand-written
    contents list and its heading, such as one carried over from a Markdown source, with the macro. Headings
    often carry their own numbers, so list markers duplicate them. If the write format cannot store the style,
    keep the default and report it.
  - When the body has a table of contents, move opening prose that precedes the first heading into a section
    below it. Title it "개요" in Korean, or the page-language equivalent, when the prose explains the page's
    purpose or overall behavior, and "배경" when it explains why a problem or investigation arose. Keep the
    prose unchanged. Without a table of contents or opening prose, leave the opening as it is.
  - Space each heading from the block before it as "Heading spacing" in `references/confluence-body.md`
    describes, including the first heading after the table of contents.
- **Layout.** Apply the column-width and line-break rules in `references/confluence-body.md` to every table,
  paragraph, and cell, including the panel and the change-history table.
- **Suggestions.** In the report, list content that seems outside the page's purpose or better suited to
  another target page, and terms the readers may not know that the page leaves unexplained. Do not apply
  them; the user decides.

Record every move and requested addition in `convention_edits`. Run `scripts/validate_body.py` again.
Compare the edited body with the body validated in step 7 and confirm that every text difference is a
recorded convention edit or a line-break change.

### 9. Save with concurrency protection

Immediately before saving, read the target page version again. If it differs from the version captured in
step 2, return to step 2 and repeat the web-edit comparison with the new page body. When this run already ported
a web edit into the source, stop and report both versions instead. Do not overwrite another editor's changes.

Confirm that the source revision is unchanged. Send the complete body and a version message that names the
source, the change, and any kept web edit. Compose oversized requests from complete blocks before the write.
After the save, keep the saved body without kept web edits in the staging directory, named by page ID and the
new version, as the next baseline.

### 10. Verify the stored result

Read the saved page in rendered or stored form. Compare its title, hierarchy, text, tables, links, images,
attachments, macros, and version with the validated body. Inspect visual layout when the host can display it.
Confirm that every inline comment marker listed before the save is in the stored body.
Report any capability fallback and any item still requiring user verification.

### 11. Clean up with approval

List obsolete attachments or temporary external artifacts and explain why each can be removed.
Delete an attachment, comment, or external artifact only after explicit user approval.

## Update contract

Treat the captured source revision and normalized block inventory as the update baseline.
When republishing:

1. Identify source blocks that were added, changed, moved, or removed.
2. Distinguish source-derived page content from Confluence-only content.
3. Apply the requested update mode without silently deleting Confluence-only content.
4. Preserve stable attachment names and macro identifiers when their semantic content remains.
5. Re-run extraction when the source format or exporter changes because block boundaries may change.
6. When the page has inline comment markers, convert, restore, and check them as
   `references/confluence-inline-comments.md` describes.

## Rules for every source

- Preserve factual content, hierarchy, negation, uncertainty, units, and link intent. Change ordering only
  through recorded convention moves.
- Preserve source structure when Confluence supports it. Record every deliberate structural downgrade.
- Never publish OCR text, malformed tables, or ambiguous reading order as verified content.
- Never expose local paths, credentials, hidden document data, or unsupported private links.
- Never claim source parity from a validator that does not support the source construct.
- Confirm the target before the first write and verify the stored page after every write.
- Ask before permanent deletion.

## Bundled resources

| Path | Contract |
|---|---|
| `scripts/image_size.py` | Reads PNG, JPEG, and GIF dimensions. Reports unsupported or truncated input and calculates a clamped display size. Usage: `image_size.py [--display-width DISPLAY_WIDTH] images [images ...]`. |
| `scripts/column_widths.py` | Produces integer column-width ratios and rejects impossible floors or incomplete image constraints. Usage: `column_widths.py --columns COLUMNS [--total TOTAL] [--char-width CHAR_WIDTH] [--padding PADDING] [--min-width MIN_WIDTH] [--wide-char WIDE_CHAR] [--narrow-char NARROW_CHAR] [--floor FLOOR]`. |
| `scripts/text_parity.py` | Compares text for its declared Markdown subset and reports unsupported constructs. Usage: `text_parity.py [--drop DROP] [--drop-title] [--context CONTEXT] source body`. |
| `scripts/validate_body.py` | Checks mechanical Confluence body rules within its declared scope. Usage: `validate_body.py [--attachments [ATTACHMENTS ...]] body`. |
| `scripts/storage_body.py` | Converts the validated HTML body to storage format, keeping the contents macro with its identifier, attachment images with sizes, column widths, empty paragraphs, single line breaks, rules, and in-page anchors. Fails naming any construct it does not map. Usage: `storage_body.py [--output OUTPUT] body`. |
| `scripts/comment_markers.py` | `restore` re-wraps each previous inline comment selection in a new storage body and refuses to guess a place; `check` lists marker references missing from a read-back body. Usage: `comment_markers.py restore [--anchor REF BEFORE SELECTION AFTER] [--anchors ANCHORS] --output OUTPUT previous new` and `comment_markers.py check previous readback`. |
| `scripts/render_diagrams.mjs` | Captures elements of local HTML under valid, unique names (`id`, or `diagram-N` without one) and always closes the browser. Usage: `render_diagrams.mjs --html FILE --out DIR [--selector CSS] [--scale N] [--browser PATH] [--strip-prefix PREFIX] [--no-sandbox]`. |
| `assets/diagram-template.html` | Provides a starting point for consistent HTML and CSS diagrams. |

Run each script with its usage line above. Read `--help` only when the usage line fails.
