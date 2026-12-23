const SESSION_ID = /^[A-Za-z0-9][A-Za-z0-9-]{7,79}$/;
let pending = Promise.resolve();
// Per session: the last input length and whether a Ctrl+S stash may hold text. Claude Code 2.1.354 gives a stash back
// on every submit, so only input that emptied without a submit can be a stash.
const stashes = new Map();

function stashPossible(sessionId, length, submitted) {
  const last = stashes.get(sessionId) ?? { length: 0, possible: false };
  const possible = submitted ? false : last.possible || (last.length > 0 && length === 0);
  stashes.set(sessionId, { length, possible });
  return possible;
}

async function sha256(text) {
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(bytes), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

async function saveComposer($, suggestion, submitted) {
  let path;
  let temporary;
  try {
    const sessionId = await $.session.id();
    if (typeof sessionId !== "string" || !SESSION_ID.test(sessionId)) return;
    const configuredState = await $.env.get("XDG_STATE_HOME");
    const home = configuredState ? null : await $.env.get("HOME");
    const state = configuredState || (home && `${home}/.local/state`);
    if (!state) return;
    path = `${state}/hei5enbug-agent-setup/composer/${sessionId}.json`;
    const { text } = await $.prompt.read();
    const possible = stashPossible(sessionId, text.length, submitted);
    const writtenAt = new Date().toISOString();
    const [typedHash, suggestionHash] = await Promise.all([
      sha256(text),
      suggestion === null ? null : sha256(suggestion),
    ]);
    temporary = `${path}.${crypto.randomUUID()}.tmp`;
    await $.fs.write(temporary, JSON.stringify({
      session_id: sessionId,
      written_at: writtenAt,
      typed_length: text.length,
      typed_sha256: typedHash,
      suggestion_sha256: suggestionHash,
      stash_possible: possible,
    }));
    await $.fs.rename(temporary, path);
  } catch {
    if (temporary) await $.fs.remove(temporary).catch(() => {});
    if (path) await $.fs.remove(path).catch(() => {});
  }
}

export function recordComposer($, suggestion, submitted = false) {
  pending = pending.then(() => saveComposer($, suggestion, submitted));
  return pending;
}

async function recordEdit($, event, next) {
  const result = await next(event);
  await recordComposer($, null);
  return result;
}

export function registerComposer(on) {
  on("prompt.suggest", async ($, event, next) => {
    const result = await next(event);
    if (result?.isShown === true) await recordComposer($, event.text);
    return result;
  });

  on("prompt.edit", recordEdit);
  on("prompt.change", recordEdit);
}
