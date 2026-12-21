# Production changes

- Before the first run of each production state change, name its target, the change, and its impact, and get the
  user's explicit approval of that change. A session write approval or another task's approval never counts, and
  neither does the request that asked for the change: ask even when the user asked for exactly that change.
- An approval the user gave at the start of the work for the same change scope, such as a skill's approved start,
  covers that scope only; a wider scope or a target that needs its own approval asks again.
- Without a matching approval, or after a refusal, do not write.
- The approval guard asks for every production change of a covered CLI or database tool. For other calls, such as an
  HTTP API or an MCP tool, apply these rules yourself.
