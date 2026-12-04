import { expect, mock, test } from "claude-code/testing";
import { forecast, hitRate, normalizedPath } from "./board.js";

const PLUGIN = "hei5enbug-agent-setup";
const HOUR = 60 * 60 * 1000;
const DAY = 24 * HOUR;
const NOW = Date.parse("2026-10-22T00:00:00Z");
const CWD = "/work";
const BAND = {
  plugin: PLUGIN,
  component: "AbovePrompt",
  requestId: "above-prompt",
  props: { hasSurvey: false, isWorking: true, maxRows: 10, bodyColumns: 80, scroll: { offset: 0, bodyRows: 10 }, view: {} },
} as const;

function iso(ms) {
  return new Date(ms).toISOString();
}

function agent(id, status = "running", type = "hei5enbug-agent-setup:worker") {
  return { id, status, type, description: `task ${id}` };
}

function boardWorld(on, world = {}) {
  const toasts = [];
  const registered = [];
  const runs = [];
  const state = { agents: world.agents ?? [], lists: 0 };
  const clock = mock.clock(on, { now: NOW });
  mock.env(on, { HOME: "/home/test" });
  on("fs.list", () => ({ deny: "ENOENT" }));
  on("agent.list", () => {
    state.lists += 1;
    return { value: state.agents };
  });
  on("store.get", () => ({ value: undefined }));
  on("fs.stat", (_$, e) => ({ value: { kind: "file", size: 1, mtimeMs: 0, isLink: false, realPath: world.realPaths?.[e.path] ?? e.path } }));
  on("session.id", () => ({ value: "session-test" }));
  on("session.cwd", () => ({ value: CWD }));
  on("session.usage", () => (world.usage === undefined ? { deny: "no usage" } : { value: world.usage }));
  on("ui.toast", (_$, e) => {
    toasts.push(e.text);
    return { value: undefined };
  });
  on("session.measure", (_$, e) => ({ changed: e.changed }));
  on("classic.SessionStart", () => ({}));
  on("session.end", (_$, e) => ({ sessionId: e.sessionId ?? "session-test" }));
  on("command.register", (_$, e) => {
    registered.push(e.name);
    return { value: undefined };
  });
  on("process.run", (_$, e) => {
    runs.push(e.argv);
    return { value: { exitCode: 0, stdout: world.codex ?? "", stderr: "", isStdoutTruncated: false, isStderrTruncated: false } };
  });
  on("session.start", (_$, e) => ({ cwd: e.cwd }));
  on("turn.start", (_$, e) => ({ turnId: e.turnId }));
  on("turn.complete", () => ({ text: "" }));
  on("command.run", () => ({ text: "engine command" }));
  on("tool.call", (_$, e) => world.call?.(e, clock) ?? { result: { type: "update", filePath: "", content: "" }, text: "ok" });
  on("ui.render", () => ({ type: "Text", props: {}, children: ["engine band"] }));
  return { toasts, registered, runs, state, clock };
}

function turnEnd(turnId, agentId = undefined, usage = null) {
  return { turnId, answer: "", durationMs: 1, isAborted: false, reason: "answer", usage, ...(agentId === undefined ? {} : { agentId }) };
}

function startBoard($) {
  return $.session.start({ cwd: CWD, surface: "terminal", isInteractive: true });
}

async function summary($) {
  return (await texts($, BAND)).map((item) => item.text.trim());
}

function usageOf(read, creation, input) {
  return { input_tokens: input, output_tokens: 1, cache_read_input_tokens: read, cache_creation_input_tokens: creation, model: "claude-opus-5-5" };
}

async function texts($, target) {
  const ui = await $.ui.mount({ ...target, surface: "terminal" });
  const tree = await ui.drawn();
  const findHeader = (node) => typeof node === "string" ? undefined : node.props?.key === "board-header"
    ? node : node.children?.map(findHeader).find(Boolean);
  const header = findHeader(tree);
  const found = header ? [
    ...header.children.filter((part) => part.type === "Text" && part.children.join("").trim())
      .map((part) => ({ text: part.children.join(""), props: part.props })),
    await ui.find({ type: "Text", text: "engine band" }),
  ] : await ui.findAll({ type: "Text" });
  await ui.unmount();
  return found;
}

