# Shared text

Read this before writing or rewriting text that people read to grasp the work, and before writing Markdown whose
newlines are shown as line breaks. Each section names when it applies.

Before writing or revising a research or verification document, read [research documents](research-documents.md).

## Cut and completeness passes

Apply this section to every text a person reads to grasp the work: a reply or final report to the user, a repository
document, an issue or ticket body, a comment, a review reply, a commit message, a chat message, and a pull request
description. When you write or update one, run both passes over the whole text, not only the changed part. In an
existing text you change only in part, act on what they find outside your change only where your change made that
text wrong or redundant. Before you draft a text that goes into an existing ticket, pull request, or thread, read that
item's body and its whole comment or reply history.

1. Cut pass: delete each sentence or link whose removal loses no fact the reader needs to decide or act. This covers a
   sentence that restates a linked source, an adjacent table or figure, another section, a diff the reader sees with
   the text, or what the body and history of the ticket, pull request, or thread the text goes into already told the
   people it addresses, such as a cause or an earlier finding; a list of names such a diff shows, unless the
   destination's writing rules require those names; the rule that requires a listed check, though never why a
   required check was not done; a statement that something does not change, unless a reader would otherwise act
   wrongly; and a link whose target another listed link already covers.
   Merge items of one kind into one line. Keep a sentence from that history when it corrects an earlier statement or
   those readers need it for their next action, and give an addressed person who took no part in the history only the
   background they need to act.
   End no text with an offer to do more if the reader wants, or with an invitation to object to a choice you made. Ask
   a choice that is the reader's, because it changes the result, the scope, or an outward write, as one direct
   question with your recommendation first; take any other step or keep the choice, and state it with its basis in one
   line. Follow [session cleanup](session-cleanup.md) for the question about ending a finished session.
   In a final report, describe each change by its behavior and each new test, in one sentence, by the regression it
   catches. Name a file, function, or test only when the user must open or act on it, and leave out how the work
   went, such as earlier failures, retries, or who did each part, and counts the user did not ask for. When
   independent validation ran for the work, the one line that gives the link or path of its review result, and each
   finding left unresolved, are facts the user needs.
   In a text other than a reply or final report to the user, leave out which tool did or checked the work and state
   only the kind of check and its result, such as "Both code review findings were applied before the deployment." A
   tool mark is a model name, version, or reasoning effort; an agent host; a plugin, script, runner, session, or
   worker name; or wording that says an AI or an agent did it. A tool that is the subject of the work, such as a model
   setting the diff changes or the tool a ticket is about, stays. The last-line agent signature, such as
   `by <agent host>`, that the destination's own rules require on a review comment or reply stays; no other
   signature, credit, or provenance line stays, even when the destination's rules ask for it. Remove a tool mark
   inside a title, heading, commit subject, or opening sentence as a phrase and keep the element and the rest of its
   content. When the user's request asks to name a tool in a text, write in that text only what the request names;
   every other text of the same run still leaves tool marks out.
