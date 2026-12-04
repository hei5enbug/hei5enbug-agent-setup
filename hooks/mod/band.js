const SECOND = 1000;
export const DONE_KEEP_MS = 60 * SECOND;
export const SHELL_SHOW_MS = 5 * SECOND;
const FAILED_KEEP_MS = 10 * SECOND;
const PID_CHECK_MS = 10 * SECOND;
const ACTIVE = new Set(["pending", "running", "waiting"]);
const FAILED_AGENT = new Set(["failed", "killed"]);
const KINDS = new Set(["codex_run", "e2e_campaign"]);
const STATES = new Set(["running", "queued", "done", "failed"]);
const STATE_ORDER = ["failed", "running", "queued", "done", "ended", "started"];
const MARKS = { running: "●", queued: "◌", started: "▸", done: "✓", failed: "✗", ended: "–" };
export const STATE_COLORS = { running: "planMode", queued: "warning", started: "subtle", done: "success", failed: "error", ended: "subtle" };
const KIND_COLORS = { codex: "autoAccept", agent: "claude", e2e: "ide", bash: "subtle" };
const SESSION_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
const PURPOSE_LIMIT = 120;
const TEXT_LIMIT = 200;
const ELLIPSIS = "…";
export const JOB_GAP = "  ";
const WIDE = [
  [0x1100, 0x115f], [0x2e80, 0x303e], [0x3041, 0x33ff], [0x3400, 0x4dbf], [0x4e00, 0x9fff], [0xa000, 0xa4cf],
  [0xac00, 0xd7a3], [0xf900, 0xfaff], [0xfe30, 0xfe4f], [0xff00, 0xff60], [0xffe0, 0xffe6], [0x1f300, 0x1f64f],
  [0x1f900, 0x1f9ff], [0x20000, 0x3fffd],
];

const fileCache = new Map();
const pidChecks = new Map();
const endedPids = new Map();
let folderFor = { session: null, path: null };

