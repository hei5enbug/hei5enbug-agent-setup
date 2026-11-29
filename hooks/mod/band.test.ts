import { expect, mock, test } from "claude-code/testing";
import { displayWidth } from "./band.js";

const PLUGIN = "hei5enbug-agent-setup";
const SECOND = 1000;
const MINUTE = 60 * SECOND;
const TICK = 2 * SECOND;
const NOW = Date.parse("2026-11-25T06:00:00Z");
const SESSION = "demo-session";
const FOLDER = `/tmp/work/state/hei5enbug-agent-setup/jobs/${SESSION}`;
const BAND = {
  plugin: PLUGIN,
  component: "AbovePrompt",
  requestId: "above-prompt",
  props: { hasSurvey: false, isWorking: true, maxRows: 20, bodyColumns: 80, scroll: { offset: 0, bodyRows: 20 }, view: {} },
} as const;
const START = { cwd: "/tmp/work/demo", surface: "terminal", isInteractive: true } as const;
const BASH_RESULT = { result: { stdout: "ok", stderr: "", interrupted: false, isImage: false } };
const ISOLATED = { options: { secret_redaction: false, role_pinning: false } };

function iso(ms: number) {
  return new Date(ms).toISOString();
}

function status(overrides: Record<string, unknown> = {}) {
  return JSON.stringify({
    version: 1,
    job_id: "job-a",
    kind: "codex_run",
    role: "hei5enbug-agent-setup:worker",
    model: "gpt-6.2-sol",
    effort: "high",
    purpose: "docs-a: #137",
    pid: 4242,
    started_at: iso(NOW - 12 * MINUTE),
    updated_at: iso(NOW - 30 * SECOND),
    state: "running",
    last_line: "2 of 3 commits",
    progress: null,
    exit: null,
    error: null,
    ended_at: null,
    ...overrides,
  });
}

type World = {
  files?: Record<string, { mtimeMs: number; body: string }>;
  agents?: unknown[];
  roles?: unknown[];
  stored?: Record<string, unknown>;
  gone?: number[];
  bash?: (e: any, clock: any) => any;
};

function bandWorld(on, world: World = {}) {
  const files = new Map(Object.entries(world.files ?? {}));
  const reads: string[] = [];
  const kills: string[] = [];
  const toasts: string[] = [];
  const opens: unknown[] = [];
  const models: string[] = [];
  const submitted: any[] = [];
  const saved = new Map<string, unknown>(Object.entries(world.stored ?? {}));
  if (world.roles !== undefined) saved.set("roles", { [SESSION]: world.roles });
  const clock = mock.clock(on, { now: NOW });
  mock.env(on, { HOME: "/home/test", XDG_STATE_HOME: "/tmp/work/state" });
  on("session.id", () => ({ value: SESSION }));
  on("session.cwd", () => ({ value: START.cwd }));
  on("session.usage", () => ({ deny: "no usage" }));
  on("agent.list", () => ({ value: world.agents ?? [] }));
  on("store.get", (_$, e) => ({ value: saved.get(e.key) }));
  on("store.set", (_$, e) => {
    saved.set(e.key, e.value);
    return { value: undefined };
  });
  on("fs.list", (_$, e) => (e.path === FOLDER
    ? { value: [...files].map(([name, file]) => ({ name, kind: "file", size: file.body.length, mtimeMs: file.mtimeMs, isLink: false })) }
    : { deny: "ENOENT" }));
  on("fs.read", (_$, e) => {
    const file = e.path.startsWith(`${FOLDER}/`) ? files.get(e.path.slice(FOLDER.length + 1)) : undefined;
    if (file === undefined) return { deny: "ENOENT" };
    reads.push(e.path.slice(FOLDER.length + 1));
    return { value: file.body };
  });
  on("process.run", (_$, e) => {
    if (e.argv[0] === "kill") kills.push(e.argv[2]);
    const gone = e.argv[0] === "kill" && (world.gone ?? []).includes(Number(e.argv[2]));
    return { value: { exitCode: gone ? 1 : 0, stdout: "", stderr: gone ? `kill: ${e.argv[2]}: No such process` : "", isStdoutTruncated: false, isStderrTruncated: false } };
  });
  on("model.complete", () => {
    models.push("complete");
    return { value: { isAnswered: false, reason: "not in this test" } };
  });
  on("model.fork", () => {
    models.push("fork");
    return { value: { isAnswered: false, reason: "not in this test" } };
  });
  on("ui.toast", (_$, e) => {
    toasts.push(e.text);
    return { value: undefined };
  });
  on("ui.open", (_$, e) => {
    opens.push(e);
    return { value: { isPlaced: true } };
  });
  on("command.register", () => ({ value: undefined }));
  on("session.start", (_$, e) => ({ cwd: e.cwd }));
  on("turn.start", (_$, e) => ({ turnId: e.turnId }));
  on("turn.complete", () => ({ text: "" }));
  on("command.run", () => ({ text: "engine command" }));
  on("prompt.submit", (_$, e) => {
    submitted.push(e);
    return { text: e.text };
  });
  on("tool.call", async (_$, e) => (world.bash === undefined ? BASH_RESULT : world.bash(e, clock)));
  on("ui.render", () => ({ type: "Text", props: {}, children: ["engine band"] }));
  return { files, reads, kills, toasts, opens, models, submitted, saved, clock };
}

