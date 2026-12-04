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
  language?: string;
  answer?: string;
  bash?: (e: any, clock: any) => any;
};

function bandWorld(on, world: World = {}) {
  let sessionId = SESSION;
  const files = new Map(Object.entries(world.files ?? {}));
  const reads: string[] = [];
  const kills: string[] = [];
  const toasts: string[] = [];
  const opens: unknown[] = [];
  const models: string[] = [];
  const submitted: any[] = [];
  const questions: any[] = [];
  const saved = new Map<string, unknown>(Object.entries(world.stored ?? {}));
  if (world.roles !== undefined) saved.set("roles", { [SESSION]: world.roles });
  const clock = mock.clock(on, { now: NOW });
  mock.env(on, { HOME: "/home/test", XDG_STATE_HOME: "/tmp/work/state" });
  on("session.id", () => ({ value: sessionId }));
  on("settings.read", () => ({ value: { language: world.language ?? "English" } }));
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
  on("tool.call", async (_$, e) => {
    if (e.tool === "AskUserQuestion") {
      questions.push(e.questions[0]);
    return { result: { questions: e.questions, answers: { [e.questions[0].question]: world.answer ?? "Expanded" } } };
    }
    return world.bash === undefined ? BASH_RESULT : world.bash(e, clock);
  });
  on("ui.render", () => ({ type: "Text", props: {}, children: ["engine band"] }));
  return { files, reads, kills, toasts, opens, models, submitted, saved, clock, questions, setSession: (id: string) => { sessionId = id; } };
}

function mountBand($, bodyColumns = 80) {
  return $.ui.mount({ ...BAND, props: { ...BAND.props, bodyColumns }, surface: "terminal" });
}

async function band($, bodyColumns = 80, maxRows = BAND.props.maxRows) {
  const ui = await $.ui.mount({ ...BAND, props: { ...BAND.props, bodyColumns, maxRows }, surface: "terminal" });
  const tree = await ui.drawn();
  await ui.unmount();
  const keyed = (node, key) => typeof node === "string" ? undefined : node.props?.key === key
    ? node : node.children?.map((child) => keyed(child, key)).find(Boolean);
  const frame = keyed(tree, "board-frame");
  return { frame, header: keyed(tree, "board-header"), rows: frame?.children ?? [], footer: keyed(tree, "board-footer") };
}

function elementText(node) {
  if (typeof node === "string") return node;
  if (node.type === "Button") return node.props.label;
  return (node.children ?? []).map(elementText).join("");
}

function headerParts(view) {
  return (view.header?.children ?? []).filter((part) => part.type === "Text" && elementText(part).trim());
}

function asciiFrame(view) {
  const width = view.frame.props.width;
  const label = view.header.children.find((child) => child.type === "Button").props.label;
  const header = `- [ ${label} ] ${headerParts(view).map(elementText).join("").trim()} `;
  const footer = view.footer ? elementText(view.footer) : "";
  return [
    `+${header}${"-".repeat(width - 2 - displayWidth(header))}+`,
    ...view.rows.map((row) => {
      const line = elementText(row);
      return `| ${line}${" ".repeat(width - 4 - displayWidth(line))} |`;
    }),
    `+${"-".repeat(width - 3 - displayWidth(footer))}${footer}-+`,
  ].join("\n");
}

async function lines($, bodyColumns = 80) {
  const view = await band($, bodyColumns);
  return [...headerParts(view), ...view.rows].map(elementText).concat("engine band");
}

function agent(id: string, status: string, type: string, description: string) {
  return { id, status, type, description };
}

function bash(command: string, description: string, toolUseId: string, extra: Record<string, unknown> = {}) {
  return { tool: "Bash", command, description, tool_use_id: toolUseId, ...extra };
}

async function startExpanded($) {
  await $.session.start(START);
  await $.command.run({ command: "work-board", args: "" });
}

