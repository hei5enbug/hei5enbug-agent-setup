const SECOND = 1000;
export const DONE_KEEP_MS = 60 * SECOND;
export const SHELL_SHOW_MS = 5 * SECOND;
const PID_CHECK_MS = 10 * SECOND;
const ACTIVE = new Set(["pending", "running", "waiting"]);
const FAILED_AGENT = new Set(["failed", "killed"]);
const KINDS = new Set(["codex_run", "e2e_campaign"]);
const STATES = new Set(["running", "done", "failed"]);
const STATE_ORDER = ["running", "started", "failed", "done"];
const MARKS = { running: "●", started: "▸", done: "✓", failed: "✗" };
export const STATE_COLORS = { running: "suggestion", started: "subtle", done: "success", failed: "error" };
const SESSION_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
const PURPOSE_LIMIT = 120;
const TEXT_LIMIT = 200;
const ELLIPSIS = "…";
const GAP = "  ";
const MIN_FREE = 16;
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
    model: cleanText(data.model, 64),
    effort: cleanText(data.effort, 16),
    purpose: cleanText(data.purpose, PURPOSE_LIMIT),
    pid: Number.isInteger(data.pid) && data.pid > 0 ? data.pid : null,
    startedAt: timeOf(data.started_at),
    endedAt: data.state === "running" ? null : timeOf(data.ended_at) ?? timeOf(data.updated_at),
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
  if (job.state !== "running" || job.pid === null) return job;
  const ended = endedPids.get(job.id);
  if (ended !== undefined) return { ...job, state: "failed", error: "process ended", endedAt: ended };
  if (now - (pidChecks.get(job.id) ?? 0) < PID_CHECK_MS || now - mtime < PID_CHECK_MS) return job;
  pidChecks.set(job.id, now);
  if (!(await processGone($, job.pid))) return job;
  endedPids.set(job.id, now);
  return { ...job, state: "failed", error: "process ended", endedAt: now };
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
    if (held.job !== undefined) jobs.push(await liveness($, held.job, now, mtime));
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
    kind: `agent ${shortName(agent.type)}`,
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
  const family = job.kind === "e2e_campaign" ? "e2e" : job.model.startsWith("claude") ? "claude" : "codex";
  const progress = job.progress === null ? "" : `${job.progress.done} of ${job.progress.total}`;
  return {
    id: `file:${job.id}`,
    kind: [family, shortName(job.role)].filter(Boolean).join(" "),
    model: job.model,
    effort: job.effort,
    state: job.state,
    startedAt: job.startedAt,
    endedAt: job.endedAt,
    purpose: job.purpose,
    detail: job.state === "failed" ? job.error || job.lastLine : progress || job.lastLine,
    failure: job.exit === null ? "failed" : `exit ${job.exit}`,
  };
}

export function shellJob(id, record) {
  const state = record.isBackground ? "started" : record.endedAt === null ? "running" : record.isError ? "failed" : "done";
  return { id: `bash:${id}`, kind: "bash", model: "", effort: "", state, startedAt: record.startedAt, endedAt: record.endedAt, purpose: record.purpose, detail: "", failure: "failed" };
}

export function dismissKey(job) {
  return `${job.id}@${job.endedAt ?? job.state}`;
}

export function isShown(job, now, dismissed) {
  if (dismissed.has(dismissKey(job))) return false;
  if (job.state === "done") return job.endedAt !== null && now - job.endedAt < DONE_KEEP_MS;
  if (job.state === "started") return job.startedAt !== null && now - job.startedAt < DONE_KEEP_MS;
  return true;
}

export function ordered(jobs) {
  const rank = (job) => STATE_ORDER.indexOf(job.state);
  return [...jobs].sort((a, b) => rank(a) - rank(b) || (a.startedAt ?? 0) - (b.startedAt ?? 0) || (a.id < b.id ? -1 : 1));
}

export function countParts(jobs) {
  const counts = Object.fromEntries(STATE_ORDER.map((state) => [state, 0]));
  for (const job of jobs) counts[job.state] += 1;
  return ["running", "started", "done", "failed"]
    .filter((state) => counts[state] > 0)
    .map((state) => ({ id: state, group: "jobs", text: `${MARKS[state]} ${counts[state]} ${state}`, color: STATE_COLORS[state] }));
}

function statusText(job) {
  return job.state === "failed" ? `${MARKS.failed} ${job.failure}` : `${MARKS[job.state]} ${job.state}`;
}

function freeText(purpose, detail, room, detailFirst) {
  if (room <= 0) return "";
  const both = [purpose, detail].filter(Boolean).join(GAP);
  if (displayWidth(both) <= room) return both;
  if (!purpose || !detail) return wordCut(purpose || detail, room) ?? "";
  const [first, second] = detailFirst ? [detail, purpose] : [purpose, detail];
  const firstRoom = Math.max(room - GAP.length - displayWidth(second), Math.ceil(room * 0.6));
  const firstShown = wordCut(first, Math.min(room, firstRoom)) ?? "";
  const secondShown = wordCut(second, room - displayWidth(firstShown) - (firstShown ? GAP.length : 0)) ?? "";
  return (detailFirst ? [secondShown, firstShown] : [firstShown, secondShown]).filter(Boolean).join(GAP);
}

export function jobRow(job, now, columns) {
  const end = job.state === "running" ? now : job.state === "started" ? null : job.endedAt;
  const elapsed = job.startedAt === null || end === null ? "" : elapsedText(end - job.startedAt);
  const model = [job.model, job.effort].filter(Boolean).join(" ");
  const head = (withModel) => [job.kind, withModel ? model : "", statusText(job), elapsed].filter(Boolean).join(GAP);
  let line = head(true);
  if (model !== "" && columns - displayWidth(line) - GAP.length < MIN_FREE) line = head(false);
  if (displayWidth(line) > columns) return wordCut(line, columns) ?? "";
  const tail = freeText(job.purpose, job.detail, columns - displayWidth(line) - GAP.length, job.state === "failed");
  return tail === "" ? line : `${line}${GAP}${tail}`;
}