async function band($, bodyColumns = 80) {
  const ui = await $.ui.mount({ ...BAND, props: { ...BAND.props, bodyColumns }, surface: "terminal" });
  const found = await ui.findAll({ type: "Text" });
  await ui.unmount();
  return found;
}

async function lines($, bodyColumns = 80) {
  return (await band($, bodyColumns)).map((item) => item.text);
}

function agent(id: string, status: string, type: string, description: string) {
  return { id, status, type, description };
}

function bash(command: string, description: string, toolUseId: string, extra: Record<string, unknown> = {}) {
  return { tool: "Bash", command, description, tool_use_id: toolUseId, ...extra };
}

test("러너 상태 파일과 실행 중인 하위 에이전트가 있으면 접힌 띠는 ● 2 running을 보이고 펼친 띠는 두 작업의 종류, 모델과 사고 강도, 상태, 경과 시간, 목적을 보인다", async ($, on) => {
  // given
  const { clock } = bandWorld(on, {
    files: { "job-a.json": { mtimeMs: NOW - 30 * SECOND, body: status() } },
    agents: [agent("a1", "running", "hei5enbug-agent-setup:worker", "review band rows")],
    roles: [{ agentId: "a1", agent: "hei5enbug-agent-setup:worker", model: "claude-sonnet-5-5", effort: "high", time: NOW }],
  });
  await $.session.start(START);
  await $.turn.start({ turnId: "sub-1", text: "", agentId: "a1" });
  await clock.advance(TICK);
  const collapsed = await band($);
  await $.command.run({ command: "work-board", args: "" });

  // when
  const expanded = await lines($);

  // then
  expect(collapsed.map((item) => [item.text, item.props.color])).toEqual([["● 2 running", "suggestion"], ["engine band", undefined]]);
  expect(expanded).toEqual([
    "● 2 running",
    "codex worker  gpt-6.2-sol high  ● running  12m02s  docs-a: #137  2 of 3 commits",
    "agent worker  claude-sonnet-5-5 high  ● running  2s  review band rows",
    "engine band",
  ]);
});

test("종료 코드 0으로 끝난 상태 파일은 60초 뒤 띠에서 빠지고 종료 코드 1로 끝난 파일은 종료 코드와 오류를 보이며 남는다", async ($, on) => {
  // given
  const { clock } = bandWorld(on, {
    files: {
      "job-ok.json": { mtimeMs: NOW, body: status({ job_id: "job-ok", state: "done", exit: 0, started_at: iso(NOW - 3 * MINUTE), ended_at: iso(NOW) }) },
      "job-bad.json": {
        mtimeMs: NOW,
        body: status({ job_id: "job-bad", purpose: "docs-b: #138", state: "failed", exit: 1, error: "codex exited", started_at: iso(NOW - 2 * MINUTE), ended_at: iso(NOW) }),
      },
    },
  });
  await $.session.start(START);
  await $.command.run({ command: "work-board", args: "" });
  await clock.advance(TICK);
  const before = await band($);

  // when
  await clock.advance(60 * SECOND);
  const after = await band($);

  // then
  expect(before.map((item) => [item.text, item.props.color ?? (item.props.dimColor ? "dim" : undefined)])).toEqual([
    ["✓ 1 done", "success"],
    ["  ✗ 1 failed", "error"],
    ["codex worker  gpt-6.2-sol high  ✗ exit 1  2m00s  docs-b: #138  codex exited", "error"],
    ["codex worker  gpt-6.2-sol high  ✓ done  3m00s  docs-a: #137  2 of 3 commits", "dim"],
    ["engine band", undefined],
  ]);
  expect(after.map((item) => item.text)).toEqual([
    "✗ 1 failed",
    "codex worker  gpt-6.2-sol high  ✗ exit 1  2m00s  docs-b: #138  codex exited",
    "engine band",
  ]);
});