test("러너와 하위 에이전트가 실행 중이면 기본으로 작업 수만 보이고 펼치면 둥근 테두리에 두 작업이 보인다", async ($, on) => {
  // given
  const { clock } = bandWorld(on, {
    files: { "job-a.json": { mtimeMs: NOW - 30 * SECOND, body: status() } },
    agents: [agent("a1", "running", "hei5enbug-agent-setup:worker", "review band rows")],
    roles: [{ agentId: "a1", agent: "hei5enbug-agent-setup:worker", model: "claude-sonnet-5-5", effort: "high", time: NOW }],
  });
  await $.session.start(START);
  await $.turn.start({ turnId: "sub-1", text: "", agentId: "a1" });
  await clock.advance(TICK);
  const collapsed = await band($, 96);
  // when
  await $.command.run({ command: "work-board", args: "" });
  const expanded = await band($, 96);

  // then
  expect(collapsed.frame).toBeUndefined();
  expect(headerParts(collapsed).map(elementText)).toEqual(["● 2 running"]);
  expect(expanded.frame?.props).toMatchObject({ borderStyle: "round", borderColor: "planMode" });
  expect(expanded.header.props).toMatchObject({ position: "absolute", top: 0 });
  expect(headerParts(expanded).map((item) => [elementText(item), item.props.color])).toEqual([["● 2 running", "planMode"]]);
  expect(expanded.rows.map(elementText)).toEqual([
    "●  codex worker  sol 6.2 · high  12m02s  docs-a: #137  2 of 3 commits",
    "●  agent worker  sonnet 5.5 · high  2s  review band rows",
  ]);
  expect(expanded.rows[0].children[1].props.color).toBe("autoAccept");
  expect(expanded.rows[0].children[4].props.dimColor).toBe(true);
  expect(expanded.rows[0].children.at(-1).props.dimColor).toBe(true);
  expect(expanded.rows[1].children[1].props.color).toBe("claude");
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
  await startExpanded($);
  await clock.advance(TICK);
  const before = await band($, 96);

  // when
  await clock.advance(60 * SECOND);
  const after = await band($, 96);

  // then
  expect(before.frame?.props.borderColor).toBe("error");
  expect(before.rows.map((row) => row.props.key)).toEqual(["file:job-bad", "file:job-ok"]);
  expect(before.rows[0].children[0].props.color).toBe("error");
  expect(before.rows[0].children[3].props.color).toBe("error");
  expect(before.rows[1].children[0].props).toMatchObject({ color: "success", dimColor: true });
  expect(after.rows.map((row) => row.props.key)).toEqual(["file:job-bad"]);
  expect(elementText(after.rows[0])).toContain("codex exited");
});

test("러너와 e2e 상태 파일의 실패는 메인 턴을 시작하고 10초 뒤에 사라진다", async ($, on) => {
  // given
  const failed = (id, kind) => ({
    mtimeMs: NOW + SECOND,
    body: status({ job_id: id, kind, purpose: id, state: "failed", exit: 1, ended_at: iso(NOW + SECOND) }),
  });
  const { clock, files } = bandWorld(on);
  await startExpanded($);
  await clock.advance(SECOND);
  files.set("runner.json", failed("runner", "codex_run"));
  files.set("campaign.json", failed("campaign", "e2e_campaign"));
  await clock.advance(119 * SECOND);
  const waiting = await band($);

  // when
  await $.turn.start({ turnId: "read-background-failures", text: "" });
  await clock.advance(9 * SECOND);
  const beforeExpiry = await band($);
  await clock.advance(2 * SECOND);
  const expired = await band($);

  // then
  expect(waiting.rows.map((row) => row.props.key)).toEqual(["file:campaign", "file:runner"]);
  expect(waiting.rows.every((row) => elementText(row).includes("exit 1"))).toBe(true);
  expect(beforeExpiry.rows.map((row) => row.props.key)).toEqual(["file:campaign", "file:runner"]);
  expect(expired.rows).toEqual([]);
});

test("종료 시각이 없는 실패는 띠가 그 실패를 처음 본 뒤의 메인 턴부터 10초 동안 보인다", async ($, on) => {
  // given
  const { clock, files } = bandWorld(on);
  await startExpanded($);
  await $.turn.start({ turnId: "before-discovery", text: "" });
  files.set("failed.json", { mtimeMs: NOW, body: status({ state: "failed", exit: 1 }) });
  await clock.advance(TICK);
  await clock.advance(11 * SECOND);
  const waiting = await band($);

  // when
  await $.turn.start({ turnId: "after-discovery", text: "" });
  await clock.advance(11 * SECOND);
  const expired = await band($);

  // then
  expect(waiting.rows.map((row) => row.props.key)).toEqual(["file:job-a"]);
  expect(expired.rows).toEqual([]);
});

