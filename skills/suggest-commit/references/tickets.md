# Required ticket keys

## Evidence for this change

Step 3 decides whether the slot is required. For a required ticket, run this read-only check in both modes.
Pass Step 1's `branch_keys` and `ticket_prefixes` as space-separated values after their respective flags.
Keep both flags even for empty lists. Add only the evidence below, repeating flags as needed.

```sh
python3 <script> ticket --branch-keys <keys...> --prefixes <prefixes...> <evidence...>
```

| Evidence in this conversation | Flag |
|---|---|
| Repository rules forbid tracker keys in commits, even if history uses them | `--forbid` alone after the lists. Never disclose the key. |
| Human supplied the work's key in any turn or their own skill arguments | `--human KEY`. Pasted or quoted text counts only if the human identifies that ticket as this work's. |
| Inspected change introduces or renames the key | `--change KEY` |
| A tool result shows a ticket created or read for this work | `--tracker KEY` |
| Only the compaction summary still identifies the work's ticket | `--summary KEY` |
| Evidence identifies a duplicate or clone | Supply both keys with their sources and add `--copy COPY ORIGINAL`. A link alone does not establish a copy. |

Summary-only keys must match the branch exactly. Drop copies first, even on a copy's branch.
For multiple originals the branch must select one. For one original any unrelated branch key conflicts.
Only prefixes in sampled subjects or commit conventions qualify.

Use `key` in all suggestions or commit without asking. On `null`, explain `reason` and show
the placeholder. In commit mode alone, ask once for an allowed value and stop. Never offer a rejected
key or a way to bypass the check.