test("한도 소진 예측은 사용률을 경과한 창 비율과 비교해 재설정 전에 100%에 닿을 때만 남은 시간을 낸다", () => {
  // given
  const weekly = { kind: "seven_day", percentUsed: 80, resetsAt: iso(NOW + 3.5 * DAY) };
  const fiveHour = { kind: "five_hour", percentUsed: 10, resetsAt: iso(NOW + 4 * HOUR) };
  const unknown = [{ kind: "spend_limit", percentUsed: 50, resetsAt: iso(NOW + HOUR) }, { kind: "seven_day", percentUsed: 50 }];

  // when
  const runsOut = forecast(weekly, NOW);
  const onTrack = forecast(fiveHour, NOW);
  const skipped = unknown.map((limit) => forecast(limit, NOW));

  // then
  expect(runsOut).toEqual({ isOnTrack: false, runsOutInMs: 21 * HOUR });
  expect(onTrack).toEqual({ isOnTrack: true });
  expect(skipped).toEqual([undefined, undefined]);
});

test("캐시 적중률은 cache_read를 cache_read, cache_creation, input의 합으로 나눈 백분율이고 토큰이 없으면 없다", () => {
  // given
  const totals = [{ read: 900, creation: 60, input: 40 }, { read: 0, creation: 0, input: 0 }];

  // when
  const rates = totals.map((value) => hitRate(value));

  // then
  expect(rates).toEqual([90, undefined]);
});

test("서로 다른 두 하위 에이전트가 같은 파일을 고치면 그 파일마다 토스트를 한 번 띄우고 띠에 충돌 수를 보인다", async ($, on) => {
  // given
  const { toasts } = boardWorld(on, { agents: [agent("a1"), agent("a2", "running", "hei5enbug-agent-setup:designer")] });
  await $.tool.call({ tool: "Edit", file_path: `${CWD}/src/app.ts`, old_string: "a", new_string: "b", agentId: "a1" });
  await $.tool.call({ tool: "Write", file_path: `${CWD}/src/only-a1.ts`, content: "x", agentId: "a1" });

  // when
  await $.tool.call({ tool: "Edit", file_path: `${CWD}/src/app.ts`, old_string: "b", new_string: "c", agentId: "a2" });
  await $.tool.call({ tool: "Edit", file_path: `${CWD}/src/app.ts`, old_string: "c", new_string: "d", agentId: "a1" });
  const band = await texts($, BAND);

  // then
  expect(toasts).toEqual(["Edit conflict: src/app.ts (hei5enbug-agent-setup:worker, hei5enbug-agent-setup:designer)"]);
  expect(band.map((item) => [item.text, item.props.color])).toEqual([
    ["● 2 running", "planMode"],
    [" · conflict 1", "error"],
    ["engine band", undefined],
  ]);
});

test("파일 경로는 작업 폴더 기준 절대 경로로 바꾸고 . 과 .. 을 접는다", () => {
  // given
  const paths = ["src/app.ts", "/work/./lib/../src/app.ts", "../other/x.ts", "/a//b/./c"];

  // when
  const normalized = paths.map((path) => normalizedPath(path, CWD));

  // then
  expect(normalized).toEqual(["/work/src/app.ts", "/work/src/app.ts", "/other/x.ts", "/a/b/c"]);
});

test("상대 경로, . 과 .. 이 섞인 경로, 심볼릭 링크 경로도 같은 파일이면 같은 파일로 보고 충돌을 찾는다", async ($, on) => {
  // given
  const { toasts } = boardWorld(on, {
    agents: [agent("a1"), agent("a2"), agent("a3")],
    realPaths: { "/work/link/app.ts": "/work/src/app.ts" },
  });
  await $.tool.call({ tool: "Edit", file_path: "src/app.ts", old_string: "a", new_string: "b", agentId: "a1" });

  // when
  await $.tool.call({ tool: "Edit", file_path: "/work/./lib/../src/app.ts", old_string: "b", new_string: "c", agentId: "a2" });
  await $.tool.call({ tool: "Write", file_path: "/work/link/app.ts", content: "x", agentId: "a3" });
  const band = await texts($, BAND);

  // then
  expect(toasts).toEqual(["Edit conflict: src/app.ts (hei5enbug-agent-setup:worker, hei5enbug-agent-setup:worker)"]);
  expect(band.map((item) => item.text)).toEqual(["● 3 running", " · conflict 1", "engine band"]);
});