for (const [kind, command] of [
  ["codex_run", "python3 scripts/role_runner.py scout --assignment assignment.md --result result.md"],
  ["e2e_campaign", "python3 evals/e2e/harness/cli.py run --campaign demo"],
]) {
  test(`${kind} 실패는 그 프로세스를 시작한 메인 Bash 호출이 반환되고 10초 뒤에 사라진다`, ISOLATED, async ($, on) => {
    // given
    const owner = "toolu_owner";
    const seenCommands = new Map();
    const { clock, files } = bandWorld(on, { bash: async (e, fake) => {
      seenCommands.set(e.tool_use_id, e.command);
      await fake.sleep((e.tool_use_id === owner ? 42 : 22) * SECOND);
      return BASH_RESULT;
    } });
    await startExpanded($);
    const call = $.tool.call(bash(command, "Run the owner job", owner));
    const overlap = $.tool.call(bash(command, "Run the overlapping job", "toolu_overlap"));
    await clock.advance(2 * SECOND);
    files.set("failed.json", { mtimeMs: NOW + 2 * SECOND, body: status({
      job_id: "linked", kind, purpose: "linked", caller_tool_use_id: owner, state: "failed", exit: 1,
      started_at: iso(NOW + SECOND), ended_at: iso(NOW + 2 * SECOND),
    }) });
    await clock.advance(20 * SECOND);
    await overlap;
    await clock.advance(10 * SECOND);
    await $.turn.start({ turnId: "main-between-returns", text: "" });
    await clock.advance(10 * SECOND);
    await call;

    // when
    await clock.advance(5 * SECOND);
    const beforeExpiry = await band($);
    await clock.advance(6 * SECOND);
    const expired = await band($);

    // then
    expect(beforeExpiry.rows.map((row) => row.props.key)).toContain("file:linked");
    expect(expired.rows.map((row) => row.props.key)).not.toContain("file:linked");
    expect(seenCommands.get(owner)).toContain("HEI5ENBUG_WORK_BOARD_CALL=toolu_owner");
    expect(seenCommands.get("toolu_overlap")).toContain("HEI5ENBUG_WORK_BOARD_CALL=toolu_overlap");
  });
}

test("/work-board clear는 실패한 작업을 띠에서 빼고 그 id를 세션별로 $.store에 남긴다", async ($, on) => {
  // given
  const { clock, saved, toasts } = bandWorld(on, {
    files: { "job-bad.json": { mtimeMs: NOW, body: status({ job_id: "job-bad", state: "failed", exit: 1, error: "codex exited", ended_at: iso(NOW) }) } },
  });
  await startExpanded($);
  await clock.advance(TICK);
  const before = await lines($);

  // when
  const answer = await $.command.run({ command: "work-board", args: "clear" });

  // then
  expect(before[0]).toBe("✗ 1 failed");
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
  await startExpanded($);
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
  await startExpanded($);

  // when
  await clock.advance(TICK);

  // then
  expect(await lines($)).toEqual(["engine band"]);
});

test("띠가 좁아지면 모델을 그대로 표시하고 목적과 마지막 줄부터 줄인다", async ($, on) => {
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
  await startExpanded($);
  await clock.advance(TICK);
  await $.turn.start({ turnId: "sub-1", text: "", agentId: "a1" });

  // when
  const wide = await band($, 80);
  const narrow = await band($, 52);

  // then
  const wideRows = wide.rows.map(elementText);
  const narrowRows = narrow.rows.map(elementText);
  expect(narrowRows).toHaveLength(3);
  expect(narrowRows[0]).toContain("terra 6.1 · high");
  expect(narrowRows[1]).toContain("sol 6.2 · high");
  expect(narrowRows[2]).toContain("sonnet 5.5 · high");
  expect(wideRows[1]).toContain("Implement package");
  expect(narrowRows[1]).not.toContain("Implement package");
  expect(narrowRows.every((text) => displayWidth(text) <= 48)).toBe(true);
});