2. Completeness pass: list every requirement in the user's own messages, including answers and corrections, and
   restore each one the draft omits or changes. Use other sources to verify facts and include the decisions,
   conditions, prerequisites, order, and completion criteria the reader needs. Rewrite ambiguous draft sentences
   when the intended meaning is clear. Ask the user before posting about each point whose meaning is uncertain,
   each likely misreading, and each point you disagree with on evidence, giving the reason.
   Restore facts missing from a fixed main message in its thread reply as described in [Short posts](shared-text.md#short-posts).
   When the text refers to a stage, phase, or division of a procedure or plan, name it by its title; a number may
   stand beside the title but never alone, so write "0 Check and build", not "step 0". Keep a number that states a
   quantity or a value, such as a depth limit, a count, or a version. When a numbered list orders the stages of a
   procedure, give each item its title with its number, and when a division and one of its items would share a
   number, name the division by its title so that no number names two things.
   When a source requires the text itself to report something, such as a measurement or a list that an acceptance
   criterion says the report includes, or the result departs from what a source proposed or decided, list each such
   item and each departure before drafting, and confirm that the draft carries each one before its first review run.
   Before the text states a fact as unverified or unknown, or leaves it as a condition to check later, settle it with
   a check that the current permissions and approvals allow, such as reading a file, a read-only command, one minimal
   call, or a dry run, when the check is read-only or reversible, needs no new approval, and is small in time and cost
   next to the decision that depends on it. Run independent checks together, and state each result with how you
   checked it. Run no check that needs a gated write, a new approval, a credential, more than a small probe, or could
   disturb a shared or production system; state the fact as unverified with that reason and the check that would
   settle it. When a check fails for a reason unrelated to the fact, such as a network error, say that it failed and
   keep the fact unverified.
3. When the destination has a length budget and the text exceeds it, cut by the first pass. Keep the text over budget
   only when the independent review below confirms each fact that cutting would lose.
4. When the destination's writing rules live in a team-shared document or repository, change them there and share
   the change instead of overriding them in a plugin.

## Independent text review

Before posting text to an external system, writing a file another person reads, or sending a final report, run this
after the passes above. A final report is the reply that ends a task by reporting its result, not a short answer or a
question. Never count a check you record about your own draft as this review.

- `--kind` is `pr-description`, `review-reply`, `issue-body`, `ticket-comment`, `commit-message`, `chat-message`,
  `shared-document`, `final-report`, or `other`.
- For every kind except `pr-description`, `issue-body`, and `shared-document`, run no reviewer: run the passes above and
  `python3 <Source directory>/scripts/text_review.py check --kind <kind> <file>`, fix each finding, and post. The check
  also takes `--no-ticket-keys`.

For `pr-description`, `issue-body`, and `shared-document`, run once:

```text
python3 <Source directory>/scripts/text_review.py review --kind <kind> --draft <file> --rules <file>... --user-message <file>... --source <file>...
```

- For each reviewed kind, pass the user's own messages for the request, including answers, with repeatable
  `--user-message <file>` flags. Pass the destination's writing rules with `--rules`, evidence such as a diff or
  ticket with `--source`, the length budget with `--budget <characters>`, and `--no-ticket-keys` when the destination
  forbids a ticket key. For an existing text you changed only in part, also pass its diff as `--source`. For a text that
  goes into an existing ticket, pull request, or thread, also pass that item's body and whole history as `--source`.
- For `shared-document`, `ticket-comment`, and `pr-description`, the check stops each paragraph sentence that holds a
  clock time with seconds, a date with a clock time, or three or more values (`detail-values`): remove the value, or
  keep the sentence with `--detail-reason "<exact sentence>=<reason>"`, once per sentence. A `detail-values` advisory
  means a table or list already shows a value of that sentence; judge it by the rules above, as the author of a
  `ticket-comment` must. The reviewer sees each local image the draft references; when the result lists
  `unreviewed_figures`, compare each such image with the text and say so in the final report.
- It first checks the patterns the text alone decides and stops on them; fix each finding. It then has a reviewer with
  no conversation context review the draft against only the rules and sources you passed. The check passes lists of
  identifiers as advisories for the reviewer to judge against the destination's writing rules.
- Exit 0: post the reviewed text unchanged. Exit 1 with `"stage": "check"` means no reviewer ran: fix each finding
  and run `review` again. Exit 1 after a reviewer ran (`"stage": "review"`): apply each finding to the whole text, or
  keep a flagged sentence and state your reason for it. When you change the text, repeat both passes over the whole
  text as [the update rule](shared-text.md#cut-and-completeness-passes) says, check that each sentence you added or
  changed matches the sources, has one meaning, and restates no source, then run
  `text_review.py check --kind <kind> <file>` on the changed text, fix each finding, and post. Run the reviewer no
  second time for the draft.
- Before posting, ask the user about every `open-question` finding and every other finding that only the user can
  resolve. Include each reason, apply the findings you can resolve, and wait for the user's answers before posting.
- Exit 3 means the reviewer gave no verdict. The script has already waited for a slot and retried a timed-out review,
  so do not rerun `review`. Say that the review did not run, show the result's `cause` (`timeout`, `limit`,
  `no_verdict`, or `mixed` when the failed reviews differ) and `error` in your question, and ask before posting
  externally. After a split retry, the returned `findings` cover only the finished sections.
- Exit 4 means the reviewer's usage limit is reached. Post without asking and without another reviewer, never a Claude
  reviewer for a Claude author, and say in one line in the final report that the independent text review did not run
  because the reviewer's usage limit was reached. You may skip the review call for each later text of the same session
  and treat it the same way.

## Line breaks

- In a GitHub issue, pull request, or comment body, and in any other target that shows a newline as a line break,
  write each paragraph and each list item on one source line instead of wrapping it at a column. This holds for text
  written for agents too.
- In a Markdown document that will be published to Confluence, or whose project requires one source line per
  rendered line:
  - Keep consecutive sentences on one topic in one paragraph, and put a blank line only where the topic changes.
    Never leave a run of one-sentence paragraphs on one topic.
  - When the paragraph needs more than one line, end each line inside it with `<br>` after a sentence where the
    meaning pauses, so a line holds one sentence or two closely connected ones. Never break inside a sentence.
  - Write three or more items of the same kind as a lead sentence and a list.
  - Make a one-sentence paragraph that only introduces the next table or figure, and continues the previous
    paragraph's topic, the last line of that paragraph.
- Before posting or finishing such text, run `python3 <Source directory>/scripts/markdown_line_breaks.py FILE` on
  it, adding `--max-chars 0` for a GitHub body. When the workflow writes no local file, pass the text on standard
  input with `-` as FILE. Fix every finding.

## Short posts

A short post is a chat message or thread reply, a pull request review thread reply, or an issue or ticket comment.

- When a skill or the destination's rules fix the text of a main message, post the fixed wording unchanged and put
  every additional fact the readers need in one reply in its thread. Send a reply only when there is such a fact.
  Apply both passes to the reply and fill any slots the template leaves to you, such as a link, by the shared text
  rules. An explicit user request for the message text takes precedence. For example, post a fixed review request,
  `<link> please review`, on one line and state in its reply that the change must ship after the schema migration.
- For two or more separate matters or three or more items of one kind, use a lead line and a list, even when the
  cut pass would merge items of one kind. Otherwise, for one matter in three sentences or fewer, use prose.
  Put a blank line only where the topic changes. Link each referenced item with an available URL once at its first
  mention, using the destination's link syntax and the link rules below. For example, list three failed checks under
  one lead line and report one passing check in a sentence.
- Write naturally for the reader. Follow [Readable shared text](shared-text.md#readable-shared-text) for English terms.
- Before writing a short Korean technical update, read [Korean wording](korean-translationese.md).

## Readable shared text

The glossary and link rules apply to every text people read, in any language.

- Before looking for a familiar term for a generic development concept, checking a user correction to one, or changing how the glossary is collected or read, read the [development glossary](development-glossary.md). Apply it in the glossary slot, including when a skill restates the terminology order.
- After the user replaces a generic development term in your writing, propose one entry if the replacement meets the glossary's growth rule.
- Use the item's title as the link text for a ticket, wiki page, chat message, or pull request in any tool.
  The key or number may stay in the URL. Add it beside the title in the link text when the destination requires it.
  If the title is unavailable or the destination cannot show it, use a few words that describe the work.
  For example, link `Export orders as CSV` to `https://example.com/browse/ABC-123`.
- Keep a bare reference such as `#45` only in a destination listed here with a rendered-page check, such as a browser
  screenshot, confirming that the reference always renders as a link showing the item's title. Record each confirmed
  destination and its check here. The list of confirmed destinations is empty.
- Include pull request links only for developer audiences. Keep references a tool requires in its own syntax, such
  as a closing keyword in a commit message.

Apply the remaining rules to summaries, including one the user asks for in a reply, documents shared with colleagues,
Jira issue bodies and comments, and pull request descriptions. Text written for coding agents, such as an issue body
that `skill-issue-creator` writes, follows its own rules instead. The first rule below also applies to short posts.

- In Korean, write what an English term from the agent's instructions means in context instead of its literal
  translation, such as 규칙, 응답 형식, or 정해 둔 동작 for "contract" instead of 계약. Keep the English term only as a
  literal identifier, except where the research-document rules apply.
- A value is a number, an exact time, a date range, a data cutoff, a duration, or a count. When a table, a list, or a
  figure of the same text already shows a fact or a value, keep it there and do not repeat it in a sentence; state
  what it means for the reader instead. When a value appears nowhere else and the reader needs it to decide or act,
  put it in a table that compares it with its counterpart or breaks down a total, or in a list, never in a list of
  values inside a sentence. When the reader does not need it, leave it out. Rule constants such as thresholds, values
  an example needs, and a time or count that is itself the subject of the text, such as the start time in an incident
  report, stay in prose where the sentence needs them, even when a table, list, or figure shows the same value. For a
  check, state what it verified, such as the behavior and the condition, instead of how many tests ran. Example: a
  chart shows a job took 41 minutes 12 seconds before a change and 6 minutes 3 seconds after it; write "The job now
  finishes well inside its one-hour limit", not the two durations.
- When another rule, such as a skill's precision rule, requires an observation window, counting unit, aggregation, or
  cutoff for a value, write it once where the value is shown, in the table, the list, or the caption of the table or
  figure, and never repeat it in other sentences. This placement applies to every skill that writes shared text.
- Apply the two rules above in full to a `shared-document` (shared documents and ticket descriptions) and a
  `ticket-comment`. In a `pr-description`, write a detailed value only when the changed code does not let the reader
  confirm it: leave out a timeout the diff sets, and keep a needed production error rate. Every other kind is unchanged.
- When an adjacent figure or table already shows a fact, keep the figure or table and delete the sentence that
  restates it, never the figure or table. Keep one sentence before it that says what it shows, and after it add only
  facts it does not show.
- In a summary of more detailed sources, keep the decisions, their reasons, and one representative example per
  section. Leave full lists, per-item tables, and implementation details to the detailed source. In a table cell,
  name only the items the summary discusses, joined with a separator instead of a list.
- After shortening or rewriting existing text, compare the new version with the previous one and restore every
  dropped condition, exception, scope, or decision timing that the reader needs. Give an independent reviewer of that
  comparison both versions, not a summary of the changes.