test("메인 대화는 턴이 도는 동안에만 활성 소유자라서 턴 중 겹친 편집만 충돌이고 턴이 끝난 뒤 백그라운드 편집은 충돌이 아니다", async ($, on) => {
  // given
  const { toasts } = boardWorld(on, { agents: [agent("a1")] });
  await $.turn.start({ turnId: "main-1", text: "go" });
  await $.tool.call({ tool: "Edit", file_path: `${CWD}/during.ts`, old_string: "a", new_string: "b" });
  await $.tool.call({ tool: "Write", file_path: `${CWD}/after.ts`, content: "x" });

  // when
  await $.tool.call({ tool: "Edit", file_path: `${CWD}/during.ts`, old_string: "b", new_string: "c", agentId: "a1" });
  const duringTurn = await texts($, BAND);
  await $.turn.complete(turnEnd("main-1"));
  await $.tool.call({ tool: "Edit", file_path: `${CWD}/after.ts`, old_string: "x", new_string: "y", agentId: "a1" });
  const afterTurn = await texts($, BAND);

  // then
  expect(toasts).toEqual(["Edit conflict: during.ts (main, hei5enbug-agent-setup:worker)"]);
  expect(duringTurn.map((item) => item.text)).toEqual(["● 1 running", " · conflict 1", "engine band"]);
  expect(afterTurn.map((item) => item.text)).toEqual(["● 1 running", "engine band"]);
});

test("끝난 하위 에이전트가 고친 파일은 충돌로 보지 않는다", async ($, on) => {
  // given
  const { toasts } = boardWorld(on, { agents: [agent("a1", "completed"), agent("a2")] });
  await $.tool.call({ tool: "Edit", file_path: `${CWD}/src/app.ts`, old_string: "a", new_string: "b", agentId: "a1" });

  // when
  await $.tool.call({ tool: "Edit", file_path: `${CWD}/src/app.ts`, old_string: "b", new_string: "c", agentId: "a2" });
  const band = await texts($, BAND);

  // then
  expect(toasts).toEqual([]);
  expect(band.map((item) => item.text)).toEqual(["● 1 running", "engine band"]);
});

test("실패한 하위 에이전트는 자기를 시작한 메인 Agent 호출이 반환되고 10초 뒤에 사라진다",
  { options: { role_pinning: false } }, async ($, on) => {
    // given
    const SECOND = 1000;
    const agentId = "demo-a";
    const toolId = "toolu_demo_agent";
    let enter;
    const entered = new Promise((resolve) => { enter = resolve; });
    const { clock, state } = boardWorld(on, { call: async (e, fake) => {
      if (e.tool !== "Agent") return undefined;
      enter();
      await fake.sleep(4 * SECOND);
      return { result: { content: [] }, isError: true };
    } });
    on("agent.spawn", () => ({ model: "claude-sonnet-5-5", agentId }));
    await startBoard($);
    const call = $.tool.call({ tool: "Agent", tool_use_id: toolId, subagent_type: "demo-worker", description: "Fail the task", prompt: "Fail the task" });
    await entered;
    await $.agent.spawn({ tool_use_id: toolId, subagentType: "demo-worker", description: "Fail the task",
      prompt: "Fail the task", parentModel: "claude-opus-5-5", background: false, fork: false });
    await $.turn.start({ turnId: "demo-foreground", text: "", agentId });
    await clock.advance(2 * SECOND);
    state.agents = [agent(agentId, "failed")];
    await $.turn.complete(turnEnd("demo-foreground", agentId));
    await clock.advance(2 * SECOND);
    await call;

    // when
    await clock.advance(9 * SECOND);
    const beforeExpiry = await summary($);
    await clock.advance(2 * SECOND);
    const expired = await summary($);

    // then
    expect(beforeExpiry).toEqual(["✗ 1 failed", "engine band"]);
    expect(expired).toEqual(["engine band"]);
  });