test("/work-board clear는 실패한 작업을 띠에서 빼고 그 id를 세션별로 $.store에 남긴다", async ($, on) => {
  // given
  const { clock, saved, toasts } = bandWorld(on, {
    files: { "job-bad.json": { mtimeMs: NOW, body: status({ job_id: "job-bad", state: "failed", exit: 1, error: "codex exited", ended_at: iso(NOW) }) } },
  });
  await $.session.start(START);
  await clock.advance(TICK);
  const before = await lines($);

  // when
  const answer = await $.command.run({ command: "work-board", args: "clear" });

  // then
  expect(before).toEqual(["✗ 1 failed", "engine band"]);
  expect(await lines($)).toEqual(["engine band"]);
  expect(answer.text).toBeUndefined();
  expect(toasts).toEqual(["Work board: cleared 1"]);
  expect((saved.get("boardDismissed") as any)[SESSION].ids).toEqual([`file:job-bad@${NOW}`]);
});

test("/work-board clear 뒤 같은 하위 에이전트가 다시 시작한 턴은 띠에 다시 보이고 그 턴이 끝나면 새 종료 시각으로 지울 수 있다", async ($, on) => {
  // given
  const agents = [agent("a9", "completed", "other-plugin:helper", "summarize the log")];
  const { clock } = bandWorld(on, { agents });
  const turn = (turnId) => ({ turnId, text: "", agentId: "a9" });
  const complete = (turnId) => $.turn.complete({
    turnId, agentId: "a9", answer: "", durationMs: TICK, isAborted: false, reason: "answer",
    usage: { input_tokens: 1, output_tokens: 1, cache_read_input_tokens: 0, cache_creation_input_tokens: 0, model: "claude-haiku-5-5" },
  });
  await $.session.start(START);
  await $.turn.start(turn("sub-1"));
  await clock.advance(TICK);
  await complete("sub-1");
  await $.command.run({ command: "work-board", args: "clear" });
  const cleared = await lines($);

  // when
  agents[0] = agent("a9", "running", "other-plugin:helper", "summarize the log");
  await $.turn.start(turn("sub-2"));
  await clock.advance(TICK);
  const resumed = await lines($);
  agents[0] = agent("a9", "completed", "other-plugin:helper", "summarize the log");
  await complete("sub-2");
  const again = await lines($);
  await $.command.run({ command: "work-board", args: "clear" });

  // then
  expect(cleared).toEqual(["engine band"]);
  expect(resumed[0]).toBe("● 1 running");
  expect(again[0]).toBe("✓ 1 done");
  expect(await lines($)).toEqual(["engine band"]);
});

test("$.store에 이 세션의 지운 id가 있으면 다시 불러온 뒤에도 그 실패를 띠에 보이지 않는다", async ($, on) => {
  // given
  const { clock } = bandWorld(on, {
    files: { "job-bad.json": { mtimeMs: NOW, body: status({ job_id: "job-bad", state: "failed", exit: 1, ended_at: iso(NOW) }) } },
    stored: { boardDismissed: { [SESSION]: { ids: [`file:job-bad@${NOW}`], time: NOW } } },
  });
  await $.session.start(START);

  // when
  await clock.advance(TICK);

  // then
  expect(await lines($)).toEqual(["engine band"]);
});