test("폭을 넘는 모델 이름은 단어를 자르지 않고 빼며 다른 작업 줄은 그대로 보인다", async ($, on) => {
  // given
  const longModel = "demo-".repeat(20) + "worker";
  const { clock } = bandWorld(on, { files: {
    "long.json": { mtimeMs: NOW, body: status({ job_id: "long", model: longModel, purpose: "Check the longest model name" }) },
    "short.json": { mtimeMs: NOW, body: status({ job_id: "short", purpose: "Check the other row" }) },
  } });
  await startExpanded($);
  await clock.advance(TICK);

  // when
  const view = await band($, 52);

  // then
  expect(view.rows.map((row) => row.props.key)).toEqual(["file:long", "file:short"]);
  expect(elementText(view.rows[0])).not.toContain("demo-");
  expect(elementText(view.rows[1])).toContain("sol 6.2 · high");
});

test("/work-board는 펼침, 숨김, 접힘 순서로 돌고 새 세션은 접힌 상태로 시작한다", async ($, on) => {
  // given
  const { clock, questions, saved, setSession } = bandWorld(on, { files: { "job-a.json": { mtimeMs: NOW, body: status() } } });
  await $.session.start(START);
  await clock.advance(TICK);

  // when
  const views = [];
  for (let index = 0; index < 4; index += 1) {
    await $.command.run({ command: "work-board", args: "" });
    views.push(await band($));
  }
  await $.session.start(START);
  const sameSession = await band($);
  setSession("demo-next-session");
  await $.session.start(START);
  const nextSession = await band($);

  // then
  expect(views.map((view) => view.header === undefined ? null : elementText(view.header).trim())).toEqual([
    "▾ Expanded ● 1 running", null, "▸ Collapsed ● 1 running", "▾ Expanded ● 1 running",
  ]);
  expect(sameSession.frame).toBeDefined();
  expect(nextSession.frame).toBeUndefined();
  expect(elementText(nextSession.header)).toBe("▸ Collapsed ● 1 running");
  expect(questions).toEqual([]);
  expect(saved.has("boardMode")).toBe(false);
});

test("작업 수 앞 버튼을 누르면 띠가 접히고 다시 누르면 펼쳐진다", async ($, on) => {
  // given
  const { clock } = bandWorld(on, {
    language: "Korean", answer: "펼침", files: { "job-a.json": { mtimeMs: NOW, body: status() } },
  });
  await startExpanded($);
  await clock.advance(TICK);
  const ui = await mountBand($);
  const before = await ui.find({ key: "board-toggle" });

  // when
  await ui.press({ key: "board-toggle" });
  const closed = await ui.find({ key: "board-toggle" });
  const hiddenFrame = await ui.find({ key: "board-frame" });
  await ui.press({ key: "board-toggle" });
  const reopened = await ui.find({ key: "board-frame" });

  // then
  expect(before?.props).toMatchObject({ label: "▾ 펼침", hotkey: "w", autoFocus: true });
  expect(before?.props.plain).toBeUndefined();
  expect(closed?.props.label).toBe("▸ 접힘");
  expect(closed?.props.plain).toBeUndefined();
  expect(hiddenFrame).toBeUndefined();
  expect(reopened).toBeDefined();
});

test("다른 세션이 저장한 상태와 관계없이 표시된 펼침 버튼을 누르면 접힌다", async ($, on) => {
  // given
  const { clock, saved } = bandWorld(on, { files: { "job-a.json": { mtimeMs: NOW, body: status() } } });
  await startExpanded($);
  await clock.advance(TICK);
  const ui = await mountBand($);
  const before = await ui.find({ key: "board-toggle" });
  saved.set("boardMode", "collapsed");

  // when
  await ui.press({ key: "board-toggle" });

  // then
  expect(before?.props.label).toBe("▾ Expanded");
  expect((await ui.find({ key: "board-toggle" }))?.props.label).toBe("▸ Collapsed");
  expect(await ui.find({ key: "board-frame" })).toBeUndefined();
});