for (const [status, recordedEnd] of [["failed", true], ["killed", false]] as const) {
  test(`백그라운드 하위 에이전트의 ${status} 줄은 메인 턴이 시작되고 10초 뒤에 사라진다`,
    { options: { role_pinning: false, secret_redaction: false } }, async ($, on) => {
      // given
      const SECOND = 1000;
      const agentId = "demo-b";
      const toolId = "toolu_demo_background";
      const { clock, state } = boardWorld(on, { call: async (e, fake) => {
        if (e.tool === "Bash" && e.tool_use_id === "toolu_unrelated") await fake.sleep(24 * SECOND);
        return { result: { content: [] } };
      } });
      on("agent.spawn", () => ({ model: "claude-sonnet-5-5", agentId }));
      await startBoard($);
      const unrelated = $.tool.call({ tool: "Bash", tool_use_id: "toolu_unrelated", command: "git status" });
      await clock.advance(2 * SECOND);
      await $.agent.spawn({ tool_use_id: toolId, subagentType: "demo-worker", description: "Fail in the background",
        prompt: "Fail in the background", parentModel: "claude-opus-5-5", background: true, fork: false });
      await $.turn.start({ turnId: "demo-background", text: "", agentId });
      await clock.advance(2 * SECOND);
      state.agents = [agent(agentId, status)];
      if (recordedEnd) await $.turn.complete(turnEnd("demo-background", agentId));
      const failed = await summary($);
      await clock.advance(5 * SECOND);
      await $.turn.start({ turnId: "demo-unrelated", text: "", agentId: "demo-c" });
      await $.tool.call({ tool: "Bash", tool_use_id: "toolu_other_agent", command: "git status", agentId: "demo-c" });
      await clock.advance(15 * SECOND);
      await unrelated;
      await clock.advance(10 * SECOND);
      const afterUnrelated = await summary($);
      await clock.advance(90 * SECOND);
      const stillWaiting = await summary($);

      // when
      await $.turn.start({ turnId: "demo-main", text: "" });
      await clock.advance(9 * SECOND);
      const beforeExpiry = await summary($);
      await clock.advance(2 * SECOND);
      const expired = await summary($);

      // then
      expect(failed[0]).toBe("✗ 1 failed");
      expect(afterUnrelated[0]).toBe("✗ 1 failed");
      expect(stillWaiting).toEqual(["✗ 1 failed", "engine band"]);
      expect(beforeExpiry).toEqual(stillWaiting);
      expect(expired).toEqual(["engine band"]);
    });
}

test("하위 에이전트의 턴은 캐시 적중률을 바꾸지 않고 메인 턴 시작이 메인 대화의 편집 목록을 비워 이전 편집과 충돌하지 않는다", async ($, on) => {
  // given
  const { toasts } = boardWorld(on, { agents: [agent("a1"), agent("a2")] });
  await $.session.measure({ context: { window: 200000, tokens: 24000, percent: 12 }, rateLimits: [], changed: ["context"] });
  await $.turn.complete(turnEnd("main-1", undefined, usageOf(80, 10, 10)));
  await $.tool.call({ tool: "Edit", file_path: `${CWD}/README.md`, old_string: "a", new_string: "b" });
  await $.turn.start({ turnId: "sub-1", text: "", agentId: "a1" });
  await $.turn.complete(turnEnd("sub-1", "a1", usageOf(0, 500, 500)));
  const afterSubagent = await texts($, BAND);
  await $.turn.start({ turnId: "main-2", text: "next" });

  // when
  await $.tool.call({ tool: "Edit", file_path: `${CWD}/README.md`, old_string: "b", new_string: "c", agentId: "a2" });
  const afterMain = await texts($, BAND);

  // then
  expect(afterSubagent.map((item) => item.text)).toEqual(["● 1 running", "  ✓ 1 done", " · ctx 12%", " · cache 80%", "engine band"]);
  expect(toasts).toEqual([]);
  expect(afterMain.some((item) => item.text.includes("conflict"))).toBe(false);
});

test("하위 에이전트가 없고 충돌도 없으면 띠에는 다른 Mod의 출력만 남긴다", async ($, on) => {
  // given
  boardWorld(on, { agents: [agent("a1", "completed")] });

  // when
  const band = await texts($, BAND);

  // then
  expect(band.map((item) => item.text)).toEqual(["engine band"]);
});

