import { atom, read, update } from "claude-code";
import { judgeCall } from "./call-gate.js";
import { callEffortFor, claudeModelId, claudeRolePins, effortAllowed, mergeRequest, modelRegistry, requestedPin, typedWordsAreTheUsers, userRequest, workerPolicy } from "./registry.js";

const WORKER_AGENT = "hei5enbug-agent-setup:worker";
const HIDDEN_AGENTS = /^(general-purpose|explore|plan|claude)$/i;
const FORK_DENIAL =
  "Forking the current conversation is disabled while hei5enbug-agent-setup is installed. Use `hei5enbug-agent-setup:scout` or `hei5enbug-agent-setup:worker`, another defined agent, or the main session.";

const BUILT_IN_DENIAL =
  "The built-in agent is disabled while hei5enbug-agent-setup is installed. Use `hei5enbug-agent-setup:scout` or `hei5enbug-agent-setup:worker`, another defined agent, or the main session.";

const PLUGIN_AGENT = /^[^:]+:/;
const RETENTION_MS = 7 * 24 * 60 * 60 * 1000;
const STORE_KEY = "roles";
const REQUEST_KEY = "requests";
const USER_PROMPT_ORIGINS = ["composer", "bridge", "sdk"];
const UNSTAMPED_ORIGIN = "unclassified";
const NO_REQUEST = { models: [], efforts: [] };
const MARKER = "hei5enbug-agent-setup mod: role pinning active";
const markerSession = atom({ plugin: "hei5enbug-agent-setup", key: "roleMarkerSession" }, null);
const REFUSAL_TEXT =
  "This subagent ran on a model other than its pinned model, so hei5enbug-agent-setup stopped it. Its result must not be accepted.";
const TOOL_DENIAL =
  "This subagent ran on a model other than its pinned model, so hei5enbug-agent-setup denies its tool calls.";
const RESULT_WARNING =
  "Warning: this subagent ran on a model other than its pinned model. Do not accept its result; redo the work through another allowed path.";

let storeQueue = Promise.resolve();
const callEfforts = new Map();