test("숨긴 상태에서는 실패 수만 한 줄에 표시되고 메인 턴 시작 10초 뒤에 사라진다", async ($, on) => {
  // given
  const { clock, files } = bandWorld(on, { answer: "Hidden", files: { "job-a.json": { mtimeMs: NOW, body: status() } } });
  await $.session.start(START);
  await $.command.run({ command: "work-board", args: "" });
  await $.command.run({ command: "work-board", args: "" });
  await clock.advance(TICK);
  const running = await lines($);

  // when
  files.set("job-a.json", { mtimeMs: NOW + 3 * SECOND, body: status({ state: "failed", exit: 1, error: "codex exited", ended_at: iso(NOW + 3 * SECOND) }) });
  await clock.advance(TICK);
  const failed = await band($);
  await $.turn.start({ turnId: "main-2", text: "" });
  await clock.advance(9 * SECOND);
  const beforeExpiry = await lines($);
  await clock.advance(2 * SECOND);
  const expired = await lines($);

  // then
  expect(running).toEqual(["engine band"]);
  expect(headerParts(failed).map((item) => [elementText(item), item.props.color])).toEqual([["✗ 1 failed", "error"]]);
  expect(failed.frame).toBeUndefined();
  expect(beforeExpiry[0]).toBe("✗ 1 failed");
  expect(expired).toEqual(["engine band"]);
});

test("타이머가 한 번 더 돌고 띠를 두 번 다시 그려도 바뀌지 않은 상태 파일은 한 번씩만 읽는다", async ($, on) => {
  // given
  const { clock, reads } = bandWorld(on, {
    files: {
      "job-a.json": { mtimeMs: NOW, body: status() },
      "job-b.json": { mtimeMs: NOW, body: status({ job_id: "job-b", state: "done", exit: 0, ended_at: iso(NOW) }) },
    },
  });
  await startExpanded($);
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
  await startExpanded($);
  await clock.advance(TICK);

  // when
  files.set("job-b.json", { mtimeMs: NOW + 3 * SECOND, body: status({ job_id: "job-b", purpose: "docs-b: #138", started_at: iso(NOW - MINUTE), last_line: "3 of 3 commits" }) });
  await clock.advance(TICK);

  // then
  expect([...reads].sort()).toEqual(["job-a.json", "job-b.json", "job-b.json"]);
  expect(await lines($)).toContain("●  codex worker  sol 6.2 · high  1m04s  docs-b: #138  3 of 3 commits");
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
  await startExpanded($);
  await clock.advance(TICK);

  // when
  const call = $.tool.call(bash("npm test", "Run the test suite", "toolu_demo1"));
  await clock.advance(6 * SECOND);
  const result = await call;
  const selected = await $.command.run({ command: "work-board", args: "" });
  await band($);
  const cleared = await $.command.run({ command: "work-board", args: "clear" });
  await $.prompt.submit({ text: "next step" });

  // then
  expect(models).toEqual([]);
  expect(result).toEqual(BASH_RESULT);
  expect([selected.text, cleared.text]).toEqual([undefined, undefined]);
  expect(submitted.map((e) => e.context)).toEqual([undefined]);
});

test("작업이 실패, 실행 중, 대기 중, 완료 순서로 나오고 상태, 종류, 진행률이 표시된다", { options: { secret_redaction: false } }, async ($, on) => {
  // given
  const { clock } = bandWorld(on, {
    files: {
      "job-run.json": { mtimeMs: NOW, body: status({ job_id: "job-run", purpose: "run checks" }) },
      "job-done.json": { mtimeMs: NOW, body: status({ job_id: "job-done", purpose: "read inputs", state: "done", exit: 0, ended_at: iso(NOW - 10 * SECOND) }) },
      "job-queue.json": { mtimeMs: NOW, body: status({ job_id: "job-queue", purpose: "wait for slot", state: "queued", retry_count: 2, exit: 5, ended_at: iso(NOW) }) },
      "job-fail.json": { mtimeMs: NOW, body: status({ job_id: "job-fail", purpose: "write report", state: "failed", exit: 1, ended_at: iso(NOW) }) },
      "job-e2e.json": { mtimeMs: NOW, body: status({ job_id: "job-e2e", kind: "e2e_campaign", role: "demo", model: "claude-fable-5-2", purpose: "check both hosts", progress: { done: 2, total: 4 } }) },
    },
    agents: [agent("a1", "running", "hei5enbug-agent-setup:scout", "find the status writer")],
  });
  await startExpanded($);
  await $.turn.start({ turnId: "sub-1", text: "", agentId: "a1" });
  await $.tool.call(bash("npm run dev", "Start the dev server", "toolu_demo2", { run_in_background: true }));
  await clock.advance(TICK);

  // when
  const found = await band($);

  // then
  expect(headerParts(found).map((item) => [elementText(item), item.props.color])).toEqual([
    ["✗ 1 failed", "error"], ["  ● 3 running", "planMode"], ["  ◌ 1 queued", "warning"], ["  ✓ 1 done", "success"], ["  ▸ 1 started", "subtle"],
  ]);
  expect(found.rows.map((row) => row.props.key)).toEqual(["file:job-fail", "file:job-e2e", "file:job-run", "agent:a1", "file:job-queue", "file:job-done", "bash:toolu_demo2"]);
  expect(found.rows[1].children[1].props.color).toBe("ide");
  expect(elementText(found.rows[1])).toContain("▕████░░░░▏ 2/4");
  expect(elementText(found.rows[4])).toContain("◌  codex");
  expect(elementText(found.rows[4])).toContain("retry 2");
  expect(found.rows[6].children[1].props.color).toBe("subtle");
});

