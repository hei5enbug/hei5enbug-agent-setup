"""Model pin checks.

Runtime files name models only by the full IDs in PINS. Repository development refreshes unpinned families
to the newest generally available release. Explicit user selections keep their chosen release; these checks
report every mismatched runtime reference.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
import subprocess
import tomllib
import unittest
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]

REGISTRY = json.loads((REPO_ROOT / "config" / "model-registry.json").read_text(encoding="utf-8"))
PINS = REGISTRY["pins"]

PINS_VERIFIED_ON = "2026-12-22"

MODEL_ID = re.compile(
    r"\b(?P<id>claude-(?P<claude>fable|opus|sonnet|haiku)-\d+(?:-\d+)*"
    r"|gpt-\d+(?:\.\d+)?-(?P<gpt>[a-z]+))\b"
)
DISPLAY_VERSION = re.compile(r"\b(?:Fable|Opus|Sonnet|Haiku) \d|\bGPT-\d")
RUNTIME_LOOKUP = re.compile(
    r"latest production|latest available|newest production|resolved at execution time|resolved for each run",
    re.IGNORECASE,
)
EXCLUDED_DIR = re.compile(r"(^|/)(tests|evals)/")
DEV_ONLY = {
    "AGENTS.md",
    "docs/ko/AGENTS.ko.md",
    "docs/dev-rules/delegation.md",
    "docs/ko/docs/dev-rules/delegation.ko.md",
    "docs/dev-rules/model-pins.md",
    "docs/ko/docs/dev-rules/model-pins.ko.md",
}
TEXT_SUFFIXES = {".md", ".json", ".toml", ".py", ".mjs", ".js", ".sh", ".yml", ".yaml", ".html", ".txt"}


def runtime_files() -> list[Path]:
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=REPO_ROOT, check=True, capture_output=True, text=True
    ).stdout.splitlines()
    return [
        REPO_ROOT / name
        for name in listed
        if Path(name).suffix in TEXT_SUFFIXES
        and name not in DEV_ONLY
        and not EXCLUDED_DIR.search(name)
        and (REPO_ROOT / name).is_file()
    ]


def family_pins(family: str) -> list[str]:
    """The pinned IDs of a family: its own pin and any `<family>-<purpose>` pin, such as the GPT Sol worker."""
    return [model for name, model in PINS.items() if name == family or name.startswith(f"{family}-")]


HISTORY_LINE = re.compile(r'^\s*"verification_scope":')


def lines_of(path: Path):
    """Each line with its location; a host fact's verification scope records the model used then and is skipped."""
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if path.name == "host-facts.json" and HISTORY_LINE.match(line):
            continue
        yield f"{path.relative_to(REPO_ROOT)}:{number}", line


