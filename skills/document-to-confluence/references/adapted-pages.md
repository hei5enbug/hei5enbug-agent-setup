# Adapted pages

## Adapted page

An adapted page is the people-facing version of one or more agent-facing repository documents. Its words and form
differ from those documents on purpose, and its decisions, conditions, goals, and direction stay the same. Run a page
as an adapted page only when the run configuration's update mode is `adapted page`. For that page this reference
replaces the rules of steps 2, 5, 7, and 9. Every other step, including `scripts/validate_body.py` in step 7 and the
writing conventions in step 8, applies unchanged.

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
3. Report every item that has no place. Never report full fidelity while one remains.

Run `scripts/text_parity.py` or the block inventory between the working source and the page body only.

### Steps 2 and 9: baseline

- Step 2 compares the page with the body saved by the last publish of this workflow, kept exactly as published,
  including every kept web edit. A web edit kept at that publish is not reported again. Keep each web edit as step 2
  says, with the working source as the source you may edit; never port one into an agent-facing source. When no saved
  body exists, use step 2's rule for a missing baseline.
- After the save in step 9, keep the body exactly as published, including kept web edits, as the next baseline. Keep
  it with the working source and the figure sources, named by page ID and the new version, so the next run can
  rebuild the page.

### Reporting

When an agent-facing source changes a decision or rule that an adapted page states, report the page as needing an
update in the same work.