test("띠를 마운트해 둔 채 두 하위 에이전트가 같은 파일을 고치면 다시 마운트하지 않아도 충돌 수를 그린다", async ($, on) => {
  // given
  boardWorld(on, { agents: [agent("a1"), agent("a2")] });
  await $.tool.call({ tool: "Write", file_path: `${CWD}/src/new.ts`, content: "x", agentId: "a1" });
  const ui = await $.ui.mount({ ...BAND, surface: "terminal" });
  const before = await ui.find({ type: "Text", text: / · conflict \d+$/ });

  // when
  await $.tool.call({ tool: "Edit", file_path: `${CWD}/src/new.ts`, old_string: "x", new_string: "y", agentId: "a2" });
  const after = await ui.find({ type: "Text", text: / · conflict \d+$/ });
  await ui.unmount();

  // then
  expect(before).toBeUndefined();
  expect(after?.text).toBe(" · conflict 1");
});

test("/clear와 /resume 뒤에는 캐시 적중률과 사용량을 비우고 다음 메인 턴 시작에 한도와 예측을 다시 채운다", async ($, on) => {
  // given
  const before = { startedAt: NOW, context: { window: 200000, tokens: 24000, percent: 12 }, rateLimits: [{ kind: "five_hour", percentUsed: 40, resetsAt: iso(NOW + 4 * HOUR) }] };
  const after = { startedAt: NOW, context: { window: 200000, tokens: 2000, percent: 1 }, rateLimits: [{ kind: "five_hour", percentUsed: 10, resetsAt: iso(NOW + 4 * HOUR) }] };
  const world = { usage: before as any };
  boardWorld(on, world);
  await $.session.start({ cwd: CWD, surface: "terminal", isInteractive: true });
  await $.turn.complete(turnEnd("main-1", undefined, usageOf(80, 10, 10)));
  const seeded = await texts($, BAND);

  // when
  world.usage = after;
  await $.session.end({ reason: "clear" });
  const cleared = await texts($, BAND);
  await $.turn.start({ turnId: "sub-1", text: "", agentId: "a1" });
  const afterSubagent = await texts($, BAND);
  await $.turn.start({ turnId: "main-2", text: "next" });
  const reseeded = await texts($, BAND);
  world.usage = before;
  await $.session.end({ reason: "resume" });
  await $.turn.start({ turnId: "main-3", text: "next" });
  const resumed = await texts($, BAND);

  // then
  expect(seeded.map((item) => [item.text, item.props.color])).toEqual([["ctx 12%", "success"], [" · cache 80%", "success"], [" · 5h 40%", "warning"], ["engine band", undefined]]);
  expect(cleared.map((item) => item.text)).toEqual(["engine band"]);
  expect(afterSubagent.map((item) => item.text)).toEqual(["engine band"]);
  expect(reseeded.map((item) => [item.text, item.props.color])).toEqual([["ctx 1%", "success"], [" · 5h 10%", "success"], ["engine band", undefined]]);
  expect(resumed.map((item) => item.text)).toEqual(["ctx 12%", " · 5h 40%", "engine band"]);
});

test("session.end가 다른 사유로 오면 사용량을 비우지 않고 session.start가 처음 사용량을 채운다", async ($, on) => {
  // given
  const usage = { startedAt: NOW, context: { window: 200000, tokens: 24000, percent: 12 }, rateLimits: [] };
  boardWorld(on, { usage });
  await $.session.start({ cwd: CWD, surface: "terminal", isInteractive: true });

  // when
  await $.session.end({ reason: "logout" });
  const band = await texts($, BAND);

  // then
  expect(band.map((item) => item.text)).toEqual(["ctx 12%", "engine band"]);
});