test("80칸과 52칸 띠에서 모든 작업 줄은 한 줄 너비 안에 들고 단어 중간에서 자르지 않으며 좁으면 모델보다 목적을 남긴다", async ($, on) => {
  // given
  const { clock } = bandWorld(on, {
    files: {
      "job-long.json": {
        mtimeMs: NOW,
        body: status({ job_id: "job-long", purpose: "Implement package M2 of the plan for issue 142", last_line: "Ran the mod tests and fixed two rows" }),
      },
      "job-ko.json": {
        mtimeMs: NOW,
        body: status({
          job_id: "job-ko",
          role: "hei5enbug-agent-setup:reviewer",
          model: "gpt-6.1-terra",
          purpose: "상태 띠의 줄 너비를 확인한다",
          state: "failed",
          exit: 2,
          error: "runner exited before writing a result file",
          started_at: iso(NOW - 5 * MINUTE),
          ended_at: iso(NOW - MINUTE),
        }),
      },
    },
    agents: [agent("a1", "running", "hei5enbug-agent-setup:worker", "review the band layout at narrow widths")],
    roles: [{ agentId: "a1", model: "claude-sonnet-5-5", effort: "high", time: NOW }],
  });
  await $.session.start(START);
  await $.command.run({ command: "work-board", args: "" });
  await clock.advance(TICK);
  await $.turn.start({ turnId: "sub-1", text: "", agentId: "a1" });

  // when
  const wide = await band($, 80);
  const narrow = await band($, 52);

  // then
  const rows = (found) => found.slice(2, -1).map((item) => item.text);
  expect(rows(wide)).toEqual([
    "codex worker  gpt-6.2-sol high  ● running  12m02s  Implement package…  Ran the…",
    "agent worker  claude-sonnet-5-5 high  ● running  0s  review the band layout at…",
    "codex reviewer  gpt-6.1-terra high  ✗ exit 2  4m00s  상태 띠의…  runner exited…",
  ]);
  expect(rows(narrow)).toEqual([
    "codex worker  ● running  12m02s  Implement…  Ran…",
    "agent worker  ● running  0s  review the band layout…",
    "codex reviewer  ✗ exit 2  4m00s  상태 띠의…  runner…",
  ]);
  expect(rows(wide).every((text) => displayWidth(text) <= 80)).toBe(true);
  expect(rows(narrow).every((text) => displayWidth(text) <= 52)).toBe(true);
  expect([...wide, ...narrow].filter((item) => item.text !== "engine band" && item.props.wrap !== "truncate-end")).toEqual([]);
});

test("/work-board를 거듭 실행하면 띠가 접힘, 펼침, 숨김, 다시 접힘으로 바뀌고 명령은 대화에 글을 남기지 않으며 창을 열지 않는다", async ($, on) => {
  // given
  const { clock, toasts, opens } = bandWorld(on, { files: { "job-a.json": { mtimeMs: NOW, body: status() } } });
  await $.session.start(START);
  await clock.advance(TICK);
  const collapsed = await lines($);

  // when
  const answers = [];
  const views = [];
  for (let step = 0; step < 3; step += 1) {
    answers.push(await $.command.run({ command: "work-board", args: "" }));
    views.push(await lines($));
  }

  // then
  expect(collapsed).toEqual(["● 1 running", "engine band"]);
  expect(views).toEqual([
    ["● 1 running", "codex worker  gpt-6.2-sol high  ● running  12m02s  docs-a: #137  2 of 3 commits", "engine band"],
    ["engine band"],
    ["● 1 running", "engine band"],
  ]);
  expect(answers.map((answer) => answer.text)).toEqual([undefined, undefined, undefined]);
  expect(toasts).toEqual(["Work board: expanded", "Work board: hidden", "Work board: collapsed"]);
  expect(opens).toEqual([]);
});

test("숨긴 띠는 실행 중인 작업만 있으면 아무것도 그리지 않고 새로 실패한 작업이 생기면 실패 수 한 줄만 그린다", async ($, on) => {
  // given
  const { clock, files } = bandWorld(on, { files: { "job-a.json": { mtimeMs: NOW, body: status() } } });
  await $.session.start(START);
  await $.command.run({ command: "work-board", args: "" });
  await $.command.run({ command: "work-board", args: "" });
  await clock.advance(TICK);
  const running = await band($);

  // when
  files.set("job-a.json", { mtimeMs: NOW + 3 * SECOND, body: status({ state: "failed", exit: 1, error: "codex exited", ended_at: iso(NOW + 3 * SECOND) }) });
  await clock.advance(TICK);
  const failed = await band($);

  // then
  expect(running.map((item) => item.text)).toEqual(["engine band"]);
  expect(failed.map((item) => [item.text, item.props.color])).toEqual([["✗ 1 failed", "error"], ["engine band", undefined]]);
});

