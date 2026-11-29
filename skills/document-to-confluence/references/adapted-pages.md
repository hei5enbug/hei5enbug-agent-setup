# Adapted pages

## Adapted page

An adapted page is the people-facing version of one or more agent-facing repository documents. Its words and form
differ from those documents on purpose, and its decisions, conditions, goals, and direction stay the same. Run a page
as an adapted page only when the run configuration's update mode is `adapted page`. For that page this reference
replaces only the parts of steps 2, 5, 7, and 9 that the sections below name. Every other rule of those steps, including
`scripts/validate_body.py` in step 7, the writing conventions in step 8, and the pre-save version check in step 9,
applies unchanged.

### Sources and working source

- The run configuration lists the agent-facing source files. Never edit one of them.
- Write the page's own working source for people, as Markdown. When the request does not say where it lives, ask once
  before writing it. Never add it to the agent-facing documents, and keep it outside the folders that hold them.
- Write the working source for a reader who is a person:
  - Show an ordered procedure as a numbered list or a flow figure, a branch as a decision figure or a condition
    table, a state change as a figure, relationships between systems or tables as a diagram, and three or more items
    of one kind as a list or a table.
  - Put one sentence before each visual that says what it shows.
  - Write prose only for results, observed behavior, and reasons that the visual does not show, and no sentence that
    repeats what a visual shows.
- Keep the figure sources next to the working source.

### Step 5: wording

Build the body from the working source. Its wording governs, not the agent-facing sources'. Keep that wording
unchanged, as step 5 says for any source.

### Step 7: meaning check

Check fidelity by meaning, not by text parity with the agent-facing sources.

1. List every decision, condition, exception, order, goal, and completion criterion that the page states, or that the
   agent-facing sources state at the page's level.
2. Map each item to its place on the page, as a sentence, table, list, or figure, or to
   `left to the repository: <path> '<heading>'`. Before accepting the second form, check that the path exists and
   holds that heading.
3. List every rule, requirement, condition, and constraint that the page states as a page item, and map each back to
   an item of the agent-facing sources. Check the page text itself, not only the list from step 1.
4. Report every source item that has no place on the page as missing, and every page rule or requirement that maps to
   no source item as unsupported. Never report full fidelity while either remains.

Run `scripts/text_parity.py` or the block inventory between the working source and the page body only.

### Steps 2 and 9: baseline storage

This section replaces only the choice of baseline in step 2 and the baseline storage at the end of step 9. It does not
replace the rest of step 9.

- Step 2 compares the page with the body saved by the last publish of this workflow, kept exactly as published,
  including every kept web edit. A web edit kept at that publish is not reported again. Keep each web edit as step 2
  says, with the working source as the source you may edit; never port one into an agent-facing source. When no saved
  body exists, use step 2's rule for a missing baseline.
- Step 9 still applies in full before the save: immediately before saving, read the target page version again, and
  when it differs from the version captured in step 2, return to step 2 and repeat the web-edit comparison with the
  new page body. When this run already ported a web edit into the working source, stop and report both versions
  instead of overwriting another editor's changes. Confirm that the source revision is unchanged, and send the
  complete body with the version message step 9 describes.
- After the save in step 9, keep the body exactly as published, including kept web edits, as the next baseline. Keep
  it with the working source and the figure sources, named by page ID and the new version, so the next run can
  rebuild the page.

### Reporting

When an agent-facing source changes a decision or rule that an adapted page states, report the page as needing an
update in the same work.