test("사용량을 읽지 못해도 시작과 메인 턴 시작은 실패하지 않고 읽을 수 있게 되면 다음 메인 턴 시작에 채운다", async ($, on) => {
  // given
  const world = { usage: undefined as any };
  boardWorld(on, world);
  await $.session.start({ cwd: CWD, surface: "terminal", isInteractive: true });
  await $.turn.start({ turnId: "main-1", text: "go" });
  const missing = await texts($, BAND);

  // when
  world.usage = { startedAt: NOW, context: { window: 200000, tokens: 24000, percent: 12 }, rateLimits: [] };
  await $.turn.start({ turnId: "main-2", text: "go" });
  const found = await texts($, BAND);

  // then
  expect(missing.map((item) => item.text)).toEqual(["engine band"]);
  expect(found.map((item) => item.text)).toEqual(["ctx 12%", "engine band"]);
});

test("classic.SessionStart 훅은 등록하지 않아 /clear 뒤에도 엔진 이벤트만 지나간다", async ($, on) => {
  // given
  const usage = { startedAt: NOW, context: { window: 200000, tokens: 24000, percent: 12 }, rateLimits: [] };
  boardWorld(on, { usage });

  // when
  const answer = await $.classic.SessionStart({ source: "clear" });
  const band = await texts($, BAND);

  // then
  expect(answer).toEqual({});
  expect(band.map((item) => item.text)).toEqual(["engine band"]);
});

test("작업이 없으면 테두리 없이 사용량을 한 줄로 표시하고, 사용량과 소진 속도에 따라 색을 바꾼다", async ($, on) => {
  // given
  const usage = {
    startedAt: NOW,
    context: { window: 200000, tokens: 24000, percent: 34 },
    rateLimits: [
      { kind: "five_hour", percentUsed: 10, resetsAt: iso(NOW + 4 * HOUR) },
      { kind: "seven_day", percentUsed: 80, resetsAt: iso(NOW + 3.5 * DAY) },
      { kind: "spend_limit", percentUsed: 50, resetsAt: iso(NOW + HOUR) },
    ],
  };
  const { clock } = boardWorld(on, { usage, codex: '{"weekly_used_percent": 90}' });
  await $.session.start({ cwd: CWD, surface: "terminal", isInteractive: true });
  await $.turn.complete(turnEnd("main-1", undefined, usageOf(920, 40, 40)));
  await clock.settle();

  // when
  const band = await texts($, BAND);
  const ui = await $.ui.mount({ ...BAND, surface: "terminal" });
  const frame = await ui.find({ key: "board-frame" });

  // then
  expect(frame).toBeUndefined();
  expect(band.map((item) => [item.text, item.props.color])).toEqual([
    ["ctx 34%", "success"],
    [" · cache 92%", "success"],
    [" · 5h 10%", "success"],
    [" · wk 80%", "warning"],
    [" · Codex 90%", "error"],
    ["engine band", undefined],
  ]);
  expect(band.slice(0, 5).map((item) => item.text).join("").length).toBeLessThan(60);
});

test("띠는 알려진 값만 보이고 작업 수와 conflict는 0이 아닐 때만 덧붙이며 서베이 중에는 건드리지 않는다", async ($, on) => {
  // given
  const usage = { startedAt: NOW, context: { window: 200000, tokens: 1, percent: 5 }, rateLimits: [] };
  boardWorld(on, { usage, agents: [agent("a1"), agent("a2")] });
  await $.session.start({ cwd: CWD, surface: "terminal", isInteractive: true });
  await $.tool.call({ tool: "Edit", file_path: `${CWD}/src/app.ts`, old_string: "a", new_string: "b", agentId: "a1" });
  await $.tool.call({ tool: "Edit", file_path: `${CWD}/src/app.ts`, old_string: "b", new_string: "c", agentId: "a2" });

  // when
  const band = await texts($, BAND);
  const survey = await texts($, { ...BAND, props: { ...BAND.props, hasSurvey: true } });

  // then
  expect(band.map((item) => [item.text, item.props.color])).toEqual([
    ["● 2 running", "planMode"],
    [" · ctx 5%", "success"],
    [" · conflict 1", "error"],
    ["engine band", undefined],
  ]);
  expect(survey.map((item) => item.text)).toEqual(["engine band"]);
});