def frontmatter(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8").split("---", 2)[1])


ROUTING = REPO_ROOT / "instructions" / "model-routing.md"
CAPABILITY_HEADING = "## Capability pins"
TABLE_SEPARATOR = re.compile(r"\|(?:\s*:?-+:?\s*\|)+")


def registry_strings(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from registry_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from registry_strings(item)
    elif isinstance(value, str):
        yield value


def agent_entries(section: str):
    for name, entry in REGISTRY[section].items():
        yield f"{section}.{name}", entry["model"], entry["effort"]
        if "fallback" in entry:
            yield f"{section}.{name}.fallback", entry["fallback"]["model"], entry["fallback"]["effort"]


def registry_entries():
    for capability, hosts in REGISTRY["capabilities"].items():
        for host, slots in hosts.items():
            for slot, entry in slots.items():
                yield f"capabilities.{capability}.{host}.{slot}", entry["model"], entry["effort"]
    yield from agent_entries("claude_agents")
    yield from agent_entries("codex_agents")
    yield "runner", REGISTRY["runner"]["role_model"], REGISTRY["runner"]["effort"]


def nested_entries(value, path):
    """Yield every dict that names a model, with its dotted path, including a fallback inside an agent entry."""
    if isinstance(value, dict):
        if "model" in value and "effort" in value:
            yield path, value
        for key, item in value.items():
            if isinstance(item, dict):
                yield from nested_entries(item, f"{path}.{key}")


def model_family(model: str) -> str:
    return "claude" if model.startswith("claude-") else "gpt"


def capability_cell(entry: dict, configurable: bool = False) -> str:
    suffix = " (runner)" if entry["via"] == "runner" else ""
    if entry["via"] == "agent":
        suffix = f" (`{entry['agent'].split(':')[-1]}`" + (", per-call `model`)" if entry.get("pin") == "call" else ")")
    pair = f"`{entry['model']}` / `{entry['effort']}`"
    if "max_effort" in entry:
        pair += f" (up to `{entry['max_effort']}`)"
    if configurable:
        return f"Codex worker model setting, registry pair {pair}{suffix}"
    return f"{pair}{suffix}"


def expected_capability_rows() -> list[list[str]]:
    header = ["Capability", "Claude Code primary", "Claude Code fallback", "Codex primary", "Codex fallback"]
    rows = [
        [
            name,
            capability_cell(hosts["claude"]["primary"]),
            capability_cell(hosts["claude"]["fallback"]),
            capability_cell(hosts["codex"]["primary"], configurable=name == "implementation"),
            capability_cell(hosts["codex"]["fallback"]),
        ]
        for name, hosts in REGISTRY["capabilities"].items()
    ]
    return [header, *rows]


def capability_table_rows(text: str) -> list[list[str]]:
    section = text.split(CAPABILITY_HEADING, 1)[1].split("\n## ", 1)[0]
    lines = [line.strip() for line in section.splitlines() if line.strip().startswith("|")]
    return [
        [cell.strip() for cell in line.strip("|").split("|")]
        for line in lines
        if not TABLE_SEPARATOR.fullmatch(line)
    ]


class ModelPinTest(unittest.TestCase):
    def test_최신_모델_확인일은_미래가_아닌_ISO_날짜다(self):
        """마지막 최신 모델 확인일은 ISO 형식이고 CI와 같은 UTC 날짜의 오늘보다 늦지 않다."""
        # Given
        value = PINS_VERIFIED_ON

        # When
        verified = date.fromisoformat(value)

        # Then
        self.assertLessEqual(verified, datetime.now(timezone.utc).date())

    def test_실행_파일의_모델_ID는_모두_고정값과_같다(self):
        """테스트와 평가 입력을 뺀 모든 추적 파일의 모델 ID는 계열별 고정값과 정확히 같다."""
        # Given
        files = runtime_files()

        # When
        stale = []
        for path in files:
            for where, line in lines_of(path):
                for match in MODEL_ID.finditer(line):
                    family = f"claude-{match['claude']}" if match["claude"] else f"gpt-{match['gpt']}"
                    if match["id"] not in family_pins(family):
                        stale.append(f"{where}: {match['id']} (pin: {family_pins(family) or 'none'})")

        # Then
        self.assertEqual([], stale)

    def test_모든_고정값은_실행_파일에서_쓰인다(self):
        """사용하지 않는 계열이 고정값 목록에 남아 있지 않다."""
        # Given
        text = "\n".join(path.read_text(encoding="utf-8") for path in runtime_files())

        # When
        unused = [model for model in PINS.values() if model not in text]

        # Then
        self.assertEqual([], unused)

    def test_실행_파일은_표시_이름으로_모델_버전을_지정하지_않는다(self):
        """버전은 전체 모델 ID로만 적고 Sonnet 5 같은 표시 이름 버전을 쓰지 않는다."""
        # Given
        files = runtime_files()

        # When
        found = [where for path in files for where, line in lines_of(path) if DISPLAY_VERSION.search(line)]

        # Then
        self.assertEqual([], found)

    def test_실행_파일은_실행_시점의_최신_모델_조회를_요구하지_않는다(self):
        """실행 규칙은 고정 ID만 쓰고 실행할 때 최신 모델을 다시 찾지 않는다."""
        # Given
        files = runtime_files()

        # When
        found = [where for path in files for where, line in lines_of(path) if RUNTIME_LOOKUP.search(line)]

        # Then
        self.assertEqual([], found)

    def test_Claude_에이전트_정의는_전체_모델_ID를_고정한다(self):
        """플러그인 에이전트 정의는 별칭이 아니라 고정된 전체 모델 ID를 쓴다."""
        # Given
        definitions = [REPO_ROOT / path for path in json.loads((REPO_ROOT / ".claude-plugin/plugin.json").read_text())["agents"]]

        # When
        models = {path.name: frontmatter(path)["model"] for path in definitions}

        # Then
        self.assertEqual(
            {
                "scout.md": PINS["claude-haiku"],
                "advisor.md": PINS["claude-fable"],
                "browser-reader.md": PINS["claude-haiku"],
                "worker.md": PINS["claude-haiku"],
                "designer.md": PINS["claude-opus"],
                "reviewer.md": PINS["claude-opus"],
            },
            models,
        )

    def test_Codex_역할_파일은_모델과_effort를_지정하지_않는다(self):
        """역할 파일에는 모델과 사고 강도를 두지 않고 위임 지침이 각 역할의 실행 경로를 정한다."""
        # Given
        rules = " ".join((REPO_ROOT / "instructions/codex-agents.md").read_text(encoding="utf-8").split())
        expected = {
            "codex-scout.toml": (
                "scout", None,
                f"Pass `{PINS['gpt-luna']}` and `high` explicitly on every spawn, or `xhigh` under the effort rule in "
                "[shared model routing](model-routing.md#keep-role-settings-fixed).",
            ),
            "codex-worker.toml": (
                "worker", None,
                'spawn the plugin `worker` with the explicit model and effort.',
            ),
            "codex-designer.toml": (
                "designer", None,
                "spawn the plugin `designer` role once with `gpt-6.1-sol` and `xhigh` passed explicitly.",
            ),
            "codex-reviewer.toml": (
                "reviewer", None,
                "role_runner.py review --host codex --instructions <role file> --assignment <file> --result <file>",
            ),
        }

        for bundled, (name, effort, dispatch_rule) in expected.items():
            with self.subTest(bundled=bundled):
                # When
                definition = tomllib.loads((REPO_ROOT / "standalone-agents" / bundled).read_text(encoding="utf-8"))

                # Then
                self.assertEqual(name, definition["name"])
                self.assertNotIn("model", definition)
                self.assertEqual(effort, definition.get("model_reasoning_effort"))
                self.assertIn(dispatch_rule, rules)

    def test_레지스트리의_모델_ID는_모두_pins_값이다(self):
        """레지스트리 안의 모든 모델 ID는 pins의 값과 정확히 같다."""
        # Given
        values = set(PINS.values())

        # When
        unknown = sorted({text for text in registry_strings(REGISTRY) if MODEL_ID.fullmatch(text) and text not in values})

        # Then
        self.assertEqual([], unknown)

    def test_GPT_계열별로_허용된_한_버전만_고정한다(self):
        """Sol은 gpt-6.1-sol, Astra는 gpt-6.3-astra만 쓰고 Luna와 Terra는 기존 고정 버전을 유지한다(owner, 2026-12-16)."""
        # Given
        allowed = {"sol": "gpt-6.1-sol", "astra": "gpt-6.3-astra", "luna": "gpt-6-luna", "terra": "gpt-6.1-terra"}

        # When
        pinned = {match["id"] for value in PINS.values() if (match := MODEL_ID.fullmatch(value)) and match["gpt"]}

        # Then
        self.assertEqual(set(allowed.values()), pinned)

    def test_레지스트리의_사고_강도는_모두_efforts_안에_있다(self):
        """capability, Claude 에이전트, 실행기와 효과 규칙의 사고 강도는 모두 efforts에 있다."""
        # Given
        efforts = set(REGISTRY["efforts"])
        used = [(where, effort) for where, _, effort in registry_entries()]
        used += [
            (f"effort_rules.{model}", effort)
            for model, allowed in REGISTRY["effort_rules"].items()
            for effort in allowed
        ]

        # When
        unknown = [f"{where}: {effort}" for where, effort in used if effort not in efforts]

        # Then
        self.assertEqual([], unknown)

    def test_효과_규칙은_capability_에이전트_실행기_항목에서_지켜진다(self):
        """효과 규칙이 있는 모델은 모든 항목에서 규칙에 허용된 사고 강도만 쓴다."""
        # Given
        rules = REGISTRY["effort_rules"]

        # When
        violations = [
            f"{where}: {model} / {effort}"
            for where, model, effort in registry_entries()
            if model in rules and effort not in rules[model]
        ]

        # Then
        self.assertEqual([], violations)

    def test_Claude_에이전트_정의는_레지스트리의_claude_agents와_같다(self):
        """agents 폴더의 정의마다 claude_agents 항목이 있고 model과 effort가 그 항목과 같다."""
        # Given
        definitions = [REPO_ROOT / path for path in json.loads((REPO_ROOT / ".claude-plugin/plugin.json").read_text())["agents"]]

        # When
        observed = {}
        for path in definitions:
            meta = frontmatter(path)
            observed[f"hei5enbug-agent-setup:{path.stem}"] = (meta["model"], meta["effort"])
        expected = {name: (entry["model"], entry["effort"]) for name, entry in REGISTRY["claude_agents"].items()}

        # Then
        self.assertEqual(expected, observed)

    def test_advisor의_모델과_대체_순서가_호스트마다_정해져_있다(self):
        """Advisor는 Fable high로 시작하고 호스트마다 정해진 순서로 대체하며 Codex 역할 파일을 두지 않는다."""
        # Given
        pin = REGISTRY["claude_agents"]["hei5enbug-agent-setup:advisor"]

        # When
        routes = {host: [(entry["model"], entry["effort"]) for entry in entries]
                  for host, entries in REGISTRY["runner"]["advisor_fallbacks"].items()}

        # Then
        self.assertEqual(("claude-fable-5-2", "high", "read"), (pin["model"], pin["effort"], pin["access"]))
        self.assertEqual({
            "claude": [("gpt-6.3-astra", "high"), ("claude-opus-5-6", "xhigh")],
            "codex": [("claude-opus-5-6", "xhigh"), ("gpt-6.3-astra", "high")],
        }, routes)
        self.assertNotIn("advisor", REGISTRY["codex_agents"])
        self.assertFalse((REPO_ROOT / ".codex/agents/advisor.toml").exists())
        self.assertFalse((REPO_ROOT / "standalone-agents/codex-advisor.toml").exists())

    def test_작업자와_검증의_모델_고정값은_작업_칸과_산출물에_따라_정해진다(self):
        """작업자 네 칸의 기본과 대체, 검증 역할의 난이도별 모델과 사고 강도는 정해진 고정값을 쓴다."""
        # Given
        runner = REGISTRY["runner"]

        # When
        role = tomllib.loads((REPO_ROOT / ".codex/agents/worker.toml").read_text())
        workers = {cell: [(entry["model"], entry["effort"], entry.get("max_effort"))
                          for entry in (route["primary"], route["fallback"], *([route["last_fallback"]] if "last_fallback" in route else []))]
                   for cell, route in runner["worker_routes"].items()}
        validators = {role: [(pins[key]["model"], pins[key]["effort"])
                             for key in ("default", "hard", "gpt_author")]
                      for role, pins in runner["independent_validation"].items()}

        # Then
        self.assertEqual({
            "closed": [("gpt-6-luna", "high", None), ("claude-sonnet-5-6", "high", None)],
            "closed-hard": [("gpt-6.1-terra", "xhigh", None), ("claude-sonnet-5-6", "high", None)],
            "open": [("claude-haiku-5-5", "medium", None), ("claude-opus-5-6", "high", None), ("gpt-6.3-astra", "high", None)],
            "open-hard": [("claude-haiku-5-5", "medium", None), ("claude-opus-5-6", "high", None), ("gpt-6.3-astra", "high", None)],
        }, workers)
        self.assertEqual(("gpt-6.1-terra", "xhigh"), (role["model"], role["model_reasoning_effort"]))
        self.assertEqual({
            "challenger": [("gpt-6.1-terra", "high"), ("gpt-6.3-astra", "high"), ("claude-opus-5-6", "high")],
            "qa": [("gpt-6.1-sol", "high"), ("gpt-6.3-astra", "high"), ("claude-opus-5-6", "high")],
        }, validators)
        self.assertEqual("gpt-6.3-astra", PINS["gpt-astra-decision"])
        self.assertEqual("gpt-6.3-astra", PINS["gpt-astra"])

    def test_모델_라우팅의_기능별_고정값_표는_레지스트리와_같다(self):
        """model-routing.md의 Capability pins 표는 레지스트리 capabilities와 행마다 같다."""
        # Given
        text = ROUTING.read_text(encoding="utf-8")

        # When
        rows = capability_table_rows(text)

        # Then
        self.assertEqual(expected_capability_rows(), rows)

    def test_Codex_스킬_검토는_기능_표의_대체를_한_번만_쓴다(self):
        """Codex 스킬 검토는 기능 표의 대체를 한 번 사용하고 실패하면 메인 세션에서 이어간다."""
        # Given
        host_rules = REPO_ROOT / "instructions/codex-agents.md"
        adapter = REPO_ROOT / "skills/skill-builder/references/execution-methods.md"

        # When
        skill_workers = host_rules.read_text(encoding="utf-8").split("## Skill workers", 1)[1].split("\n## ", 1)[0]
        routing = " ".join(ROUTING.read_text(encoding="utf-8").split())
        methods = " ".join(adapter.read_text(encoding="utf-8").split())

        # Then
        self.assertEqual(1, skill_workers.count("`--fallback`"))
        self.assertNotIn("plugin `reviewer` role", skill_workers)
        self.assertIn("model-routing.md#capability-pins", skill_workers)
        self.assertIn("fallback in the capability table once", routing)
        self.assertIn("capability table", methods)
        self.assertIn("If both routes fail or are unavailable, grade inline", methods)

    def test_스킬_평가는_검토자와_시험_실행에_각각_정해진_모델을_쓴다(self):
        """기술 설계와 스킬 빌더 평가는 새 검토자 모델을 쓰고 Codex 시험 실행은 기존 모델을 쓴다."""
        # Given
        skills = REPO_ROOT / "skills"

        # When
        cases = {
            (skill, case["id"]): (case["prompt"], case["expected_output"], *case["expectations"])
            for skill in ("technical-design-writer", "skill-builder")
            for case in json.loads((skills / skill / "evals/evals.json").read_text(encoding="utf-8"))["evals"]
        }
        design = " ".join(cases["technical-design-writer", 6])
        claude_builder = " ".join(cases["skill-builder", 9])
        codex_builder = " ".join(cases["skill-builder", 12])

        # Then
        self.assertEqual(2, design.count("`gpt-6.1-terra` at `high`"))
        self.assertNotIn("gpt-6.1-sol", design)
        self.assertEqual(3, claude_builder.count("gpt-6.1-terra"))
        self.assertNotIn("gpt-6.1-sol", claude_builder)
        self.assertEqual(2, codex_builder.count("gpt-6.1-sol"))
        self.assertEqual(2, codex_builder.count("gpt-6.1-terra"))
        self.assertIn("use --fallback once for claude-opus-5-6 at high effort", codex_builder)

    def test_Codex_구현_기본은_worker_에이전트이고_대체는_Haiku_실행기다(self):
        """Codex의 implementation 기본 항목은 gpt-6-luna worker 에이전트이고 대체는 claude-sonnet-5-6 실행기이며 둘은 서로 다른 계열이다."""
        # Given
        slots = REGISTRY["capabilities"]["implementation"]["codex"]

        # When
        primary, fallback = slots["primary"], slots["fallback"]

        # Then
        self.assertEqual(
            {"model": PINS["gpt-luna"], "effort": "high", "max_effort": "xhigh", "via": "agent", "agent": "worker", "pin": "primary"},
            primary,
        )
        self.assertEqual(
            {"model": PINS["claude-haiku"], "effort": "medium", "via": "runner"}, fallback,
        )
        self.assertNotEqual(model_family(primary["model"]), model_family(fallback["model"]))

    def test_사고_강도_범위는_지정_항목에만_있고_하한은_high이며_상한은_xhigh이다(self):
        """설계와 브라우저 조회 등 고정 항목은 사고 강도 범위가 없으며, 범위가 있는 설정은 high부터 xhigh까지 허용한다."""
        # Given
        ranged, fixed = [], []
        for capability, hosts in REGISTRY["capabilities"].items():
            for host, slots in hosts.items():
                for slot, entry in slots.items():
                    covered = capability != "design" and entry["model"] != PINS["gpt-astra"] and (entry["via"] == "runner" or (host == "codex" and entry["via"] == "agent"))
                    (ranged if covered else fixed).append((f"capabilities.{capability}.{host}.{slot}", entry))
        for name, entry in REGISTRY["claude_agents"].items():
            fixed.append((f"claude_agents.{name}", {k: v for k, v in entry.items() if k != "fallback"}))
            cases = fixed if entry["role"] in ("advisor", "designer") or entry.get("fallback", {}).get("model") == PINS["gpt-astra"] else ranged
            if "fallback" in entry:
                cases.append((f"claude_agents.{name}.fallback", entry["fallback"]))
        for name, entry in REGISTRY["codex_agents"].items():
            cases = fixed if name in ("advisor", "browser-reader", "designer") else ranged
            cases.append((f"codex_agents.{name}", {k: v for k, v in entry.items() if k != "fallback"}))
            if "fallback" in entry:
                cases = fixed if name == "designer" else ranged
                cases.append((f"codex_agents.{name}.fallback", entry["fallback"]))
        runner = REGISTRY["runner"]
        ranged.append(("runner", {"effort": runner["effort"], "max_effort": runner.get("max_effort")}))
        ranged.append(("runner.review_cross_family_fallback", runner["review_cross_family_fallback"]))

        # When
        wrong = [
            where for where, entry in ranged
            if (entry["effort"], entry.get("max_effort")) not in {("high", "xhigh"), ("low", None), ("medium", None)}
        ]
        ranged_fixed = [where for where, entry in fixed if "max_effort" in entry]

        # Then
        self.assertEqual([], wrong)
        self.assertEqual([], ranged_fixed)

    def test_max_effort는_efforts_안에서_effort_이상이고_효과_규칙이_허용한다(self):
        """max_effort는 알려진 사고 강도이며 같은 항목의 effort보다 낮지 않고 모델의 효과 규칙이 허용한다."""
        # Given
        efforts = REGISTRY["efforts"]
        rules = REGISTRY["effort_rules"]
        entries = [
            (where, entry)
            for section in ("capabilities", "claude_agents", "codex_agents")
            for where, entry in nested_entries(REGISTRY[section], section)
        ]

        # When
        problems = []
        for where, entry in entries:
            top = entry.get("max_effort")
            if top is None:
                continue
            if top not in efforts or efforts.index(top) < efforts.index(entry["effort"]):
                problems.append(f"{where}: {top}")
            elif entry["model"] in rules and top not in rules[entry["model"]]:
                problems.append(f"{where}: {top} is not allowed for {entry['model']}")

        # Then
        self.assertEqual([], problems)

    def test_agent로_실행하는_기능_항목은_가리킨_pin의_모델과_effort와_같다(self):
        """via가 agent인 기능 항목은 같은 호스트의 에이전트를 가리키고, pin이 고른 모델과 effort가 항목과 같다. pin이 call이면 모델은 에이전트의 call_models 안에 있고 effort만 같다."""
        # Given
        agents = {"claude": REGISTRY["claude_agents"], "codex": REGISTRY["codex_agents"]}
        entries = [
            (f"capabilities.{capability}.{host}.{slot}", host, entry)
            for capability, hosts in REGISTRY["capabilities"].items()
            for host, slots in hosts.items()
            for slot, entry in slots.items()
            if entry["via"] == "agent"
        ]

        # When
        problems = []
        for where, host, entry in entries:
            agent = agents[host].get(entry.get("agent"))
            if agent is None:
                problems.append(f"{where}: unknown agent {entry.get('agent')!r}")
                continue
            pin = {"primary": agent, "fallback": agent.get("fallback")}.get(entry.get("pin"))
            if entry.get("pin") == "call" and entry["model"] in agent.get("call_models", []):
                pin = {"model": entry["model"], "effort": agent["effort"]}
            if pin is None or (pin["model"], pin["effort"]) != (entry["model"], entry["effort"]):
                problems.append(f"{where}: {entry.get('agent')} {entry.get('pin')} does not match")

        # Then
        self.assertEqual([], problems)

    def test_모든_대체_항목은_기본과_다른_모델_계열이다(self):
        """에이전트와 기능의 fallback은 기본 항목과 다른 계열(claude-와 gpt-)의 모델만 쓴다."""
        # Given
        pairs = [
            (f"claude_agents.{name}", entry["model"], entry["fallback"]["model"])
            for name, entry in REGISTRY["claude_agents"].items()
            if "fallback" in entry
        ] + [
            (f"codex_agents.{name}", entry["model"], entry["fallback"]["model"])
            for name, entry in REGISTRY["codex_agents"].items()
            if "fallback" in entry
        ] + [
            (f"capabilities.{capability}.{host}", slots["primary"]["model"], slots["fallback"]["model"])
            for capability, hosts in REGISTRY["capabilities"].items()
            for host, slots in hosts.items()
        ]

        # When
        same_family = [where for where, primary, fallback in pairs if model_family(primary) == model_family(fallback)]

        # Then
        self.assertEqual([], same_family)

    def test_에이전트의_access는_read_또는_write이다(self):
        """Claude와 Codex 에이전트의 access는 read 또는 write 가운데 하나다."""
        # Given
        entries = {**REGISTRY["claude_agents"], **REGISTRY["codex_agents"]}

        # When
        invalid = [name for name, entry in entries.items() if entry.get("access") not in {"read", "write"}]

        # Then
        self.assertEqual([], invalid)

    def test_에이전트의_대체_항목은_모두_역할_실행기로_기록된다(self):
        """에이전트의 fallback은 모두 via가 runner인 항목이다."""
        # Given
        fallbacks = [
            entry["fallback"]
            for entry in [*REGISTRY["claude_agents"].values(), *REGISTRY["codex_agents"].values()]
            if "fallback" in entry
        ]

        # When
        vias = [fallback.get("via") for fallback in fallbacks]

        # Then
        self.assertEqual(["runner"] * len(fallbacks), vias)

    def test_worker_옵션_목록은_레지스트리_고정값과_effort만_담고_기본_쌍은_규칙을_지킨다(self):
        """매니페스트의 worker 옵션은 레지스트리 고정 모델(Codex 모델 옵션은 auto 포함)과 effort만 나열하고, Claude 경로 옵션의 모델 별칭은 레지스트리 고정 별칭이며, 기본 쌍은 effort_rules가 허용한다."""
        # Given
        options = json.loads((REPO_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["userConfig"]
        efforts = set(REGISTRY["efforts"])
        models = set(PINS.values())
        aliases = {key.split("-", 1)[1] for key in PINS if key.startswith("claude-")}
        routes = {"auto", "claude", "codex", "sol"}

        # When
        outside_models = [key for key in ("codex_worker_model", "review_model") if "options" in options[key]]
        outside_efforts = [
            value for key in ("worker_effort", "codex_worker_effort") for value in options[key]["options"] if value not in efforts
        ]
        outside_routes = ["implementation_worker"] if "options" in options["implementation_worker"] else []
        defaults = {
            "claude": (options["implementation_worker"]["default"], options["worker_effort"]["default"]),
            "codex": (options["codex_worker_model"]["default"], options["codex_worker_effort"]["default"]),
        }

        # Then
        self.assertEqual(([], [], []), (outside_models, outside_efforts, outside_routes))
        self.assertEqual(("auto", "high"), defaults["codex"])
        self.assertNotIn("worker_model", options)
        for host, (model, effort) in defaults.items():
            with self.subTest(host=host):
                self.assertIn(effort, REGISTRY["effort_rules"].get(model, efforts))

    def test_call_models는_고정_Claude_모델이고_에이전트_정의_모델을_포함한다(self):
        """call_models는 호출이 넘길 수 있는 고정 Claude 모델 목록이며 에이전트 정의의 모델과 레지스트리 항목의 모델을 포함한다."""
        # Given
        agents = {name: entry for name, entry in REGISTRY["claude_agents"].items() if "call_models" in entry}

        # When
        problems = [
            name for name, entry in agents.items()
            if not set(entry["call_models"]) <= set(PINS.values())
            or not all(model.startswith("claude-") for model in entry["call_models"])
            or entry["model"] not in entry["call_models"]
        ]

        # Then
        self.assertEqual(["hei5enbug-agent-setup:worker"], sorted(agents))
        self.assertEqual([], problems)


if __name__ == "__main__":
    unittest.main()


class DevelopmentRulePinTest(unittest.TestCase):
    def test_개발_규칙이_적은_디자인_대체와_scout_대체는_레지스트리와_같다(self):
        """개발 규칙 문서가 적은 디자인 대체 모델과 Haiku scout의 effort는 레지스트리의 값과 같다."""
        # Given
        rules = REPO_ROOT / "docs" / "dev-rules"
        pins_text = " ".join((rules / "model-pins.md").read_text(encoding="utf-8").split())
        scout_row = next(
            line for line in (rules / "delegation.md").read_text(encoding="utf-8").splitlines() if "`haiku_scout` |" in line
        )
        design = REGISTRY["capabilities"]["design"]["claude"]["fallback"]
        scout = REGISTRY["codex_agents"]["scout"]["fallback"]

        # When
        name, effort = re.search(r"the design fallback uses `([^`]+)` at `([^`]+)`", pins_text).groups()
        written_scout = re.findall(r"`([^`]+)`", scout_row)[-2:]

        # Then
        self.assertEqual((design["model"], design["effort"]), (PINS.get(name, name), effort))
        self.assertEqual([scout["model"], scout["effort"]], written_scout)


class SkillModelKeyTest(unittest.TestCase):
    def test_스킬은_frontmatter에_모델과_effort를_두지_않는다(self):
        """스킬 단계의 모델은 역량과 에이전트 고정값이 정하므로 어떤 SKILL.md도 model, effort 키를 두지 않는다."""
        # Given
        skills = sorted((REPO_ROOT / "skills").glob("*/SKILL.md"))

        # When
        keyed = [str(path.relative_to(REPO_ROOT)) for path in skills
                 if {"model", "effort"} & set(frontmatter(path))]

        # Then
        self.assertTrue(skills)
        self.assertEqual([], keyed)