test("타이머가 한 번 더 돌고 띠를 두 번 다시 그려도 바뀌지 않은 상태 파일은 한 번씩만 읽는다", async ($, on) => {
  // given
  const { clock, reads } = bandWorld(on, {
    files: {
      "job-a.json": { mtimeMs: NOW, body: status() },
      "job-b.json": { mtimeMs: NOW, body: status({ job_id: "job-b", state: "done", exit: 0, ended_at: iso(NOW) }) },
    },
  });
  await $.session.start(START);
  await clock.advance(TICK);

  // when
  await clock.advance(TICK);
  await band($);
  await band($);

  // then
  expect([...reads].sort()).toEqual(["job-a.json", "job-b.json"]);
});

test("수정 시각이 바뀐 상태 파일만 다시 읽어 새 마지막 줄을 그린다", async ($, on) => {
  // given
  const { clock, reads, files } = bandWorld(on, {
    files: {
      "job-a.json": { mtimeMs: NOW, body: status() },
      "job-b.json": { mtimeMs: NOW, body: status({ job_id: "job-b", purpose: "docs-b: #138", started_at: iso(NOW - MINUTE), last_line: "1 of 3 commits" }) },
    },
  });
  await $.session.start(START);
  await $.command.run({ command: "work-board", args: "" });
  await clock.advance(TICK);

  // when
  files.set("job-b.json", { mtimeMs: NOW + 3 * SECOND, body: status({ job_id: "job-b", purpose: "docs-b: #138", started_at: iso(NOW - MINUTE), last_line: "3 of 3 commits" }) });
  await clock.advance(TICK);

  // then
  expect([...reads].sort()).toEqual(["job-a.json", "job-b.json", "job-b.json"]);
  expect(await lines($)).toContain("codex worker  gpt-6.2-sol high  ● running  1m04s  docs-b: #138  3 of 3 commits");
});

test("띠와 /work-board는 모델을 부르지 않고 대화에 글이나 문맥을 더하지 않으며 Bash 결과를 바꾸지 않는다", ISOLATED, async ($, on) => {
  // given
  const { clock, models, submitted } = bandWorld(on, {
    files: { "job-bad.json": { mtimeMs: NOW, body: status({ job_id: "job-bad", state: "failed", exit: 1, ended_at: iso(NOW) }) } },
    bash: async (_e, mockClock) => {
      await mockClock.sleep(6 * SECOND);
      return BASH_RESULT;
    },
  });
  await $.session.start(START);
  await clock.advance(TICK);

  // when
  const call = $.tool.call(bash("npm test", "Run the test suite", "toolu_demo1"));
  await clock.advance(6 * SECOND);
  const result = await call;
  const cycled = await $.command.run({ command: "work-board", args: "" });
  await band($);
  const cleared = await $.command.run({ command: "work-board", args: "clear" });
  await $.prompt.submit({ text: "next step" });

  // then
  expect(models).toEqual([]);
  expect(result).toEqual(BASH_RESULT);
  expect([cycled.text, cleared.text]).toEqual([undefined, undefined]);
  expect(submitted.map((e) => e.context)).toEqual([undefined]);
});

test("동시에 실행 중, 시작됨, 완료, 실패한 작업이 있으면 접힌 띠는 상태별 수를 한 줄에 상태 색으로 보인다", { options: { secret_redaction: false } }, async ($, on) => {
  // given
  const { clock } = bandWorld(on, {
    files: {
      "job-run.json": { mtimeMs: NOW, body: status({ job_id: "job-run" }) },
      "job-done.json": { mtimeMs: NOW, body: status({ job_id: "job-done", state: "done", exit: 0, ended_at: iso(NOW - 10 * SECOND) }) },
      "job-fail.json": { mtimeMs: NOW, body: status({ job_id: "job-fail", state: "failed", exit: 1, ended_at: iso(NOW) }) },
    },
    agents: [agent("a1", "running", "hei5enbug-agent-setup:scout", "find the status writer")],
  });
  await $.session.start(START);
  await $.tool.call(bash("npm run dev", "Start the dev server", "toolu_demo2", { run_in_background: true }));
  await clock.advance(TICK);

  // when
  const found = await band($);

  // then
  expect(found.map((item) => [item.text, item.props.color])).toEqual([
    ["● 2 running", "suggestion"],
    ["  ▸ 1 started", "subtle"],
    ["  ✓ 1 done", "success"],
    ["  ✗ 1 failed", "error"],
    ["engine band", undefined],
  ]);
});