test("한국어 설정에서 작업 상태별 수를 한국어로 표시하고 상태만 반복하는 마지막 줄은 생략한다", async ($, on) => {
  // given
  const make = (id, state, lastLine, exit = null) => ({
    mtimeMs: NOW,
    body: status({ job_id: id, role: "", model: "", effort: "", purpose: id, state, last_line: lastLine, exit, ended_at: iso(NOW) }),
  });
  const { clock } = bandWorld(on, { language: "Korean", answer: "펼침", gone: [4243], files: {
    "failure.json": make("failure", "failed", "exit 1", 1),
    "running-a.json": make("running-a", "running", "running"),
    "running-b.json": make("running-b", "running", "useful detail"),
    "queued.json": { mtimeMs: NOW, body: status({ job_id: "queued", role: "", model: "", effort: "", purpose: "queued", state: "queued", last_line: "queued", retry_count: 2, ended_at: iso(NOW) }) },
    "done.json": make("done", "done", "done", 0),
    "ended.json": { mtimeMs: NOW - 30 * SECOND, body: status({ job_id: "ended", pid: 4243, role: "", model: "", effort: "", purpose: "ended", last_line: "" }) },
  } });
  await startExpanded($);
  await $.tool.call(bash("npm run dev", "Start the dev server", "toolu_demo6", { run_in_background: true }));
  await clock.advance(TICK);

  // when
  const view = await band($, 140);

  // then
  expect(headerParts(view).map(elementText)).toEqual(["✗ 1 실패", "  ● 2 실행", "  ◌ 1 대기", "  ✓ 1 완료", "  – 1 끝남", "  ▸ 1 시작됨"]);
  expect(view.rows.map(elementText)).toEqual([
    "✗ exit 1  codex  12m00s  failure  [지우기]",
    "●  codex  12m02s  running-a",
    "●  codex  12m02s  running-b  useful detail",
    "◌  codex  12m00s  재시도 2  queued",
    "✓  codex  12m00s  done",
    "– 끝남(기록 없음)  codex  12m02s  ended",
    "▸ 시작됨  bash  Start the dev server",
  ]);
});

test("종료 코드가 없는 실패는 실패 문구 대신 오류 내용을 한 번 표시한다", async ($, on) => {
  // given
  const { clock } = bandWorld(on, { files: {
    "failure.json": { mtimeMs: NOW, body: status({ state: "failed", exit: null, error: "connection lost", ended_at: iso(NOW) }) },
    "repeat.json": { mtimeMs: NOW, body: status({ job_id: "repeat", purpose: "inspect logs", state: "failed", exit: null, last_line: "failed", ended_at: iso(NOW) }) },
  } });
  await startExpanded($);
  await clock.advance(TICK);

  // when
  const view = await band($, 96);

  // then
  expect(view.rows.map(elementText)).toEqual([
    "✗  codex worker  sol 6.2 · high  12m00s  docs-a: #137  connection lost  [Dismiss]",
    "✗  codex worker  sol 6.2 · high  12m00s  inspect logs  [Dismiss]",
  ]);
});

