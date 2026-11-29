# Documentation files

Before writing or restructuring a README, read [README rules](readme-writing.md).
Before writing, shortening, or rewriting a summary or a document shared with colleagues, or Markdown that will be
published to Confluence or whose project requires one source line per rendered line, read
[shared text rules](shared-text.md).

Use [technical-design-writer](../skills/technical-design-writer/SKILL.md) only when the user explicitly
requests technical design work, such as a technical design document, architecture proposal, RFC, system
design, data design, API design, or design outline, or directly invokes that skill. Its Create and Improve
modes load the design-document workflow and the shared independent model validation rules. Do not load or
invoke the skill for ordinary documentation.

When you write or restructure a document, decide its reader first:

- A person: the document is published to a wiki, a site, or another place people read, or the repository marks it as
  written for people.
- A coding agent: the document is a repository document that the repository's agent instructions point to as
  working guidance.
- A document that meets neither definition, meets both, or is covered by a repository rule that says otherwise: ask
  once which reader it is before writing. For a document that meets both, offer to split it into a people-facing
  version and an agent-facing version.

For a document read by a person, express as a figure, table, or list everything that one of them shows more clearly
than prose:

- An ordered procedure as a numbered list or a flow figure.
- A branch as a decision figure or a condition table.
- A before-and-after state or a state change as a figure.
- Relationships between systems or tables as a diagram.
- Three or more items of one kind as a list or a table.

Put one sentence before each visual that says what it shows. Write prose only for the results, observed behavior, and
reasons the visual does not show, and no sentence that repeats what the visual shows.

For a document read by a coding agent, organize it as a rule reference:

- Open with what the document decides and what it leaves to which other document.
- Write one rule per list item, with its conditions and exceptions in the same item. Write combinations of
  conditions as a condition table.
- Keep a reason only when not knowing it could lead an agent to change the rule wrongly, as one line under the rule.
- Move measured evidence that applying the rule does not need, such as counts and samples, to an evidence table at
  the end of the section. Keep rule constants, such as thresholds, in the rule.
- Move dated decisions and superseded states to a final change-history section, and rejected options with their
  reasons to the repository's rejected-options record when it has one. Keep a date next to a rule only when it
  limits the rule's validity.
- Delete prose that only orients a human reader, and do not restate in prose what a table or flow in the same
  section shows.

When one topic exists both as a document for people and as a document for a coding agent, keep their decisions,
conditions, goals, and direction the same, though their wording and form differ. Before finishing a change to
either, list the decisions and rules the change touches and confirm that each is in the other with the same meaning.
When the other must change, change it in the same work, or report that it is missing the change.

Apply these content rules to every documentation file, including technical design documents and Markdown or
HTML that will later be published elsewhere:

- Name what the evidence actually observes, records, approximates, or calculates. An absent record proves
  only that no record was found unless the source would necessarily record that event.
- For a rate or proportion, state its denominator and any material exclusion or deduplication when known.
  Do not compare results as one metric when their population or outcome definition changed without saying so.
- When a number from delegated work, notes, or an earlier draft has not been checked against its raw source,
  confirm there what it covers, such as the stage, period, environment, and data size, and state that coverage
  with the number. Reuse a check already made against that source.
- In a document that describes current state, put dated progress, superseded observations, and dated change
  notes in a final change-history section unless a nearby claim needs them for its meaning or validity. Apply
  this to a new document or the part being written, not as an unrequested restructuring of existing text.
- When correcting a material claim, reconcile the statements that depend on it within the authorized scope,
  and report conflicts outside that scope without editing them.
- Embed an image or diagram that the reader needs instead of telling the reader to open a file path.

When a clear request changes something other than documentation, edit documents only where existing text that the
change made false needs correcting, and where a repository rule requires text for something the change adds, such as
a new command or option. When existing text describes the changed item without stating the value or behavior being
changed, and so stays true after the change, add no text about it. For example, asked to add a `--json` flag in a
repository whose rules list every flag in the README, add the README line for `--json`; asked to change the default
of an existing flag that the README describes without its default, change only the default.

For ordinary documentation, apply these writing mechanics directly:

- Write for high school students; basic development terms are allowed. Use concrete subjects and verbs,
  one claim per sentence, and one central idea per paragraph.
- Use the terminology order in the session instructions. Preserve literal identifiers and contract names,
  and use one term for each meaning.
- In Korean documents, choose wording from context, audience, genre, project usage, and natural collocation.
  Do not mechanically replace a familiar loanword or established expression with a supposedly purer or
  simpler alternative. Examples are evidence for a decision, not a global substitution table.
- Give each page one reader goal and each section one responsibility. Use at most three heading levels and
  keep Markdown prose lines within 120 characters, except for tables, URLs, code, and exact literals. Markdown
  that the line-break section of the shared text rules covers follows that section instead.
- Use a table for three or more comparable items with stable fields. In a document for a coding agent, use a
  diagram only when a complex branch, state change, interaction, boundary, dependency, or data relationship
  becomes clearer visually.
- Keep one detailed source for each topic, as one owner document. Elsewhere, refer to it by stable path and
  heading instead of repeating the rule, and verify every link and cited heading.
- Verify factual values, units, ranges, and guarantees against the source. An identifier or familiar
  convention is not evidence of a unit. Keep unspecified details unspecified, and label proposed choices
  separately from observed facts.

Chat replies use only the terminology and reply-format rules in the common instructions, plus the shared text
rules for a final report or a summary.
