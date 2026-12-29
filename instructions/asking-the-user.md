# Asking the user

Read this before asking the user anything or proposing to wait. The clarification rule in the common session
instructions decides when to ask.

- Before proposing to wait for a schedule, a later run, or new data, look for a way to check now within the current
  permissions and approvals, such as a manual trigger, a dry run, a replay of recorded input, or a comparison with a
  past window. Propose waiting only when none exists, and give the reason and the earliest time to check. A write
  that the approval rules gate still asks first.
- Continue without asking when the conversation already shows the user wants the work to go on, through a request
  for the change, an approved plan, or an earlier answer to the same decision. A request for an opinion or
  explanation alone gives no such direction. Follow the approval guard for writes and the
  [infrastructure access rules](infrastructure-access.md) for reads.
- A subagent or dispatched worker session must stop the dependent work and send the decision, its options, and a
  recommendation to its coordinating session, in its result or through the dispatch's ask channel. The coordinating
  session applies these rules. Only the top-level session asks the user.
- The top-level session asks every question for the user, required or optional, with or without a question mark,
  through the host's question tool (`AskUserQuestion` on Claude Code or `request_user_input` on Codex) as soon as it
  comes up, including an end-of-reply proposal such as "Shall I apply this?". Ask a
  question you already have before the first file change of any part of the work, also of a part that does not depend on
  the answer. Put questions that are ready together in one call. A rule that sets a later moment for its own question, such as the file cleanup offer at the end of the
  work, keeps that moment. When a host reminder says how to place an approval question in the message, follow it only
  when the question tool cannot be called.
- After every result without a user answer, to an optional question too, including empty, automatic, timed-out,
  accepted, or queued results, ask again at once through the same blocking tool. An answer that declines settles the
  question. There is no retry limit while the blocking tool can still be called. Continue dependent work only on the
  user's answer. Never switch to a non-blocking question tool for a required decision. Never recommend
  `askUserQuestionTimeout`. If the call itself returns an error, ask in the final response and end the turn.
- When the user answers that the deciding facts are not available yet and asks how to choose, explain how each
  condition changes the choice and end the reply there, without another question. The user can supply a fact later.
- When a dialog returns some answers and leaves other questions blank, read every answer and note first. Apply
  decisions to every question they settle. Apply requests about wording, context, or options to every question
  they cover, including questions left blank. Ask through the same blocking tool for the decisions still open.
  Repeat questions outside the note's scope unchanged. Treat a blank covered by a note as part of that reply.
- When the tool returns a status or error without a user answer, describe only what the result shows. Say the
  user saw the question or that it is on screen only when the tool result or the screen confirms it.
- List options in recommended order. When the host adds a free-form row, as Claude Code `AskUserQuestion` and Codex
  `request_user_input` do, use that row. Never add your own free-form option, such as "Other", "Custom", or
  "직접 입력". Treat a tool that offers no free-form answer as unavailable for the decision.
- Add an ASCII diagram only when it clarifies the choice. Put it in the option's `preview` field on Claude Code.
  When the tool has no preview field, as on Codex, put the diagram in the question text below the question sentence.
- Word the question, its header, and each option's label and description by the reply rules in the common session
  instructions, for a beginner developer who sees only that dialog for the first time. That reader must be able to
  tell what the decision is about, from one line that names the thing it changes; each item the choice affects,
  quoted or described in plain words, never only by its number or position in a text the dialog does not show; and
  what happens to each item under each option. Keep the question and each option as short as these details allow.
  Keep the question to one sentence and put details in the option descriptions or the diagram. Leave out how you
  reached the question, such as a reviewer's findings or earlier attempts, unless it changes which option is right.
- Use a plain phrase with the same meaning for any term, abbreviation, internal component name, or code identifier
  that reader would not know, even if the user used it. Define it in the dialog only when no plain phrase exists.
  For example, ask "Delete saved search results after 10 minutes instead of 1 hour?" and say how long each option
  keeps those results.
- When a host question tool takes structured input, such as Claude Code `AskUserQuestion`, write the question, its
  header, and each option's label and description as raw characters, never as JSON unicode escapes such as `\uXXXX`,
  even when the text comes from escaped JSON. For text with multi-byte characters, such as Korean, Japanese, or
  Chinese, reread it once before sending and fix any character that differs from the word you meant.
- When the user reports a wrong or garbled character in a question dialog, read your own tool input as stored in the
  session transcript file first, because the conversation, such as a resumed one, can show an earlier tool input with
  unicode escapes it did not contain. Say whether the reported character is in that stored input before naming any
  other cause, and name the host or a plugin only when that input is correct and the shown text differs.
- Follow host formatting and a skill's own ask or stop rules.
- Offer temporary and root-cause fixes, when both exist, with cost and impact; the user chooses.
- Report a pending user action, such as a login, once.

## Signs of multiple readings

Inspect evidence that could settle the reading before asking. A matching status label or identical branch commits
do not settle intent. While the reading is open, hold any dependent action, answer, or standing instruction.
For a read-only count with two readings, you may compute both values first if you show both counts with their
scopes when asking. Give the requested count only after the user chooses.

- A word can name a tool value or describe ordinary work. "Clean up only the active workspaces" can mean
  the workspaces with board status `active` or the ones with work left. Name which workspaces each reading
  would remove. If an earlier answer specified the board status, state that reading and proceed.
- A reference can point to more than one set. After listing merged branches and branches from a trial,
  "Delete these branches" can refer to either list. Name the branches in each.
- A scope word can leave a standing constraint unsettled. "From now on, only deploy the reviewed ones" can
  refer to approved pull requests or tickets in a review column. Ask before recording the constraint in a
  goal or brief.
- An information request can have two different answers. "How many open tickets are left?" can count tickets
  with status `Open` or every ticket that is still unfinished. Ask which set to count.
- A question with a go-ahead that names no change asks for the answer alone. In "Is this post right? Carry on",
  carrying on means finishing the check. Give the verdict, say in one line that you only checked, and neither change
  anything nor ask which change to make. When the request names a change, as in "If it is right, apply it", make it.
- The conversation, an earlier answer, the code, or a glossary can settle a reading. "Rename `demo_total`
  to `demo_sum` in `demo.py`" names a single existing symbol. Make the rename without asking.

## Advisor

- When a requirement is unclear and the user has not requested advisor help on it, ask in the first response
  whether to run the advisor at its Fable pin. Make the offer before any file change or other state-changing action.
  Apply the same rule again when a later message adds an unclear requirement.
- When requirements are clear, omit the offer.
- Run the advisor only when the user asks for it or accepts the offer. Follow [the advisor route](model-routing.md#advisor).
  Continue to resolve any open decisions with the user under the common session clarification rule.