test("Bash 호출은 5초가 지나야 실행 중 줄로 보이고 끝날 때 isError가 있으면 실패로 남는다", { options: { secret_redaction: false } }, async ($, on) => {
  // given
  const { clock } = bandWorld(on, {
    bash: async (_e, mockClock) => {
      await mockClock.sleep(8 * SECOND);
      return { ...BASH_RESULT, isError: true };
    },
  });
  await $.session.start(START);
  await $.command.run({ command: "work-board", args: "" });
  const call = $.tool.call(bash("npm test", "Run the slow test suite", "toolu_demo3"));
  await clock.advance(2 * TICK);
  const early = await lines($);
  await clock.advance(TICK);
  const running = await lines($);

  // when
  await clock.advance(TICK);
  await call;
  const ended = await lines($);

  // then
  expect(early).toEqual(["engine band"]);
  expect(running).toEqual(["● 1 running", "bash  ● running  6s  Run the slow test suite", "engine band"]);
  expect(ended).toEqual(["✗ 1 failed", "bash  ✗ failed  8s  Run the slow test suite", "engine band"]);
});

test("5초 안에 끝난 Bash 호출은 띠에 나오지 않는다", { options: { secret_redaction: false } }, async ($, on) => {
  // given
  const { clock } = bandWorld(on, {
    bash: async (_e, mockClock) => {
      await mockClock.sleep(SECOND);
      return BASH_RESULT;
    },
  });
  await $.session.start(START);
  await $.command.run({ command: "work-board", args: "" });

  // when
  const call = $.tool.call(bash("git status", "Show working tree status", "toolu_demo4"));
  await clock.advance(SECOND);
  await call;
  await clock.advance(TICK);

  // then
  expect(await lines($)).toEqual(["engine band"]);
});

test("백그라운드 Bash 호출은 시작됨으로만 보이고 60초 뒤 띠에서 빠진다", { options: { secret_redaction: false } }, async ($, on) => {
  // given
  const { clock } = bandWorld(on);
  await $.session.start(START);
  await $.command.run({ command: "work-board", args: "" });
  await $.tool.call(bash("npm run dev", "Start the dev server", "toolu_demo5", { run_in_background: true }));
  const started = await lines($);

  // when
  await clock.advance(31 * TICK);

  // then
  expect(started).toEqual(["▸ 1 started", "bash  ▸ started  Start the dev server", "engine band"]);
  expect(await lines($)).toEqual(["engine band"]);
});

test("pid가 사라진 실행 중 상태 파일은 process ended 오류의 실패로 보인다", async ($, on) => {
  // given
  const { clock, kills } = bandWorld(on, { files: { "job-a.json": { mtimeMs: NOW - 30 * SECOND, body: status() } }, gone: [4242] });
  await $.session.start(START);
  await $.command.run({ command: "work-board", args: "" });

  // when
  await clock.advance(TICK);

  // then
  expect(kills).toEqual(["4242"]);
  expect(await lines($)).toEqual(["✗ 1 failed", "codex worker  gpt-6.2-sol high  ✗ failed  12m02s  docs-a: #137  process ended", "engine band"]);
});

test("역할 고정 기록이 없는 하위 에이전트는 마지막 턴이 답한 모델을 보인다", async ($, on) => {
  // given
  const { clock } = bandWorld(on, { agents: [agent("a9", "completed", "other-plugin:helper", "summarize the log")] });
  await $.session.start(START);
  await $.command.run({ command: "work-board", args: "" });
  await $.turn.start({ turnId: "sub-9", text: "", agentId: "a9" });
  await clock.advance(TICK);

  // when
  await $.turn.complete({
    turnId: "sub-9",
    agentId: "a9",
    answer: "",
    durationMs: TICK,
    isAborted: false,
    reason: "answer",
    usage: { input_tokens: 1, output_tokens: 1, cache_read_input_tokens: 0, cache_creation_input_tokens: 0, model: "claude-haiku-5-5" },
  });

  // then
  expect(await lines($)).toEqual(["✓ 1 done", "agent helper  claude-haiku-5-5  ✓ done  2s  summarize the log", "engine band"]);
});
