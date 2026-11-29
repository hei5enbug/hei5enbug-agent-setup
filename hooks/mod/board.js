import { atom, read, update } from "claude-code";
import { rolePins } from "./agents.js";
import {
  agentJob, cleanText, countParts, dismissKey, displayWidth, fileJob, isActiveAgent, isShown, jobRow, ordered, readStatusFiles, SHELL_SHOW_MS,
  shellJob, STATE_COLORS,
} from "./band.js";

const MAIN = "main";
const EDIT_TOOLS = ["Edit", "Write", "NotebookEdit"];
const SECOND = 1000;
const MINUTE = 60 * SECOND;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
const TICK_MS = 2 * SECOND;
const CODEX_TTL_MS = 5 * MINUTE;
const WINDOWS = {
  five_hour: { short: "5h", ms: 5 * HOUR },
  seven_day: { short: "wk", ms: 7 * DAY },
};
const SEPARATOR = " · ";
const COUNT_GAP = "  ";
const KEEP_ORDER = ["failed", "conflict", "running", "started", "done", "Codex", "ctx", "5h", "wk", "cache"];
const MODES = ["collapsed", "expanded", "hidden"];
const DISMISSED_KEY = "boardDismissed";
const DISMISSED_LIMIT = 500;
const RETENTION_MS = 7 * DAY;

const edits = atom({ plugin: "hei5enbug-agent-setup", key: "boardEdits" }, {});
const agentTimes = atom({ plugin: "hei5enbug-agent-setup", key: "boardAgents" }, {});
const announced = atom({ plugin: "hei5enbug-agent-setup", key: "boardAnnounced" }, []);
const cacheTotals = atom({ plugin: "hei5enbug-agent-setup", key: "boardCache" }, { read: 0, creation: 0, input: 0 });
const usageFigures = atom({ plugin: "hei5enbug-agent-setup", key: "boardUsage" }, null);
const codexUsage = atom({ plugin: "hei5enbug-agent-setup", key: "boardCodex" }, { at: null, percent: null });
const ticks = atom({ plugin: "hei5enbug-agent-setup", key: "boardTick" }, 0);
const mainActive = atom({ plugin: "hei5enbug-agent-setup", key: "boardMainActive" }, false);
const usageStale = atom({ plugin: "hei5enbug-agent-setup", key: "boardUsageStale" }, true);
const bandMode = atom({ plugin: "hei5enbug-agent-setup", key: "boardMode" }, "collapsed");
const fileJobs = atom({ plugin: "hei5enbug-agent-setup", key: "boardFiles" }, []);
const shellJobs = atom({ plugin: "hei5enbug-agent-setup", key: "boardShell" }, {});
const dismissed = atom({ plugin: "hei5enbug-agent-setup", key: "boardDismissed" }, { session: null, ids: [] });

const pendingShell = new Map();
let ticker;
let codexPending = false;
let lastSignature = "";
let ticking = false;
let storeQueue = Promise.resolve();