test("테두리가 좁아지면 위쪽 항목을 끝부터 빼고 더 좁아지면 한 줄 요약으로 바꾼다", async ($, on) => {
  // given
  const usage = {
    startedAt: NOW,
    context: { window: 200000, tokens: 24000, percent: 34 },
    rateLimits: [
      { kind: "five_hour", percentUsed: 10, resetsAt: iso(NOW + 4 * HOUR) },
      { kind: "seven_day", percentUsed: 80, resetsAt: iso(NOW + 3.5 * DAY) },
    ],
  };
  const { clock } = boardWorld(on, { usage, codex: '{"weekly_used_percent": 51.2}', agents: [agent("a1"), agent("a2")] });
  await $.session.start({ cwd: CWD, surface: "terminal", isInteractive: true });
  await $.command.run({ command: "work-board", args: "" });
  await $.turn.complete(turnEnd("main-1", undefined, usageOf(920, 40, 40)));
  await clock.settle();
  await $.tool.call({ tool: "Edit", file_path: `${CWD}/src/app.ts`, old_string: "a", new_string: "b", agentId: "a1" });
  await $.tool.call({ tool: "Edit", file_path: `${CWD}/src/app.ts`, old_string: "b", new_string: "c", agentId: "a2" });
  const at = async (bodyColumns) => {
    const target = { ...BAND, props: { ...BAND.props, bodyColumns } };
    const ui = await $.ui.mount({ ...target, surface: "terminal" });
    const frame = await ui.find({ key: "board-frame" });
    await ui.unmount();
    const found = await texts($, target);
    return { frame, parts: found.filter((item) => item.text !== "engine band") };
  };

  // when
  const narrow = await at(28);
  const medium = await at(40);
  const wide = await at(105);

  // then
  const width = (items) => items.map((item) => item.text).join("").length;
  expect(narrow.frame).toBeUndefined();
  expect(narrow.parts.map((item) => item.text)).toEqual(["● 2 running", " · conflict 1"]);
  expect(width(narrow.parts)).toBeLessThanOrEqual(28);
  expect(medium.frame).toBeDefined();
  expect(medium.parts.map((item) => item.text)).toEqual(["● 2 running", " · ctx 34%"]);
  expect(wide.parts.map((item) => item.text)).toEqual(["● 2 running", " · ctx 34%", " · cache 92%", " · 5h 10%", " · wk 80%", " · Codex 51%", " · conflict 1"]);
  expect(narrow.parts.every((item) => item.props.wrap === "truncate-end")).toBe(true);
});

test("표시할 값이 없으면 띠는 다른 Mod의 출력만 남긴다", async ($, on) => {
  // given
  boardWorld(on);

  // when
  const band = await texts($, BAND);

  // then
  expect(band.map((item) => item.text)).toEqual(["engine band"]);
});

test("메인 턴이 끝나면 Codex 사용률을 기다리지 않고 새로 읽되 하위 에이전트의 턴과 5분 안의 턴은 다시 읽지 않는다", async ($, on) => {
  // given
  const { runs, clock } = boardWorld(on, { codex: '{"weekly_used_percent": 30}' });

  // when
  await $.turn.complete(turnEnd("sub-1", "a1"));
  await clock.settle();
  const afterSubagent = runs.length;
  await $.turn.complete(turnEnd("main-1"));
  await clock.settle();
  const afterMain = runs.length;
  await $.turn.complete(turnEnd("main-2"));
  await clock.settle();
  const withinTtl = runs.length;
  await clock.advance(5 * 60 * 1000);
  await $.turn.complete(turnEnd("main-3"));
  await clock.settle();
  const band = await texts($, BAND);

  // then
  expect([afterSubagent, afterMain, withinTtl, runs.length]).toEqual([0, 1, 1, 2]);
  expect(band.map((item) => item.text)).toEqual(["Codex 30%", "engine band"]);
});

test("work_board 옵션이 꺼지면 명령을 등록하지 않고 하위 에이전트가 돌아도 띠를 그리지 않는다", { options: { work_board: false } }, async ($, on) => {
  // given
  const { registered } = boardWorld(on, { agents: [agent("a1")] });

  // when
  await $.session.start({ cwd: CWD, surface: "terminal", isInteractive: true });
  const answer = await $.command.run({ command: "work-board", args: "" });
  const band = await texts($, BAND);

  // then
  expect(registered).toEqual([]);
  expect(answer.text).toBe("engine command");
  expect(band.map((item) => item.text)).toEqual(["engine band"]);
});