test("Bash 호출은 5초가 지나야 실행 중 줄로 보이고 isError를 반환하면 실패 줄이 10초 동안 보인다", { options: { secret_redaction: false } }, async ($, on) => {
  // given
  const { clock } = bandWorld(on, {
    bash: async (_e, mockClock) => {
      await mockClock.sleep(8 * SECOND);
      return { ...BASH_RESULT, isError: true };
    },
  });
  await startExpanded($);
  const call = $.tool.call(bash("npm test", "Run the slow test suite", "toolu_demo3"));
  await clock.advance(2 * TICK);
  const early = await lines($);
  await clock.advance(TICK);
  const running = await lines($);

  // when
  await clock.advance(TICK);
  await call;
  const ended = await lines($);
  await clock.advance(9 * SECOND);
  const beforeExpiry = await lines($);
  await clock.advance(2 * SECOND);
  const expired = await lines($);

  // then
  expect(early).toEqual(["engine band"]);
  expect(running).toEqual(["● 1 running", "●  bash  6s  Run the slow test suite", "engine band"]);
  expect(ended).toEqual(["✗ 1 failed", "✗  bash  8s  Run the slow test suite  [Dismiss]", "engine band"]);
  expect(beforeExpiry).toEqual(ended);
  expect(expired).toEqual(["engine band"]);
});

test("5초 안에 끝난 Bash 호출은 띠에 나오지 않는다", { options: { secret_redaction: false } }, async ($, on) => {
  // given
  const { clock } = bandWorld(on, {
    bash: async (_e, mockClock) => {
      await mockClock.sleep(SECOND);
      return BASH_RESULT;
    },
  });
  await startExpanded($);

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
  await startExpanded($);
  await $.tool.call(bash("npm run dev", "Start the dev server", "toolu_demo5", { run_in_background: true }));
  const started = await lines($);

  // when
  await clock.advance(31 * TICK);

  // then
  expect(started).toEqual(["▸ 1 started", "▸ started  bash  Start the dev server", "engine band"]);
  expect(await lines($)).toEqual(["engine band"]);
});

test("실행 중이던 프로세스가 사라지면 종료 기록 없이 끝났다고 표시한다", async ($, on) => {
  // given
  const { clock, kills } = bandWorld(on, { files: { "job-a.json": { mtimeMs: NOW - 30 * SECOND, body: status() } }, gone: [4242] });
  await startExpanded($);

  // when
  await clock.advance(TICK);

  // then
  expect(kills).toEqual(["4242"]);
  const found = await lines($);
  expect(found[0]).toBe("– 1 ended");
  expect(found[1]).toContain("– ended without a record");
  expect(found[1]).not.toContain("✗");
});

test("역할 고정 기록이 없는 하위 에이전트는 마지막 턴이 답한 모델을 보인다", async ($, on) => {
  // given
  const { clock } = bandWorld(on, { agents: [agent("a9", "completed", "other-plugin:helper", "summarize the log")] });
  await startExpanded($);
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
  expect(await lines($)).toEqual(["✓ 1 done", "✓  agent helper  haiku 5.5  2s  summarize the log", "engine band"]);
});

test("실패 줄의 지우기 버튼은 그 작업만 지우고 clear는 나머지 실패 줄을 바로 지운다", async ($, on) => {
  // given
  const failed = (id, purpose) => ({ mtimeMs: NOW, body: status({ job_id: id, purpose, state: "failed", exit: 1, ended_at: iso(NOW) }) });
  const { clock, saved } = bandWorld(on, {
    language: "Korean", answer: "펼침",
    files: { "a.json": failed("a", "check read errors"), "b.json": failed("b", "check write errors") },
  });
  await startExpanded($);
  await clock.advance(TICK);
  const ui = await mountBand($);
  const dismiss = await ui.find({ key: "dismiss:file:a" });

  // when
  await ui.press({ key: "dismiss:file:a" });
  const afterPress = await ui.findAll({ type: "Button" });
  const stored = (saved.get("boardDismissed") as any)[SESSION].ids;
  await $.command.run({ command: "work-board", args: "clear" });
  const afterClear = await ui.find({ key: "board-frame" });

  // then
  expect(dismiss?.props.label).toBe("[지우기]");
  expect(afterPress.map((button) => button.props.key)).toEqual(["dismiss:file:b", "board-toggle"]);
  expect(stored).toEqual([`file:a@${NOW}`]);
  expect(afterClear).toBeUndefined();
  expect((saved.get("boardDismissed") as any)[SESSION].ids).toEqual([`file:a@${NOW}`, `file:b@${NOW}`]);
});

