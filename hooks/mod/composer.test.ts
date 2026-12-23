import { expect, test } from "claude-code/testing";
import { register } from "./register.js";

function composer(sessionId = "demo-session") {
  const handlers = new Map();
  const files = new Map();
  const handle = { catch() { return handle; } };
  register((event, ...args) => {
    handlers.set(event, [...(handlers.get(event) ?? []), args.at(-1)]);
    return handle;
  }, { agent_guard: false, role_pinning: false, risk_highlight: false, work_board: false, secret_redaction: false });
  let draft = "";
  const $ = {
    env: { get: async (name) => name === "XDG_STATE_HOME" ? "/tmp/demo-state" : undefined },
    session: { id: async () => sessionId },
    prompt: { read: async () => ({ text: draft, cursor: draft.length }) },
    fs: {
      write: async (path, text) => { files.set(path, text); },
      rename: async (from, to) => {
        files.set(to, files.get(from));
        files.delete(from);
      },
      remove: async (path) => { files.delete(path); },
    },
  };
  async function fire(name, event, result, typed = "") {
    const next = async () => {
      draft = typed;
      return result;
    };
    await (handlers.get(name) ?? []).reduceRight((inner, hook) => () => hook($, event, inner), next)();
  }
  const path = `/tmp/demo-state/hei5enbug-agent-setup/composer/${sessionId}.json`;
  return { fire, raw: () => files.get(path), record: () => JSON.parse(files.get(path) ?? "null") };
}

const emptyHash = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855";

test("화면에 나온 입력 제안은 원문 없이 해시만 저장한다", async () => {
  // given
  const { fire, record, raw } = composer();

  // when
  await fire("prompt.suggest", { text: "run the tests" }, { isShown: true });

  // then
  expect(record()).toMatchObject({ session_id: "demo-session", typed_length: 0, typed_sha256: emptyHash,
    suggestion_sha256: "1c4ef3282249620ada0a1534e3cbe5672f110668a55a485112af0a434e19fa14" });
  expect(raw()).not.toContain("run the tests");
  expect(Number.isNaN(Date.parse(record().written_at))).toBe(false);
});

test("표시되지 않은 제안은 기록을 쓰지 않는다", async () => {
  // given
  const { fire, record } = composer();

  // when
  await fire("prompt.suggest", { text: "run the tests" }, { isShown: false });

  // then
  expect(record()).toBeNull();
});

for (const event of ["prompt.edit", "prompt.change", "prompt.submit"]) {
  test(`${event}가 끝나면 제안을 지우고 현재 입력의 길이와 해시만 저장한다`, async () => {
    // given
    const { fire, record, raw } = composer();
    const typed = event === "prompt.submit" ? "" : "demo-secret-text";
    await fire("prompt.suggest", { text: "run the tests" }, { isShown: true });

    // when
    await fire(event, {}, {}, typed);

    // then
    expect(record()).toMatchObject({ typed_length: typed ? 16 : 0, suggestion_sha256: null,
      typed_sha256: typed ? "925f8df1c0a05364c2fc256c1ebe05461a19d11b6c1213e3b478f6112304c663" : emptyHash });
    expect(raw()).not.toContain("demo-secret-text");
  });
}

test("제출 없이 비워진 입력은 보관된 글이 있을 수 있다고 기록하고 제출하면 지운다", async () => {
  // given
  const { fire, record } = composer("demo-stash-a");
  await fire("prompt.change", {}, {}, "draft alpha line");

  // when
  await fire("prompt.change", {}, {}, "");
  const emptied = record().stash_possible;
  await fire("prompt.change", {}, {}, "second text");
  const retyped = record().stash_possible;
  await fire("prompt.submit", {}, {}, "");

  // then
  expect([emptied, retyped, record().stash_possible]).toEqual([true, true, false]);
});

test("입력을 쓰고 제출하기만 한 세션은 보관된 글이 없다고 기록한다", async () => {
  // given
  const { fire, record } = composer("demo-stash-b");

  // when
  await fire("prompt.change", {}, {}, "draft alpha line");
  const typed = record().stash_possible;
  await fire("prompt.submit", {}, {}, "");

  // then
  expect([typed, record().stash_possible]).toEqual([false, false]);
});