function isRecord(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function cellWidth(code) {
  if (code < 0x20 || (code >= 0x7f && code < 0xa0) || (code >= 0x300 && code <= 0x36f)) return 0;
  return WIDE.some(([low, high]) => code >= low && code <= high) ? 2 : 1;
}

export function displayWidth(text) {
  let width = 0;
  for (const char of text) width += cellWidth(char.codePointAt(0));
  return width;
}

export function cleanText(value, limit = TEXT_LIMIT) {
  return typeof value === "string" ? value.replace(/[\u0000-\u001f\u007f\s]+/g, " ").trim().slice(0, limit) : "";
}

export function wordCut(text, columns) {
  if (displayWidth(text) <= columns) return text;
  let kept;
  for (let index = text.indexOf(" "); index > 0; index = text.indexOf(" ", index + 1)) {
    if (text[index - 1] === " ") continue;
    const prefix = text.slice(0, index);
    if (displayWidth(prefix) + displayWidth(ELLIPSIS) > columns) break;
    kept = prefix;
  }
  return kept === undefined ? undefined : `${kept}${ELLIPSIS}`;
}

export function elapsedText(ms) {
  const seconds = Math.max(0, Math.floor(ms / SECOND));
  const pad = (value) => String(value).padStart(2, "0");
  if (seconds < 60) return `${seconds}s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m${pad(seconds % 60)}s`;
  return `${Math.floor(seconds / 3600)}h${pad(Math.floor(seconds / 60) % 60)}m`;
}

function shortName(name) {
  return cleanText(String(name ?? "").split(":").pop(), 40);
}

function timeOf(value) {
  const ms = typeof value === "string" ? Date.parse(value) : NaN;
  return Number.isFinite(ms) ? ms : null;
}

export function parseStatus(text) {
  let data;
  try {
    data = JSON.parse(text);
  } catch {
    return undefined;
  }
  if (!isRecord(data) || data.version !== 1 || typeof data.job_id !== "string" || !KINDS.has(data.kind) || !STATES.has(data.state)) return undefined;
  const { progress } = data;
  const counted = isRecord(progress) && Number.isInteger(progress.done) && Number.isInteger(progress.total) && progress.total > 0;
  return {
    id: data.job_id,
    kind: data.kind,
    role: cleanText(data.role, 64),
    model: cleanText(data.model),
    effort: cleanText(data.effort, 16),
    purpose: cleanText(data.purpose, PURPOSE_LIMIT),
    assignment: typeof data.assignment === "string" ? data.assignment : "",
    callerToolUseId: typeof data.caller_tool_use_id === "string" ? data.caller_tool_use_id : null,
    retryCount: Number.isSafeInteger(data.retry_count) && data.retry_count > 0 ? data.retry_count : 0,
    pid: Number.isInteger(data.pid) && data.pid > 0 ? data.pid : null,
    startedAt: timeOf(data.started_at),
    endedAt: data.state === "running" ? null : timeOf(data.ended_at) ?? (data.state === "done" ? timeOf(data.updated_at) : null),
    state: data.state,
    lastLine: cleanText(data.last_line),
    progress: counted ? { done: progress.done, total: progress.total } : null,
    exit: Number.isInteger(data.exit) ? data.exit : null,
    error: typeof data.error === "string" ? cleanText(data.error) : null,
  };
}

async function statusFolder($) {
  const session = String(await $.session.id()).replace(/^claude:/, "");
  if (!SESSION_ID.test(session)) return undefined;
  if (folderFor.session === session) return folderFor.path;
  const home = await $.env.get("HOME");
  const state = (await $.env.get("XDG_STATE_HOME")) || (home ? `${home}/.local/state` : "");
  folderFor = { session, path: state ? `${state}/hei5enbug-agent-setup/jobs/${session}` : undefined };
  return folderFor.path;
}

async function processGone($, pid) {
  try {
    const result = await $.process.run(["kill", "-0", String(pid)], { timeoutMs: 2 * SECOND });
    return result.exitCode !== 0 && /no such process/i.test(result.stderr ?? "");
  } catch {
    return false;
  }
}

async function liveness($, job, now, mtime) {
  if (!["running", "queued"].includes(job.state) || job.endedAt !== null || job.pid === null) return job;
  const ended = endedPids.get(job.id);
  if (ended !== undefined) return { ...job, state: "ended", endedAt: ended };
  if (now - (pidChecks.get(job.id) ?? 0) < PID_CHECK_MS || now - mtime < PID_CHECK_MS) return job;
  pidChecks.set(job.id, now);
  if (!(await processGone($, job.pid))) return job;
  endedPids.set(job.id, now);
  return { ...job, state: "ended", endedAt: now };
}

export async function readStatusFiles($, now) {
  const folder = await statusFolder($);
  const entries = folder === undefined ? [] : await $.fs.list(folder).catch(() => []);
  const seen = new Set();
  const jobs = [];
  for (const entry of entries) {
    if (entry.kind !== "file" || entry.name.startsWith(".") || !entry.name.endsWith(".json")) continue;
    const path = `${folder}/${entry.name}`;
    seen.add(path);
    const mtime = entry.mtimeMs > 0 ? entry.mtimeMs : (await $.fs.stat(path).catch(() => undefined))?.mtimeMs ?? 0;
    const key = `${mtime}:${entry.size}`;
    let held = fileCache.get(path);
    if (held?.key !== key) {
      const text = await $.fs.read(path).catch(() => undefined);
      if (text === undefined) continue;
      held = { key, job: parseStatus(text) };
      fileCache.set(path, held);
      if (held.job !== undefined) endedPids.delete(held.job.id);
    }
    if (held.job !== undefined) jobs.push({ ...await liveness($, held.job, now, mtime), mtime });
  }
  for (const path of fileCache.keys()) if (!seen.has(path)) fileCache.delete(path);
  const ids = new Set(jobs.map((job) => job.id));
  for (const held of [pidChecks, endedPids]) for (const id of held.keys()) if (!ids.has(id)) held.delete(id);
  return jobs.sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
}

export function isActiveAgent(agent, times) {
  return ACTIVE.has(agent.status) && typeof times[agent.id]?.endedAt !== "number";
}

export function agentJob(agent, times, pins) {
  const time = times[agent.id] ?? {};
  const pin = pins.get(agent.id);
  const state = FAILED_AGENT.has(agent.status) ? "failed" : isActiveAgent(agent, times) ? "running" : "done";
  const startedAt = typeof time.startedAt === "number" ? time.startedAt : typeof agent.startTime === "number" ? agent.startTime : null;
  return {
    id: `agent:${agent.id}`,
    kind: "agent",
    role: shortName(agent.type),
    identity: [`agent:${agent.type}`, cleanText(agent.description, PURPOSE_LIMIT)],
    model: pin?.model || (typeof time.model === "string" ? time.model : ""),
    effort: pin?.effort ?? "",
    state,
    startedAt,
    endedAt: typeof time.endedAt === "number" ? time.endedAt : null,
    purpose: cleanText(agent.description, PURPOSE_LIMIT),
    detail: "",
    failure: agent.status,
  };
}

export function fileJob(job) {
  const kind = job.kind === "e2e_campaign" ? "e2e" : job.model.startsWith("claude") ? "agent" : "codex";
  return {
    id: `file:${job.id}`,
    kind,
    role: shortName(job.role),
    identity: [job.kind, job.role, job.purpose],
    assignment: job.assignment,
    callerToolUseId: job.callerToolUseId,
    mtime: job.mtime,
    model: job.model,
    effort: job.effort,
    state: job.state,
    startedAt: job.startedAt,
    endedAt: job.endedAt,
    purpose: job.purpose,
    detail: job.state === "failed" ? job.error || job.lastLine : job.lastLine,
    failure: job.exit === null ? "failed" : `exit ${job.exit}`,
    progress: job.progress,
    retryCount: job.retryCount,
  };
}

export function shellJob(id, record) {
  const state = record.isBackground ? "started" : record.endedAt === null ? "running" : record.isError ? "failed" : "done";
  return { id: `bash:${id}`, kind: "bash", identity: ["bash", record.purpose], model: "", effort: "", state,
    startedAt: record.startedAt, endedAt: record.endedAt, receivedAt: record.endedAt, purpose: record.purpose, detail: "", failure: "failed" };
}

export function removeSuperseded(jobs) {
  const compareStart = (a, b) => (a.startedAt ?? 0) - (b.startedAt ?? 0) || (a.mtime ?? 0) - (b.mtime ?? 0);
  const latestFirst = [...jobs].sort((a, b) => compareStart(b, a));
  const identities = new Map();
  const assignments = new Map();
  return latestFirst.filter((job) => {
    const identity = JSON.stringify(job.identity);
    const later = (latest) => latest !== undefined && compareStart(latest, job) > 0;
    const replaced = later(identities.get(identity)) || later(assignments.get(job.assignment));
    if (!identities.has(identity)) identities.set(identity, job);
    if (job.assignment && !assignments.has(job.assignment)) assignments.set(job.assignment, job);
    return !replaced || !["failed", "queued"].includes(job.state);
  });
}

export function dismissKey(job) {
  return `${job.id}@${job.endedAt ?? job.state}`;
}

export function isShown(job, now, dismissed) {
  if (dismissed.has(dismissKey(job))) return false;
  if (job.state === "failed") return job.receivedAt == null || now - job.receivedAt < FAILED_KEEP_MS;
  if (["done", "ended"].includes(job.state)) return job.endedAt !== null && now - job.endedAt < DONE_KEEP_MS;
  if (job.state === "started") return job.startedAt !== null && now - job.startedAt < DONE_KEEP_MS;
  return true;
}

export function ordered(jobs) {
  const rank = (job) => STATE_ORDER.indexOf(job.state);
  return [...jobs].sort((a, b) => rank(a) - rank(b) || (a.startedAt ?? 0) - (b.startedAt ?? 0) || (a.id < b.id ? -1 : 1));
}

export function countParts(jobs, labels = {}) {
  const counts = Object.fromEntries(STATE_ORDER.map((state) => [state, 0]));
  for (const job of jobs) counts[job.state] += 1;
  return STATE_ORDER
    .filter((state) => counts[state] > 0)
    .map((state) => ({ id: state, group: "jobs", text: `${MARKS[state]} ${counts[state]} ${labels[state] ?? state}`, color: STATE_COLORS[state] }));
}

function statusText(job, labels) {
  const label = job.state === "failed" && /^exit -?\d+$/.test(job.failure) ? job.failure
    : job.state === "ended" ? labels.ended : job.state === "started" ? labels.started : "";
  return [MARKS[job.state], label].filter(Boolean).join(" ");
}

function freeText(purpose, detail, room, detailFirst) {
  if (room <= 0) return ["", ""];
  const both = [purpose, detail].filter(Boolean).join(JOB_GAP);
  if (displayWidth(both) <= room) return [purpose, detail];
  if (!purpose) return ["", wordCut(detail, room) ?? ""];
  if (!detail) return [wordCut(purpose, room) ?? "", ""];
  const [first, second] = detailFirst ? [detail, purpose] : [purpose, detail];
  const firstRoom = Math.max(room - JOB_GAP.length - displayWidth(second), Math.ceil(room * 0.6));
  const firstShown = wordCut(first, Math.min(room, firstRoom)) ?? "";
  const secondRoom = room - displayWidth(firstShown) - (firstShown ? JOB_GAP.length : 0);
  const secondShown = wordCut(second, secondRoom) ?? "";
  return detailFirst ? [secondShown, firstShown] : [firstShown, secondShown];
}

export function modelName(id) {
  const gpt = /^gpt-(\d+(?:\.\d+)?)-(sol|terra|luna)$/.exec(id);
  if (gpt) return `${gpt[2]} ${gpt[1]}`;
  const claude = /^claude-(sonnet|opus|haiku|fable)-(\d+)-(\d+)$/.exec(id);
  return claude ? `${claude[1]} ${claude[2]}.${claude[3]}` : id;
}

function progressText(progress) {
  const filled = Math.floor(8 * Math.min(1, Math.max(0, progress.done / progress.total)));
  return `▕${"█".repeat(filled)}${"░".repeat(8 - filled)}▏ ${progress.done}/${progress.total}`;
}

function rowWidth(parts) {
  return parts.reduce((width, part, index) => width + displayWidth(part.text) + (index ? (part.gap ?? JOB_GAP).length : 0), 0);
}

export function jobRow(job, now, columns, labels) {
  const end = job.state === "running" ? now : job.endedAt;
  const elapsed = job.startedAt === null || end === null ? "" : elapsedText(end - job.startedAt);
  const model = [job.model.split(", ").map(modelName).join(", "), job.effort].filter(Boolean).join(" · ");
  const kind = { text: job.kind, color: KIND_COLORS[job.kind] };
  const role = { text: job.role, id: "role", gap: " " };
  const elapsedPart = { text: elapsed, id: "elapsed", dim: true };
  const progress = job.progress ? progressText(job.progress) : "";
  const count = job.retryCount > 0 ? labels.retry(job.retryCount) : "";
  const status = { text: statusText(job, labels), color: STATE_COLORS[job.state] };
  let parts = [status, kind, role, { text: model, id: "model" }, elapsedPart, { text: progress, id: "progress" }, { text: count, id: "retry" }]
    .filter((part) => part.text);
  for (const optional of ["elapsed", "role", "retry", "progress", "model"]) {
    if (rowWidth(parts) > columns) parts = parts.filter((part) => part.id !== optional);
  }
  if (rowWidth(parts) > columns) return undefined;
  const detailText = [job.state, job.failure].some((value) => value && value.toLowerCase() === job.detail.toLowerCase()) ? "" : job.detail;
  const [purpose, detail] = freeText(job.purpose, detailText, columns - rowWidth(parts) - JOB_GAP.length, job.state === "failed");
  return [...parts, { text: purpose }, { text: detail, dim: true }].filter((part) => part.text);
}
