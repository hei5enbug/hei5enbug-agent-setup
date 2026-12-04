import { atom, read, update } from "claude-code";
import { rolePins } from "./agents.js";
import { responseLanguage } from "./language.js";
import {
  agentJob, cleanText, countParts, dismissKey, displayWidth, fileJob, isActiveAgent, isShown, JOB_GAP, jobRow, ordered,
  readStatusFiles, removeSuperseded, SHELL_SHOW_MS, shellJob, STATE_COLORS,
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
const KEEP_ORDER = ["failed", "conflict", "running", "queued", "started", "done", "ended", "Codex", "ctx", "5h", "wk", "cache"];
const DEFAULT_MODE = "collapsed";
const MODES = [DEFAULT_MODE, "expanded", "hidden"];
const WORK_BOARD_CALL = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
const JOB_COMMAND = /\b(?:role_runner\.py|scripts\.role_runner)\b|\b(?:cli\.py|evals\.e2e\.harness\.cli)["']?\s+["']?run\b/;
const LABELS = {
  English: {
    open: "▾ Expanded", closed: "▸ Collapsed", dismiss: "[Dismiss]", more: (count) => `${count} more`,
    ended: "ended without a record", started: "started", retry: (count) => `retry ${count}`,
  },
  Korean: {
    open: "▾ 펼침", closed: "▸ 접힘", dismiss: "[지우기]", more: (count) => `외 ${count}개`,
    counts: { failed: "실패", running: "실행", queued: "대기", done: "완료", ended: "끝남", started: "시작됨" },
    ended: "끝남(기록 없음)", started: "시작됨", retry: (count) => `재시도 ${count}`,
  },
};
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
const bandMode = atom({ plugin: "hei5enbug-agent-setup", key: "boardMode" }, DEFAULT_MODE);
const fileJobs = atom({ plugin: "hei5enbug-agent-setup", key: "boardFiles" }, []);
const shellJobs = atom({ plugin: "hei5enbug-agent-setup", key: "boardShell" }, {});
const dismissed = atom({ plugin: "hei5enbug-agent-setup", key: "boardDismissed" }, { session: null, ids: [] });

const pendingShell = new Map();
const foregroundCalls = new Map();
const agentCalls = new Map();
const firstSeenFailures = new Map();
const mainTurnStarts = [];
let boardSession;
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

function recordFailureReceipts(jobs, now) {
  const unrecorded = new Set();
  for (const job of jobs) {
    if (job.state !== "failed" || job.kind === "bash") continue;
    let endedAt = job.endedAt;
    if (endedAt === null) {
      unrecorded.add(job.id);
      endedAt = firstSeenFailures.get(job.id) ?? now;
      firstSeenFailures.set(job.id, endedAt);
    }
    const call = foregroundCalls.get(job.callerToolUseId ?? agentCalls.get(job.id));
    if (call !== undefined && call.startedAt <= endedAt &&
        (job.callerToolUseId == null || (job.startedAt !== null && call.startedAt <= job.startedAt))) {
      if (call.returnedAt === null || call.returnedAt > endedAt) {
        job.receivedAt = call.returnedAt;
        continue;
      }
    }
    job.receivedAt = mainTurnStarts.find((startedAt) => startedAt > endedAt);
  }
  for (const id of firstSeenFailures.keys()) if (!unrecorded.has(id)) firstSeenFailures.delete(id);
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
  recordFailureReceipts(jobs, now);
  return ordered(removeSuperseded(jobs).filter((job) => isShown(job, now, hidden)));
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

async function clearEnded($) {
  const [now, agents] = await Promise.all([$.clock.now(), $.agent.list()]);
  await syncDismissed($);
  const ended = (await collectJobs($, now, agents)).filter((job) => !["running", "queued"].includes(job.state)).map(dismissKey);
  await dismissJobs($, ended);
  return ended.length;
}

function dismissJobs($, ids) {
  if (ids.length === 0) return Promise.resolve();
  const run = storeQueue.then(async () => {
    const [session, now, stored] = await Promise.all([$.session.id(), $.clock.now(), $.store.get(DISMISSED_KEY)]);
    const kept = Object.fromEntries(Object.entries(isRecord(stored) ? stored : {})
      .filter(([, item]) => isRecord(item) && typeof item.time === "number" && item.time >= now - RETENTION_MS));
    const existing = Array.isArray(kept[session]?.ids) ? kept[session].ids : [];
    const merged = [...new Set([...existing, ...ids])].slice(-DISMISSED_LIMIT);
    await $.store.set(DISMISSED_KEY, { ...kept, [session]: { ids: merged, time: now } });
    await update($, dismissed, () => ({ session, ids: merged }));
  });
  storeQueue = run.catch(() => undefined);
  return run;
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

async function trackForeground($, id, startedAt, run) {
  const call = { startedAt, returnedAt: null };
  foregroundCalls.set(id, call);
  let result;
  try {
    result = await run();
    return result;
  } finally {
    call.returnedAt = await $.clock.now().catch(() => startedAt);
    if (result === undefined || result.deny !== undefined) foregroundCalls.delete(id);
  }
}

async function trackAgent($, e, next) {
  if (e.agentId !== undefined || e.run_in_background === true || typeof e.tool_use_id !== "string") return next(e);
  const startedAt = await $.clock.now().catch(() => undefined);
  return startedAt === undefined ? next(e) : trackForeground($, e.tool_use_id, startedAt, () => next(e));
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
  const ownsJob = e.agentId === undefined && typeof e.tool_use_id === "string" && WORK_BOARD_CALL.test(id) && JOB_COMMAND.test(e.command);
  pendingShell.set(id, { purpose, startedAt });
  let result;
  try {
    result = ownsJob ? await trackForeground($, id, startedAt,
      () => next({ ...e, command: `export HEI5ENBUG_WORK_BOARD_CALL=${id}\n${e.command}` })) : await next(e);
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
  const usageColor = (percent, goingToRunOut = false) => percent >= 90 ? "error" : goingToRunOut ? "warning" : "success";
  const parts = [];
  if (typeof usage?.contextPercent === "number") parts.push({ id: "ctx", text: `ctx ${usage.contextPercent}%`, color: usageColor(usage.contextPercent) });
  const rate = hitRate(cache);
  if (rate !== undefined) parts.push({ id: "cache", text: `cache ${rate}%`, color: "success" });
  for (const limit of usage?.rateLimits ?? []) {
    const window = WINDOWS[limit.kind];
    if (window === undefined || typeof limit.percentUsed !== "number") continue;
    const text = `${window.short} ${limit.percentUsed}%`;
    parts.push({ id: window.short, text, color: usageColor(limit.percentUsed, forecast(limit, now)?.isOnTrack === false) });
  }
  if (typeof codex.percent === "number") parts.push({ id: "Codex", text: `Codex ${Math.round(codex.percent)}%`, color: usageColor(codex.percent) });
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

function partElements(Text, parts) {
  return parts.map((part, index) => Text({
    wrap: "truncate-end",
    ...(part.color === undefined ? {} : { color: part.color }),
    children: [index === 0 ? part.text : `${separatorBefore(parts[index - 1], part)}${part.text}`],
  }));
}

function renderJob($, { Box, Text, Button }, job, parts, dismissLabel) {
  const failed = job.state === "failed";
  const dimmed = ["done", "ended", "started"].includes(job.state);
  const children = parts.map((part, index) => {
    const color = failed ? STATE_COLORS.failed : part.color;
    return Text({
      wrap: "truncate-end",
      ...(color === undefined ? {} : { color }),
      ...(dimmed || part.dim ? { dimColor: true } : {}),
      children: [`${index === 0 ? "" : part.gap ?? JOB_GAP}${part.text}`],
    });
  });
  if (failed) {
    children.push(Text({ children: [JOB_GAP] }), Button({
      key: `dismiss:${job.id}`, plain: true, label: dismissLabel,
      onPress: () => dismissJobs($, [dismissKey(job)]),
    }));
  }
  return Box({ key: job.id, flexDirection: "row", children });
}

function renderBand($, elements, jobs, summary, mode, labels, now, { bodyColumns, maxRows }, theirs) {
  const { Box, Text, Button } = elements;
  const columns = Number.isFinite(bodyColumns) ? bodyColumns : Infinity;
  const append = (content) => Box({ flexDirection: "column", children: [content, ...(theirs ? [theirs] : [])] });
  const plain = () => append(Box({ key: "board-header", flexDirection: "row", children: partElements(Text, fitParts(summary, columns)) }));
  if (jobs.length === 0 || mode === "hidden") return plain();

  const expanded = mode === "expanded";
  const label = expanded ? labels.open : labels.closed;
  const headerRoom = columns - displayWidth(label) - "[  ]".length - (expanded ? 5 : 1);
  const header = [...summary];
  while (header.length && lineWidth(header) > headerRoom) header.pop();
  if (header.length === 0) return plain();
  const toggle = Button({
    key: "board-toggle", label, hotkey: "w", autoFocus: true,
    onPress: () => update($, bandMode, () => (expanded ? "collapsed" : "expanded")),
  });
  const headerContent = [toggle, Text({ children: [" "] }), ...partElements(Text, header)];
  if (!expanded) return append(Box({ key: "board-header", flexDirection: "row", children: headerContent }));

  const limit = (maxRows ?? Infinity) - 2;
  if (limit < 1) return plain();
  const dismissWidth = displayWidth(labels.dismiss) + JOB_GAP.length;
  const shown = jobs.slice(0, limit);
  const rows = shown.map((job) => jobRow(job, now, columns - 4 - (job.state === "failed" ? dismissWidth : 0), labels));
  if (rows.some((row) => row === undefined)) return plain();
  const color = jobs.some((job) => job.state === "failed") ? STATE_COLORS.failed
    : jobs.some((job) => job.state === "running") ? STATE_COLORS.running : "subtle";
  const frame = Box({
    key: "board-frame", flexDirection: "column", borderStyle: "round", borderColor: color, borderDimColor: color === "subtle",
    paddingX: 1, width: Number.isFinite(columns) ? columns : "100%",
    children: shown.map((job, index) => renderJob($, elements, job, rows[index], labels.dismiss)),
  });
  const top = Box({
    key: "board-header", position: "absolute", top: 0, left: 2, flexDirection: "row",
    children: [...headerContent, Text({ children: [" "] })],
  });
  const children = [frame, top];
  if (shown.length < jobs.length) {
    const more = ` ${labels.more(jobs.length - shown.length)} `;
    children.push(Box({
      key: "board-footer", position: "absolute", bottom: 0, right: 2,
      children: [Text({ dimColor: true, children: [more] })],
    }));
  }
  return append(Box({ position: "relative", flexDirection: "column", children }));
}

export function registerWorkBoard(on) {
  on("session.start", async ($, e, next) => {
    if (e.isInteractive !== false) {
      const session = await $.session.id();
      if (boardSession !== session) {
        boardSession = session;
        for (const held of [foregroundCalls, agentCalls, firstSeenFailures, pendingShell]) held.clear();
        mainTurnStarts.length = 0;
        lastSignature = "";
        await update($, bandMode, () => DEFAULT_MODE);
      }
      ticker?.cancel();
      ticker = $.clock.every(TICK_MS, () => void tick($));
    }
    await seedUsage($).catch(() => undefined);
    await $.command.register({
      name: "work-board",
      description: "Cycle the work board display or clear ended jobs",
      argumentHint: "[clear]",
      immediate: true,
    });
    return next(e);
  }).catch(($, e, next) => next(e));

  on("command.run", { command: "work-board" }, async ($, e) => {
    const asked = String(e.args ?? "").trim().toLowerCase();
    if (asked !== "" && asked !== "clear") {
      $.ui.toast("Work board: use /work-board or /work-board clear");
      return {};
    }
    if (asked === "clear") {
      const count = await clearEnded($);
      $.ui.toast(count === 0 ? "Work board: no ended jobs to clear" : `Work board: cleared ${count}`);
      return {};
    }
    await update($, bandMode, (mode) => MODES[(MODES.indexOf(mode) + 1) % MODES.length]);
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
  on("tool.call", { tool: "Agent" }, trackAgent);

  on("agent.spawn", { background: false }, async ($, e, next) => {
    const call = foregroundCalls.get(e.tool_use_id);
    const result = await next(e);
    if (typeof result.agentId === "string") {
      const id = `agent:${result.agentId}`;
      if (call !== undefined) agentCalls.set(id, e.tool_use_id);
      else agentCalls.delete(id);
    }
    return result;
  });

  on("turn.start", async ($, e, next) => {
    if (e.agentId !== undefined) await markTurn($, e.agentId, false);
    else {
      mainTurnStarts.push(await $.clock.now());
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
    const language = jobs.length > 0 ? await responseLanguage($) : "English";
    const counts = countParts(jobs, LABELS[language].counts);
    const conflicted = conflicts(view).size;
    const summary = mode === "hidden"
      ? counts.filter((part) => part.id === "failed")
      : [...counts, ...usageParts(usage, cache, codex, now), ...(conflicted > 0 ? [{ id: "conflict", text: `conflict ${conflicted}`, color: "error" }] : [])];
    if (summary.length === 0) return next(e);
    const theirs = await next(e);
    return renderBand($, $.ui.resolve(e), jobs, summary, mode, LABELS[language], now, e.props, theirs);
  });
}