function isRecord(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export function forecast(limit, now) {
  const window = WINDOWS[limit?.kind]?.ms;
  const resetsAt = Date.parse(limit?.resetsAt ?? "");
  const used = limit?.percentUsed;
  if (window === undefined || typeof used !== "number" || !Number.isFinite(resetsAt) || resetsAt <= now) return undefined;
  const elapsed = window - (resetsAt - now);
  if (elapsed <= 0) return undefined;
  if (used >= 100) return { isOnTrack: false, runsOutInMs: 0 };
  const runsOutInMs = used > 0 ? ((100 - used) * elapsed) / used : Infinity;
  return now + runsOutInMs < resetsAt ? { isOnTrack: false, runsOutInMs } : { isOnTrack: true };
}

export function hitRate(totals) {
  const total = totals.read + totals.creation + totals.input;
  return total > 0 ? Math.round((100 * totals.read) / total) : undefined;
}

function tokens(value) {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function shortPath(path, cwd) {
  return cwd && path.startsWith(`${cwd}/`) ? path.slice(cwd.length + 1) : path;
}

function figures(usage) {
  return {
    contextPercent: typeof usage.context?.percent === "number" ? usage.context.percent : null,
    rateLimits: (usage.rateLimits ?? []).map((limit) => ({ kind: limit.kind, percentUsed: limit.percentUsed, resetsAt: limit.resetsAt ?? null })),
  };
}

export function normalizedPath(path, cwd) {
  const parts = [];
  for (const part of (path.startsWith("/") ? path : `${cwd}/${path}`).split("/")) {
    if (part === "..") parts.pop();
    else if (part !== "" && part !== ".") parts.push(part);
  }
  return `/${parts.join("/")}`;
}

async function fileIdentity($, path, cwd) {
  const plain = normalizedPath(path, cwd);
  try {
    return (await $.fs.stat(plain, { resolve: true })).realPath ?? plain;
  } catch {
    return plain;
  }
}

async function ownership($) {
  const [agents, files, times, isMainActive] = await Promise.all([$.agent.list(), read($, edits), read($, agentTimes), read($, mainActive)]);
  return { agents, files, times, isMainActive };
}

function owners(path, view) {
  const active = new Set(view.agents.filter((agent) => isActiveAgent(agent, view.times)).map((agent) => agent.id));
  return Object.entries(view.files)
    .filter(([owner, paths]) => paths.includes(path) && (owner === MAIN ? view.isMainActive : active.has(owner)))
    .map(([owner]) => owner);
}

function conflicts(view) {
  const paths = new Set(Object.values(view.files).flat());
  return new Set([...paths].filter((path) => owners(path, view).length > 1));
}

async function recordEdit($, owner, rawPath) {
  const cwd = await $.session.cwd();
  const path = await fileIdentity($, rawPath, cwd);
  if ((await read($, edits))[owner]?.includes(path)) return;
  const files = await update($, edits, (value) => ({ ...value, [owner]: [...(value[owner] ?? []).filter((item) => item !== path), path] }));
  const view = { ...(await ownership($)), files };
  const shared = owners(path, view);
  if (shared.length < 2 || (await read($, announced)).includes(path)) return;
  await update($, announced, (list) => (list.includes(path) ? list : [...list, path]));
  const names = shared.map((id) => (id === MAIN ? MAIN : view.agents.find((agent) => agent.id === id)?.type ?? id));
  $.ui.toast(`Edit conflict: ${shortPath(path, cwd)} (${names.join(", ")})`);
}

async function seedUsage($) {
  const usage = await $.session.usage().catch(() => undefined);
  if (usage === undefined) return false;
  await update($, usageFigures, () => figures(usage));
  await update($, usageStale, () => false);
  return true;
}

async function markTurn($, agentId, ended, model) {
  const now = await $.clock.now();
  await update($, agentTimes, (times) => ({
    ...times,
    [agentId]: {
      startedAt: times[agentId]?.startedAt ?? (ended ? null : now),
      endedAt: ended ? now : null,
      model: (typeof model === "string" && model) || times[agentId]?.model || null,
    },
  }));
}

async function refreshCodex($) {
  const now = await $.clock.now();
  const current = await read($, codexUsage);
  if (codexPending || (current.at !== null && now - current.at < CODEX_TTL_MS)) return;
  codexPending = true;
  let percent = null;
  try {
    const result = await $.process.run(["sh", `${$.plugin.root}/scripts/hook_python.sh`, "codex_usage.py"], { timeoutMs: 10 * SECOND });
    const value = JSON.parse(result.stdout).weekly_used_percent;
    percent = typeof value === "number" && Number.isFinite(value) ? value : null;
  } catch {
    percent = null;
  } finally {
    codexPending = false;
  }
  await update($, codexUsage, () => ({ at: now, percent }));
}

async function collectJobs($, now, agents) {
  const [times, files, shell, held] = await Promise.all([read($, agentTimes), read($, fileJobs), read($, shellJobs), read($, dismissed)]);
  const pins = agents.length > 0 ? await rolePins($).catch(() => new Map()) : new Map();
  const hidden = new Set(held.ids);
  const jobs = [
    ...agents.map((agent) => agentJob(agent, times, pins)),
    ...files.map(fileJob),
    ...Object.entries(shell).map(([id, record]) => shellJob(id, record)),
  ];
  return ordered(jobs.filter((job) => isShown(job, now, hidden)));
}

async function syncDismissed($) {
  const session = await $.session.id();
  const held = await read($, dismissed);
  if (held.session === session) return held;
  const stored = await $.store.get(DISMISSED_KEY);
  const item = isRecord(stored) ? stored[session] : undefined;
  const ids = isRecord(item) && Array.isArray(item.ids) ? item.ids.filter((id) => typeof id === "string") : [];
  return update($, dismissed, () => ({ session, ids }));
}

function saveDismissed($, session, ids) {
  const run = storeQueue.then(async () => {
    const now = await $.clock.now();
    const stored = await $.store.get(DISMISSED_KEY);
    const kept = Object.entries(isRecord(stored) ? stored : {}).filter(([, item]) => isRecord(item) && typeof item.time === "number" && item.time >= now - RETENTION_MS);
    await $.store.set(DISMISSED_KEY, { ...Object.fromEntries(kept), [session]: { ids, time: now } });
  });
  storeQueue = run.catch(() => undefined);
  return run;
}

async function clearEnded($) {
  const [now, agents] = await Promise.all([$.clock.now(), $.agent.list()]);
  await syncDismissed($);
  const ended = (await collectJobs($, now, agents)).filter((job) => job.state !== "running").map(dismissKey);
  if (ended.length === 0) return 0;
  const session = await $.session.id();
  const held = await update($, dismissed, (value) => ({ session, ids: [...new Set([...value.ids, ...ended])].slice(-DISMISSED_LIMIT) }));
  await saveDismissed($, session, held.ids);
  return ended.length;
}

function sameJson(a, b) {
  return JSON.stringify(a) === JSON.stringify(b);
}

async function settleShell($, now, hidden) {
  const current = await read($, shellJobs);
  const due = [...pendingShell].some(([id, call]) => now - call.startedAt >= SHELL_SHOW_MS && current[id] === undefined);
  const stale = Object.entries(current).some(([id, record]) => !isShown(shellJob(id, record), now, hidden));
  if (!due && !stale) return;
  await update($, shellJobs, (jobs) => {
    const kept = Object.fromEntries(Object.entries(jobs).filter(([id, record]) => isShown(shellJob(id, record), now, hidden)));
    for (const [id, call] of pendingShell) {
      if (now - call.startedAt >= SHELL_SHOW_MS && kept[id] === undefined) kept[id] = { ...call, endedAt: null, isError: false, isBackground: false };
    }
    return kept;
  });
}

async function tick($) {
  if (ticking) return;
  ticking = true;
  try {
    const now = await $.clock.now();
    const held = await syncDismissed($);
    const files = await readStatusFiles($, now);
    if (!sameJson(files, await read($, fileJobs))) await update($, fileJobs, () => files);
    await settleShell($, now, new Set(held.ids));
    const [mode, agents] = await Promise.all([read($, bandMode), $.agent.list()]);
    const jobs = await collectJobs($, now, agents);
    const signature = `${mode}|${countParts(jobs).map((part) => part.text).join(",")}`;
    const moving = mode === "expanded" && jobs.some((job) => job.state === "running");
    if (moving || signature !== lastSignature) await update($, ticks, (count) => count + 1);
    lastSignature = signature;
  } catch {
    return;
  } finally {
    ticking = false;
  }
}

function shellPurpose(e) {
  const described = cleanText(e.description, 120);
  return described || cleanText(String(e.command ?? "").split("\n")[0], 120);
}

async function trackShell($, e, next) {
  const startedAt = await $.clock.now().catch(() => undefined);
  if (startedAt === undefined) return next(e);
  const id = typeof e.tool_use_id === "string" && e.tool_use_id ? e.tool_use_id : `call-${startedAt}`;
  const purpose = shellPurpose(e);
  if (e.run_in_background === true) {
    const result = await next(e);
    if (result.deny === undefined && result.isError !== true) {
      await update($, shellJobs, (jobs) => ({ ...jobs, [id]: { purpose, startedAt, endedAt: null, isError: false, isBackground: true } }));
    }
    return result;
  }
  pendingShell.set(id, { purpose, startedAt });
  let result;
  try {
    result = await next(e);
  } finally {
    pendingShell.delete(id);
  }
  const endedAt = await $.clock.now();
  const ran = result.deny === undefined;
  await update($, shellJobs, (jobs) => {
    if (!ran) {
      const { [id]: _dropped, ...rest } = jobs;
      return rest;
    }
    if (jobs[id] === undefined && endedAt - startedAt < SHELL_SHOW_MS) return jobs;
    return { ...jobs, [id]: { purpose, startedAt, endedAt, isError: result.isError === true, isBackground: false } };
  });
  return result;
}

function usageParts(usage, cache, codex, now) {
  const parts = [];
  if (typeof usage?.contextPercent === "number") parts.push({ id: "ctx", text: `ctx ${usage.contextPercent}%` });
  const rate = hitRate(cache);
  if (rate !== undefined) parts.push({ id: "cache", text: `cache ${rate}%` });
  for (const limit of usage?.rateLimits ?? []) {
    const window = WINDOWS[limit.kind];
    if (window === undefined || typeof limit.percentUsed !== "number") continue;
    const text = `${window.short} ${limit.percentUsed}%`;
    parts.push(forecast(limit, now)?.isOnTrack === false ? { id: window.short, text, color: "warning" } : { id: window.short, text });
  }
  if (typeof codex.percent === "number") parts.push({ id: "Codex", text: `Codex ${Math.round(codex.percent)}%` });
  return parts;
}

function separatorBefore(previous, part) {
  return previous.group === "jobs" && part.group === "jobs" ? COUNT_GAP : SEPARATOR;
}

function lineWidth(parts) {
  return parts.reduce((total, part, index) => total + displayWidth(part.text) + (index === 0 ? 0 : separatorBefore(parts[index - 1], part).length), 0);
}

export function fitParts(parts, columns) {
  if (typeof columns !== "number" || !Number.isFinite(columns)) return parts;
  const kept = [...parts];
  const rank = (part) => KEEP_ORDER.indexOf(part.id);
  while (kept.length > 1 && lineWidth(kept) > columns) {
    const lowest = kept.reduce((worst, part) => (rank(part) > rank(worst) ? part : worst));
    kept.splice(kept.indexOf(lowest), 1);
  }
  return kept;
}

function partsLine(Box, Text, parts) {
  return Box({
    flexDirection: "row",
    children: parts.map((part, index) => Text({
      wrap: "truncate-end",
      ...(part.color === undefined ? {} : { color: part.color }),
      children: [index === 0 ? part.text : `${separatorBefore(parts[index - 1], part)}${part.text}`],
    })),
  });
}

function rowStyle(job) {
  if (job.state === "failed") return { color: STATE_COLORS.failed };
  return job.state === "running" ? {} : { dimColor: true };
}

export function registerWorkBoard(on) {
  on("session.start", async ($, e, next) => {
    if (e.isInteractive !== false) {
      ticker?.cancel();
      ticker = $.clock.every(TICK_MS, () => void tick($));
    }
    await seedUsage($).catch(() => undefined);
    await $.command.register({
      name: "work-board",
      description: "Cycle the work band above the prompt: collapsed, expanded, hidden; clear drops ended jobs",
      argumentHint: "[clear]",
      immediate: true,
    });
    return next(e);
  }).catch(($, e, next) => next(e));

  on("command.run", { command: "work-board" }, async ($, e) => {
    const asked = String(e.args ?? "").trim().toLowerCase();
    if (asked === "clear") {
      const count = await clearEnded($);
      $.ui.toast(count === 0 ? "Work board: no ended jobs to clear" : `Work board: cleared ${count}`);
      return {};
    }
    if (asked !== "") {
      $.ui.toast("Work board: use /work-board or /work-board clear");
      return {};
    }
    const mode = await update($, bandMode, (current) => MODES[(MODES.indexOf(current) + 1) % MODES.length]);
    $.ui.toast(`Work board: ${mode}`);
    void refreshCodex($).catch(() => undefined);
    return {};
  });

  on("session.end", { reason: ["clear", "resume"] }, async ($, e, next) => {
    await update($, cacheTotals, () => ({ read: 0, creation: 0, input: 0 }));
    await update($, usageFigures, () => null);
    await update($, usageStale, () => true);
    return next(e);
  }).catch(($, e, next) => next(e));

  on("tool.call", { tool: EDIT_TOOLS }, async ($, e, next) => {
    const result = await next(e);
    const path = e.file_path ?? e.notebook_path;
    if (result.deny === undefined && result.isError !== true && typeof path === "string") await recordEdit($, e.agentId ?? MAIN, path);
    return result;
  }).catch(($, e, next) => next(e));

  on("tool.call", { tool: "Bash" }, trackShell).catch(($, e, next) => next(e));

  on("turn.start", async ($, e, next) => {
    if (e.agentId !== undefined) await markTurn($, e.agentId, false);
    else {
      if (await read($, usageStale)) await seedUsage($).catch(() => undefined);
      if (Object.hasOwn(await read($, edits), MAIN)) await update($, edits, ({ [MAIN]: _, ...rest }) => rest);
      await update($, mainActive, () => true);
    }
    return next(e);
  });

  on("turn.complete", { turnId: /./ }, async ($, e, next) => {
    if (e.agentId !== undefined) await markTurn($, e.agentId, true, e.usage?.model);
    else {
      await update($, mainActive, () => false);
      void refreshCodex($).catch(() => undefined);
    }
    if (e.agentId === undefined && e.usage) {
      await update($, cacheTotals, (totals) => ({
        read: totals.read + tokens(e.usage.cache_read_input_tokens),
        creation: totals.creation + tokens(e.usage.cache_creation_input_tokens),
        input: totals.input + tokens(e.usage.input_tokens),
      }));
    }
    return next(e);
  });

  on("session.measure", async ($, e, next) => {
    await update($, usageFigures, () => figures(e));
    return next(e);
  });

  on("ui.render", { component: "AbovePrompt" }, async ($, e, next) => {
    if (e.props.hasSurvey) return next(e);
    const [view, cache, usage, codex, now, mode] = await Promise.all([
      ownership($), read($, cacheTotals), read($, usageFigures), read($, codexUsage), $.clock.now(), read($, bandMode), read($, ticks),
    ]);
    const jobs = await collectJobs($, now, view.agents);
    const counts = countParts(jobs);
    const columns = e.props.bodyColumns;
    const conflicted = conflicts(view).size;
    const summary = mode === "hidden"
      ? counts.filter((part) => part.id === "failed")
      : fitParts([...counts, ...usageParts(usage, cache, codex, now), ...(conflicted > 0 ? [{ id: "conflict", text: `conflict ${conflicted}`, color: "error" }] : [])], columns);
    if (summary.length === 0) return next(e);
    const { Box, Text } = $.ui.resolve(e);
    const width = typeof columns === "number" && Number.isFinite(columns) ? columns : Infinity;
    const rows = mode === "expanded" ? jobs.map((job) => Text({ wrap: "truncate-end", ...rowStyle(job), children: [jobRow(job, now, width)] })) : [];
    const theirs = await next(e);
    return Box({ flexDirection: "column", children: [partsLine(Box, Text, summary), ...rows, ...(theirs ? [theirs] : [])] });
  });
}