test("같은 종류와 역할과 목적 또는 같은 지시 경로로 완료하면 이전 실패가 사라진다", async ($, on) => {
  // given
  const failed = (id, purpose, assignment) => ({
    mtimeMs: NOW, body: status({ job_id: id, purpose, assignment, state: "failed", exit: 1, ended_at: iso(NOW) }),
  });
  const { clock, files } = bandWorld(on, {
    files: {
      "failed-purpose.json": failed("failed-purpose", "check the logs", undefined),
      "failed-path.json": failed("failed-path", "old purpose", "/tmp/work/demo/assignment.md"),
      "unrelated.json": failed("unrelated", "check the fixtures", undefined),
    },
  });
  await startExpanded($);
  await clock.advance(TICK);
  const before = await band($);

  // when
  const done = (id, purpose, assignment) => ({
    mtimeMs: NOW + TICK,
    body: status({ job_id: id, purpose, assignment, state: "done", exit: 0, started_at: iso(NOW), ended_at: iso(NOW + TICK) }),
  });
  files.set("done-purpose.json", done("done-purpose", "check the logs", undefined));
  files.set("done-path.json", done("done-path", "new purpose", "/tmp/work/demo/assignment.md"));
  await clock.advance(TICK);
  const after = await band($);
  await clock.advance(60 * SECOND);
  const expired = await band($);

  // then
  expect(before.rows).toHaveLength(3);
  expect(after.rows.map((row) => row.props.key)).toEqual(["file:unrelated", "file:done-path", "file:done-purpose"]);
  expect(expired.rows.map((row) => row.props.key)).toEqual(["file:unrelated"]);
});

test("펼친 띠는 화면에 들어가는 작업을 모두 표시하고 나머지 수를 아래쪽 테두리에 붙인다", async ($, on) => {
  // given
  const files = Object.fromEntries(Array.from({ length: 9 }, (_, index) => {
    const id = `demo-${index + 1}`;
    return [`${id}.json`, {
      mtimeMs: NOW,
      body: status({ job_id: id, role: "", model: "", effort: "", purpose: id, state: "queued", exit: 5, ended_at: iso(NOW), last_line: "" }),
    }];
  }));
  const { clock } = bandWorld(on, { files, language: "Korean", answer: "펼침" });
  await startExpanded($);
  await clock.advance(TICK);

  // when
  const full = await band($, 40);
  const view = await band($, 40, 10);

  // then
  expect(full.rows).toHaveLength(9);
  expect(full.footer).toBeUndefined();
  expect(view.frame?.props).toMatchObject({ borderColor: "subtle", borderDimColor: true });
  expect(view.rows).toHaveLength(8);
  expect(view.footer?.props).toMatchObject({ position: "absolute", bottom: 0 });
  expect(elementText(view.footer)).toBe(" 외 1개 ");
  expect(asciiFrame(view)).toEqual([
    "+- [ ▾ 펼침 ] ◌ 9 대기 ----------------+",
    "| ◌  codex  12m00s  demo-1             |",
    "| ◌  codex  12m00s  demo-2             |",
    "| ◌  codex  12m00s  demo-3             |",
    "| ◌  codex  12m00s  demo-4             |",
    "| ◌  codex  12m00s  demo-5             |",
    "| ◌  codex  12m00s  demo-6             |",
    "| ◌  codex  12m00s  demo-7             |",
    "| ◌  codex  12m00s  demo-8             |",
    "+----------------------------- 외 1개 -+",
  ].join("\n"));
});

test("알려진 모델은 이름 뒤에 버전을 두고 모르는 모델 ID는 그대로 표시한다", async ($, on) => {
  // given
  const files = Object.fromEntries([
    "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna", "claude-sonnet-5-5",
    "claude-opus-5-5", "claude-haiku-5-5", "claude-fable-5-2", "demo-unchanged-v2",
  ].map((model, index) => [`demo-${index}.json`, {
    mtimeMs: NOW, body: status({ job_id: `demo-${index}`, model, purpose: `purpose ${index}` }),
  }]));
  const { clock } = bandWorld(on, { files });
  await startExpanded($);
  await clock.advance(TICK);

  // when
  const view = await band($);

  // then
  expect(view.rows.map((row) => elementText(row.children[3]).trim())).toEqual([
    "sol 6.2 · high", "terra 6.1 · high", "luna 6 · high", "sonnet 5.5 · high",
    "opus 5.5 · high", "haiku 5.5 · high", "fable 5.2 · high", "demo-unchanged-v2 · high",
  ]);
});
