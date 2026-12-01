"""요청 예산 옵션, 훅 등록, 병렬 실행 지침을 검사한다."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = "request_budget_hook.py"
EVENTS = {"PreToolUse", "PostToolUse", "PostToolUseFailure", "UserPromptSubmit", "SubagentStop", "Stop"}


def registered_events(path: Path) -> dict[str, list[str]]:
    hooks = json.loads(path.read_text(encoding="utf-8"))["hooks"]
    found: dict[str, list[str]] = {}
    for event, groups in hooks.items():
        for group in groups:
            if any(SCRIPT in hook["command"] for hook in group["hooks"]):
                found.setdefault(event, []).append(group.get("matcher", ""))
    return found


class RequestBudgetRegistrationTest(unittest.TestCase):
    def test_옵션_기본값은_커밋한_분포의_기본_한도와_같다(self):
        """request_run_cap 과 request_retry_cap 의 기본값은 config/request-distribution.json 의 값이다."""
        # given
        record = json.loads((REPO_ROOT / "config" / "request-distribution.json").read_text(encoding="utf-8"))
        manifest = json.loads((REPO_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["userConfig"]

        # when
        defaults = (manifest["request_run_cap"]["default"], manifest["request_retry_cap"]["default"])

        # then
        self.assertEqual(defaults, (str(record["run_cap_default"]), str(record["retry_cap_default"])))

    def test_훅은_공용_훅_파일에서_에이전트_도구_이벤트_다섯에_등록된다(self):
        """hooks/hooks.json 은 UserPromptSubmit, SubagentStop, Stop 에 매처 없이, 나머지 셋에는 Agent|Task 매처로 훅을 등록한다."""
        # given / when
        found = registered_events(REPO_ROOT / "hooks" / "hooks.json")

        # then
        self.assertEqual(set(found), EVENTS)
        self.assertEqual(found["PreToolUse"], ["Agent|Task"])
        self.assertEqual(found["UserPromptSubmit"], [""])
        self.assertEqual(found["Stop"], [""])

    def test_공유_지시문은_첫_병렬_시작_전에만_필요하면_묻는다(self):
        """계획한 최대 동시 실행 수가 메모리 권장 수를 넘고 선택이 없을 때 첫 병렬 시작 전에 한 번만 묻는다."""
        # given
        instructions = REPO_ROOT / "instructions"
        common = instructions / "session" / "common.md"
        refs = ("implementation-delegation.md", "claude-agents.md", "codex-agents.md", "fast-mode.md")

        # when
        rules = " ".join(common.read_text(encoding="utf-8").split("## Delegation\n", 1)[1].split("##", 1)[0].split())
        documents = [(instructions / name).read_text(encoding="utf-8") for name in refs]

        # then
        delegation = " ".join(documents[0].split())
        for host in (documents[1], documents[2]):
            entry = " ".join(host.split())
            self.assertIn("Before a request's first parallel launch or running `choose`, read", entry)
            self.assertIn("[parallel runs](implementation-delegation.md#parallel-runs)", entry)
        self.assertIn('Before the first parallel launch, read "Parallel runs" in `$I/implementation-delegation.md`.', rules)
        self.assertIn(
            "Ask once before launch if the planned peak exceeds the memory recommendation and the user gave no choice.",
            rules,
        )
        self.assertIn("Ask once only before that launch if the planned peak exceeds the memory recommendation", delegation)
        self.assertIn("and the user gave no choice", delegation)
        self.assertIn("Ask no parallel question after that launch", documents[0])
        self.assertIn("across compaction and automatic continuations", documents[0])
        self.assertIn("choose --session HOST:SESSION", documents[0])
        for document in documents:
            self.assertIn("session/common.md#delegation", document)
        for path in instructions.rglob("*.md"):
            document = " ".join(path.read_text(encoding="utf-8").split())
            self.assertNotIn("the limit the plugin reports", document)
            self.assertNotIn("denies a launch past it", document)
        self.assertNotIn("nproc", documents[-1])


    def test_공유_지시문은_첫_고부하_셸_명령_전에_원격_연산을_확인하게_한다(self):
        """프롬프트 위치의 권장 수와 관계없이 고부하 셸 명령 전에 각 작업 폴더를 기준으로 메모리를 확인한다."""
        # given
        instructions = REPO_ROOT / "instructions"

        # when
        common = " ".join((instructions / "session" / "common.md").read_text(encoding="utf-8").split())
        remote = " ".join((instructions / "remote-compute.md").read_text(encoding="utf-8").split())

        # then
        self.assertIn("If heavy work may exceed the memory recommendation, read [remote compute](../remote-compute.md).", common)
        self.assertIn("scripts/remote_compute.py check", remote)
        self.assertIn("before the first heavy command or session in the request", remote)
        self.assertIn("one entry per concurrently planned build", remote)
        self.assertIn("`cwd`", remote)


if __name__ == "__main__":
    unittest.main()