function isRecord(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function prunedRoles(stored, now) {
  const roles = {};
  if (!isRecord(stored)) return roles;
  for (const [sessionId, entries] of Object.entries(stored)) {
    if (!Array.isArray(entries)) continue;
    const kept = entries.filter((entry) => isRecord(entry) && typeof entry.time === "number" && entry.time >= now - RETENTION_MS);
    if (kept.length > 0) roles[sessionId] = kept;
  }
  return roles;
}

function updateRoles($, change) {
  const run = storeQueue.then(async () => {
    const now = await $.clock.now();
    const sessionId = await $.session.id();
    const roles = prunedRoles(await $.store.get(STORE_KEY), now);
    roles[sessionId] = change(roles[sessionId] ?? [], now);
    await $.store.set(STORE_KEY, roles);
  });
  storeQueue = run.catch(() => undefined);
  return run;
}

function prunedRequests(stored, now) {
  if (!isRecord(stored)) return {};
  const live = Object.entries(stored).filter(([, item]) => isRecord(item) && typeof item.time === "number" && item.time >= now - RETENTION_MS);
  return Object.fromEntries(live);
}

async function sessionRequest($) {
  const stored = await $.store.get(REQUEST_KEY);
  const item = isRecord(stored) ? stored[await $.session.id()] : undefined;
  const listed = (value) => (Array.isArray(value) ? value.filter((name) => typeof name === "string") : []);
  return isRecord(item) ? { models: listed(item.models), efforts: listed(item.efforts) } : NO_REQUEST;
}

function saveRequest($, request) {
  const run = storeQueue.then(async () => {
    const now = await $.clock.now();
    const sessionId = await $.session.id();
    const { [sessionId]: _replaced, ...others } = prunedRequests(await $.store.get(REQUEST_KEY), now);
    const empty = request.models.length === 0 && request.efforts.length === 0;
    await $.store.set(REQUEST_KEY, empty ? others : { ...others, [sessionId]: { ...request, time: now } });
  });
  storeQueue = run.catch(() => undefined);
  return run;
}

function isUserPrompt(e) {
  return e.agentId === undefined && e.isMeta !== true && (e.origin === undefined || USER_PROMPT_ORIGINS.includes(e.origin.kind));
}

function isUnstampedPrompt(e) {
  return e.agentId === undefined && e.isMeta !== true && e.origin?.kind === UNSTAMPED_ORIGIN;
}

async function recordRequest($, e) {
  if (!(await typedWordsAreTheUsers($))) return;
  const request = userRequest(await modelRegistry($), e.text);
  const earlier = await sessionRequest($);
  const unchanged = request.models.length === 0 && request.efforts.length === 0 && earlier === NO_REQUEST;
  if (!unchanged) await saveRequest($, request);
}

function answeredText(result) {
  const record = isRecord(result?.result) ? result.result : {};
  const answers = isRecord(record.answers) ? Object.values(record.answers) : [];
  return [...answers, record.response].filter((text) => typeof text === "string").join("\n");
}

async function recordAnswer($, e, next) {
  const result = await next(e);
  if (e.agentId !== undefined || result.deny !== undefined || result.isError === true) return result;
  try {
    const added = userRequest(await modelRegistry($), answeredText(result));
    if (added.models.length > 0 || added.efforts.length > 0) await saveRequest($, mergeRequest(await sessionRequest($), added));
  } catch (error) {
    $.ui.log(`hei5enbug-agent-setup could not record the model named in a dialog answer: ${error}`, { to: "debug" });
  }
  return result;
}

async function sessionEntries($) {
  const stored = await $.store.get(STORE_KEY);
  const entries = isRecord(stored) ? stored[await $.session.id()] : undefined;
  return Array.isArray(entries) ? entries.filter(isRecord) : [];
}

export async function rolePins($) {
  const pins = new Map();
  for (const entry of await sessionEntries($)) {
    if (typeof entry.agentId !== "string") continue;
    pins.set(entry.agentId, { model: typeof entry.model === "string" ? entry.model : "", effort: typeof entry.effort === "string" ? entry.effort : "" });
  }
  return pins;
}

async function findByAgent($, agentId) {
  return (await sessionEntries($)).find((entry) => entry.agentId === agentId);
}

async function findByToolUse($, toolUseId) {
  return (await sessionEntries($)).find((entry) => entry.toolUseId === toolUseId);
}

function markMismatch($, agentId) {
  return updateRoles($, (entries) => entries.map((entry) => (entry.agentId === agentId ? { ...entry, mismatch: true } : entry)));
}

function recordRole($, entry) {
  return updateRoles($, (entries, now) => [...entries.filter((item) => item.agentId !== entry.agentId), { ...entry, time: now }]);
}

function replacedAgentResult(result) {
  const record = isRecord(result.result) ? result.result : {};
  return {
    result: { ...record, content: [{ type: "text", text: RESULT_WARNING }] },
    context: [...(Array.isArray(result.context) ? result.context : []), RESULT_WARNING],
  };
}

function unpinnedDenial(name, reason) {
  return `hei5enbug-agent-setup could not verify the model pin for ${name} (${reason}), so it did not start the agent. Use another defined agent or the main session.`;
}

function prefixReason(table, name) {
  if (table.installsUnusable !== undefined && PLUGIN_AGENT.test(name) && !table.registryNames.has(name)) {
    return table.installsUnusable;
  }
  return table.prefixes.find((item) => name.startsWith(item.prefix))?.reason;
}

function pinnedOrCovered(table, name) {
  return table.pins.has(name) || table.denials.has(name) || prefixReason(table, name) !== undefined;
}

function fallbackDenial(root, name, access) {
  const writes = access === "write" ? " --add-dir <dir> for each directory it may write" : "";
  const mcp = access === "write" ? " Add --mcp only when the assignment needs MCP tools or network." : "";
  return (
    `${name} failed model verification, so hei5enbug-agent-setup denied this spawn once. Run its fallback through the role runner: ` +
    `python3 ${root}/scripts/role_runner.py agent --name ${name} --fallback --assignment <file> --result <file>${writes}.${mcp}`
  );
}

async function consumeRetryNotice($, name) {
  const last = (await sessionEntries($)).filter((entry) => entry.agent === name).at(-1);
  if (last?.mismatch !== true || last.retryNoticeIssued === true) return false;
  await updateRoles($, (entries) => entries.map((entry) => (entry.agentId === last.agentId ? { ...entry, retryNoticeIssued: true } : entry)));
  return true;
}

export function registerAgentGuard(on) {
  on("agent.offer", { agent: HIDDEN_AGENTS }, () => ({ isOffered: false })).catch(($, e, next) => next(e));

  on("agent.spawn", { fork: true }, () => ({ deny: FORK_DENIAL })).catch(($, e, next) => next(e));

  on("agent.spawn", { subagentType: HIDDEN_AGENTS }, () => ({ deny: BUILT_IN_DENIAL })).catch(($, e, next) => next(e));
}

async function carriedCallEffort($, registry, agentId, pin) {
  const earlier = await findByAgent($, agentId);
  return earlier?.model === pin.model ? callEffortFor(registry, earlier.call_effort, pin) : undefined;
}

function workerModelDenial(registry, policy, asked) {
  const aliases = policy.models.map((id) => Object.entries(registry.pins).find(([key, value]) => value === id && key.startsWith("claude-"))?.[0].slice(7) ?? id);
  return `hei5enbug-agent-setup denied model ${JSON.stringify(asked)} for ${WORKER_AGENT}: the implementation_worker setting allows only ${aliases.join(" or ")}. Pass one of them as the Agent call's model.`;
}

async function workerCallPin($, registry, policy, e) {
  const asked = e.resume === undefined && typeof e.model === "string" ? e.model : undefined;
  if (asked === undefined) return {};
  const model = claudeModelId(registry, asked);
  if (model === undefined || !policy.models.includes(model)) return { deny: workerModelDenial(registry, policy, asked) };
  return { pin: { model, effort: effortAllowed(registry, model, policy.pin.effort) ? policy.pin.effort : policy.fallbackEffort } };
}

async function resumedPin($, e) {
  const agentId = e.resume?.agentId;
  const earlier = typeof agentId === "string" ? await findByAgent($, agentId) : undefined;
  return earlier === undefined ? undefined : { model: earlier.model, effort: earlier.effort };
}

function modelUnavailable(error, model) {
  if (typeof error !== "string") return false;
  const escaped = model.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const name = `(?<![\\w.@:/-])${escaped}(?![\\w.@:/-])`;
  return new RegExp(`${name}['\"\x60]?\\s+(?:(?:is|was)\\s+)?(?:not found|not available|unavailable|does not exist)\\b`, "i").test(error)
    || new RegExp(`\\b(?:unknown|unavailable)\\s+model\\s+['\"\x60]?${name}`, "i").test(error);
}

async function pinSpawn($, e, next, unrecorded, options) {
  const table = await claudeRolePins($);
  const reason = table.denials.get(e.subagentType) ?? prefixReason(table, e.subagentType);
  if (reason !== undefined) return { deny: unpinnedDenial(e.subagentType, reason) };
  const pinned = table.pins.get(e.subagentType);
  if (pinned === undefined) return next(e);
  const policy = e.subagentType === WORKER_AGENT ? await workerPolicy($, options) : undefined;
  const declared = policy === undefined ? pinned : { ...pinned, primary: policy.pin };
  const registry = await modelRegistry($);
  const kept = await resumedPin($, e);
  const request = kept === undefined ? await sessionRequest($) : NO_REQUEST;
  const requested = kept === undefined ? requestedPin(registry, e.model, request, declared.primary) : undefined;
  const called = requested === undefined && policy !== undefined ? await workerCallPin($, registry, policy, e) : {};
  const gate = kept !== undefined || called.deny !== undefined
    ? { pin: kept ?? declared.primary, requested: false }
    : judgeCall(registry, {
      root: $.plugin.root, agent: e.subagentType, declared, called, requested, request,
      model: e.model, effort: callEfforts.get(e.tool_use_id), routedByPolicy: policy !== undefined,
    });
  if (gate.deny !== undefined) return { deny: gate.deny };
  const explicitOverride = requested !== undefined && request.models.includes(requested.model);
  if (!explicitOverride && (policy?.setting === "codex" || policy?.setting === "sol")) {
    return { deny: `implementation_worker=${policy.setting} selects GPT. Use the implementation role runner with --worker-cell.` };
  }
  if (!explicitOverride && policy !== undefined && !["auto", "claude", "codex", "sol", "haiku", "sonnet", "opus", "fable"].includes(policy.setting)
      && !policy.setting.startsWith("claude-")) {
    return { deny: `Cannot use implementation_worker ${policy.setting}; stop and correct the fixed model option.` };
  }
  if ((policy === undefined || !explicitOverride) && await consumeRetryNotice($, e.subagentType)) {
    if (policy !== undefined && policy.setting !== "auto") {
      return { deny: `${e.subagentType} failed model verification on fixed route ${policy.setting}. Stop and report the cause; retry only the same model or change the option explicitly.` };
    }
    if (policy !== undefined) {
      return { deny: `${e.subagentType} failed model verification. Inspect partial work and take the same worker cell's fallback.` };
    }
    return { deny: fallbackDenial($.plugin.root, e.subagentType, declared.access) };
  }
  if (called.deny !== undefined) return { deny: called.deny };
  const pin = kept ?? gate.pin;
  const result = await next({ ...e, model: pin.model });
  if (policy !== undefined && policy.setting !== "auto" && modelUnavailable(result.deny, pin.model)) {
    return { deny: `${result.deny}. Stop and report the fixed model ${pin.model}; retry only that model or change the option explicitly.` };
  }
  if (result.deny !== undefined || result.agentId === undefined) return result;
  const callEffort = callEffortFor(registry, callEfforts.get(e.tool_use_id), pin);
  const carried = callEffort ?? (await carriedCallEffort($, registry, result.agentId, pin));
  try {
    await recordRole($, {
      agentId: result.agentId,
      agent: e.subagentType,
      role: declared.role,
      model: pin.model,
      effort: carried ?? pin.effort,
      ...(carried === undefined ? {} : { call_effort: carried }),
      ...(gate.requested ? { requested: true } : {}),
      toolUseId: e.tool_use_id,
    });
  } catch {
    unrecorded.add(result.agentId);
  }
  return result;
}

export function registerRolePinning(on, options) {
  const unrecorded = new Set();

  on("agent.spawn", async ($, e, next) => {
    if (typeof e.subagentType !== "string") return next(e);
    try {
      return await pinSpawn($, e, next, unrecorded, options);
    } catch (error) {
      if (pinnedOrCovered(await claudeRolePins($), e.subagentType)) {
        return { deny: unpinnedDenial(e.subagentType, "the role pin check failed") };
      }
      throw error;
    }
  }).catch(($, e, next) => next(e));

  on("turn.step", async function* ($, e, next) {
    if (e.agentId === undefined) return yield* next(e);
    const entry = unrecorded.has(e.agentId) ? { mismatch: true } : await findByAgent($, e.agentId);
    if (entry === undefined) return yield* next(e);
    if (entry.mismatch === true) {
      yield { kind: "text", index: 0, text: REFUSAL_TEXT };
      yield { kind: "stop", stopReason: "refusal", usage: null };
      return { turnId: e.turnId, index: e.index, answer: REFUSAL_TEXT, toolUses: [], stopReason: "refusal", usage: null };
    }
    const response = yield* next({ ...e, model: entry.model, effort: entry.effort });
    if (response.usage?.model !== entry.model) {
      try {
        await markMismatch($, e.agentId);
      } catch {
        unrecorded.add(e.agentId);
      }
    }
    return response;
  }).catch(async function* ($, e, next) {
    return yield* next(e);
  });

  on("tool.call", async ($, e, next) => {
    if (e.agentId !== undefined) {
      const entry = await findByAgent($, e.agentId);
      return entry?.mismatch === true ? { deny: TOOL_DENIAL } : next(e);
    }
    if (e.tool !== "Agent") return next(e);
    if (typeof e.effort === "string") callEfforts.set(e.tool_use_id, e.effort);
    let result;
    try {
      result = await next(e);
    } finally {
      callEfforts.delete(e.tool_use_id);
    }
    if (result.deny !== undefined) return result;
    const entry = await findByToolUse($, e.tool_use_id);
    if (entry?.retryNotice !== undefined) {
      result = { ...result, context: [...(Array.isArray(result.context) ? result.context : []), entry.retryNotice] };
    }
    if (result.isError === true) {
      if (entry !== undefined) await markMismatch($, entry.agentId);
      return result;
    }
    if (entry?.mismatch !== true) return result;
    return replacedAgentResult(result);
  }).catch(($, e, next) => next(e));

  on("tool.call", { tool: "AskUserQuestion" }, recordAnswer).catch(($, e, next) => next(e));

  on("turn.complete", async ($, e, next) => {
    if (e.agentId !== undefined && e.reason === "error" && (await findByAgent($, e.agentId)) !== undefined) {
      await markMismatch($, e.agentId);
    }
    return next(e);
  }).catch(($, e, next) => next(e));

  on("session.end", { reason: ["clear", "resume"] }, async ($, e, next) => {
    await update($, markerSession, () => null);
    return next(e);
  }).catch(($, e, next) => next(e));
}

export async function rolePrompt($, e, next) {
  if (isUserPrompt(e)) await recordRequest($, e);
  else if (isUnstampedPrompt(e)) await saveRequest($, NO_REQUEST);
  if (e.agentId !== undefined) return next(e);
  const sessionId = await $.session.id();
  if ((await read($, markerSession)) === sessionId) return next(e);
  const result = await next({ ...e, context: [...(e.context ?? []), MARKER] });
  if (result?.drop === undefined) await update($, markerSession, () => sessionId);
  return result;
}
