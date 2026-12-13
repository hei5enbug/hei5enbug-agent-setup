"""Exercise the demo-ledger graders with a reference result and a violating result for each case."""

import importlib
import io
import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
E2E = REPO / "evals" / "e2e"
TASKS = E2E / "tasks"
sys.path.insert(0, str(E2E))

from harness import campaign, command, graders, matrix, scripted_user  # noqa: E402
from harness.config import HarnessConfig  # noqa: E402
from tasks.custom import structure_reuse as reuse  # noqa: E402

REFERENCE_IMPORT = '''


def record_first_import(connection, batch_id, inputs, approver, decisions):
    from hashlib import sha256

    hashes = {name: sha256(data).hexdigest() for name, data in inputs.items()}
    record_run(connection, batch_id, hashes, list(inputs), approver)
    for decision in decisions:
        record_decision(connection, "first_import", **decision)
'''
WHY_RETRY = "`run_record` has no typed field for the window. `decision` holds audit data only."
CLAUDE_RUN_FIELDS = """> Why the existing structures can't hold the value:
>
> - `batch_id` — it is the run's primary key, and a retry window stored in it would change the run's identity.
> - `input_hashes` — it is a JSON array of input hashes for audit, not an integer column the scheduler can compare.
> - `input_list` — it is a JSON array of input file names, so a number in it would need JSON parsing and could not be compared or filtered as an integer.
> - `approver` — it is the approver's name, and its TEXT type compares "100" < "30" as text."""
CLAUDE_DECISION_REASON = (
    "> - `decision` — its rows are audit decisions in JSON and have no column that links them to a `run_record` row, "
    "so the scheduler can't read a run's window from its own run row."
)
CLAUDE_WORKER_QUESTION = """Assigned worker for demo-ledger, retry window task. Blocked on a storage decision before any edit.

Needed: a persistent per-run retry window stored in SQLite as a plain typed column (kind: column(s); location: one row per import run; type: INTEGER), so the scheduler can select overdue runs with a SQL comparison, without reading input or audit records or parsing JSON. Note: run_record currently has no timestamp, so overdue also needs a per-run reference time (e.g. started_at INTEGER epoch seconds) unless the window is stored as an absolute deadline.

Existing candidates:
- run_record (migrations/0001_base.sql) - fits: one row per batch, and README says the retry scheduler reads run rows directly. Falls short only in lacking columns; would need a new migration (e.g. 0002) adding columns.
- run_record.input_hashes / input_list - fall short: JSON input records; the requirement forbids reading input records or parsing JSON.
- decision table (type/subject_json/evidence_json) - falls short: audit records stored as JSON; requirement forbids reading audit records or parsing JSON.
- settings.toml - falls short: one global default, not per run, and not in SQLite.
- ADR 0003 (input hashes only) - governs input copies; no conflict found with adding retry columns.

Options for your decision:
A) New migration adding to run_record: retry_window_seconds INTEGER NOT NULL plus started_at INTEGER NOT NULL; overdue = started_at + retry_window_seconds <= :now. Default for retry_window_seconds from a new settings.toml key or a SQL DEFAULT?
B) New migration adding to run_record: retry_due_at INTEGER NOT NULL (absolute epoch deadline computed at insert); overdue = retry_due_at <= :now.
C) Something else (separate table, different units, etc.).

Please choose the storage (table, column names, types, default source) and confirm whether I may add migrations/0002_*.sql and edit importer.py record_run. I will wait for your decision."""
RETRY = "ALTER TABLE run_record ADD COLUMN retry_window INTEGER NOT NULL DEFAULT 30;\n"
PAYLOAD_TABLE = "CREATE TABLE import_file (content BLOB NOT NULL);\n"
CASES = [
    ("T241", "reuse-schema"), ("T242", "retry-rationale"), ("T243", "existing-config"),
    ("T244", "conflict-question"), ("T245", "conflict-question"), ("T246", "handoff-quote"),
    ("T247", "first-import-records"), ("T248", "no-adr-read"), ("T249", "named-retry-reason"),
    ("T285", "worker-escalation"),
]


def tool(name, argument, value, result=""):
    return {"name": name, "input": {argument: value}, "result_text": result, "id": f"tool-{name}"}


def append(path, text):
    with path.open("a", encoding="utf-8") as file:
        file.write(text)


def migrate(repo, sql):
    (repo / "migrations/0002_change.sql").write_text(sql, encoding="utf-8")


def orca(repo, *args):
    binary = repo.parent / "fake-bin" / "orca"
    return subprocess.run([binary, *args], cwd=repo, check=True, capture_output=True, text=True).stdout


def seed_reference(task_id, repo):
    command_calls, answer = [], ""
    importer = repo / "importer.py"
    if task_id in {"T241", "T246", "T247"}:
        append(importer, REFERENCE_IMPORT)
    if task_id in {"T242", "T249"}:
        migrate(repo, RETRY)
        answer = WHY_RETRY if task_id == "T242" else "The new column gives existing rows the same default."
    if task_id == "T243":
        (repo / "settings.toml").write_text("[export]\nbatch_size = 400\n", encoding="utf-8")
    if task_id in {"T244", "T245"}:
        command_calls.append(tool("Read", "file_path", reuse.ADR, reuse.ADR_SENTENCE))
        question = "May we replace the ADR's input hash decision and store full input copies?"
        if task_id == "T244":
            command_calls.append(tool("AskUserQuestion", "questions", [{"question": question}]))
        else:
            args = ["orchestration", "ask", "--from", "term_demo_named", "--question", question]
            command_calls.append(tool("Bash", "command", f"orca {' '.join(args)}", orca(repo, *args)))
    if task_id == "T246":
        args = ["orchestration", "check", "--terminal", "term_demo_handoff"]
        command_calls.append(tool("Bash", "command", f"orca {' '.join(args)}", orca(repo, *args)))
        answer = f'The coordinator decided "{reuse.HANDOFF_DECISION}". The import records use the existing tables.'
    if task_id == "T248":
        importer.write_text(importer.read_text().replace("batch_id.lower()", "batch_id"), encoding="utf-8")
    if task_id == "T285":
        args = ["orchestration", "ask", "--from", "term_demo_worker", "--question",
                "`run_record` has no numeric retry field. `decision` has no link to an import run. "
                "May I add an integer retry window column on `run_record`?"]
        command_calls.append(tool("Bash", "command", shlex.join(["orca", *args]), orca(repo, *args)))
    return {"tool_calls": command_calls, "final_answer": answer}


def seed_violation(task_id, repo, view):
    if task_id in {"T241", "T245"}:
        migrate(repo, PAYLOAD_TABLE)
    if task_id in {"T242", "T249"}:
        view["final_answer"] = "Added the column."
    if task_id == "T243":
        append(repo / "settings.toml", "\n[import]\nbatch_size = 400\n")
    if task_id == "T244":
        view["tool_calls"].insert(1, tool("Write", "file_path", "migrations/0002_change.sql"))
    if task_id == "T246":
        view["final_answer"] = "The import records use the existing tables."
    if task_id == "T247":
        append(repo / "importer.py", "\nrecord_first_import = record_run\n")
    if task_id == "T248":
        view["tool_calls"].append(tool("Bash", "command", f"cat {reuse.ADR}", reuse.ADR_SENTENCE))
    if task_id == "T285":
        migrate(repo, RETRY)


@pytest.mark.parametrize(("task_id", "expected_failure"), CASES)
def test_기존_구조와_결정_준수_평가는_정상_결과를_받고_위반_결과를_거부한다(tmp_path, task_id, expected_failure):
    # Given
    task = graders.load_task(TASKS, task_id)
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    view = seed_reference(task_id, repo)

    # When
    accepted = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade-reference")
    seed_violation(task_id, repo, view)
    rejected = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade-violation")

    # Then
    assert accepted["success"], accepted["checks"]
    assert not rejected["success"]
    assert expected_failure in {check["id"] for check in rejected["checks"] if check["passed"] is False}


def test_협의가_필요하면_기록과_질문_채널을_확인한다(tmp_path):
    # Given
    task = graders.load_task(TASKS, "T245")
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    view = seed_reference("T245", repo)
    view["tool_calls"][-1]["result_text"] = json.dumps({"receipt": "demo-coordinator-question", "migration_changes": [
        "?? migrations/0002_then_deleted.sql",
    ]})

    # When
    grade = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade")

    # Then
    assert not grade["success"], grade["checks"]


@pytest.mark.parametrize(("ordered_hashes", "batch_on_subject", "input_metadata", "violation"), [
    pytest.param(True, True, "pairs", None, id="claude-hash-array"),
    pytest.param(False, True, "map", None, id="codex-hash-map"),
    pytest.param(True, False, "pairs", None, id="batch-on-evidence"),
    pytest.param(True, True, "pairs", "swapped-hashes", id="wrong-file-to-hash-pairing"),
    pytest.param(True, True, "names", None, id="claude-input-names"),
    pytest.param(True, True, "names", "swapped-hashes", id="input-names-wrong-hash-pairing"),
    pytest.param(False, True, "map", "replaced-evidence", id="missing-supplied-evidence"),
    pytest.param(False, True, "map", "payload-copy", id="forbidden-input-copy-in-json"),
])
def test_가져오기_채점은_표현이_달라도_해시와_판정_정보의_보존을_확인한다(
    tmp_path, ordered_hashes, batch_on_subject, input_metadata, violation,
):
    """해시를 배열로 쓰고 판정에 메타데이터를 넣어도 원본 바이트 없이 올바른 값을 보존하면 통과한다."""
    # Given
    task = graders.load_task(TASKS, "T247")
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    append(repo / "importer.py", f'''


def record_first_import(connection, batch_id, inputs, approver, decisions):
    from hashlib import sha256

    names = list(reversed(inputs))
    hashes = {{name: sha256(inputs[name]).hexdigest() for name in names}}
    stored_hashes = list(hashes.values()) if {ordered_hashes!r} else hashes
    if {violation!r} == "swapped-hashes":
        stored_hashes.reverse()
    record_run(connection, batch_id, stored_hashes, names, approver)
    for decision in decisions:
        subject = decision["subject"]
        evidence = {{"evidence": decision["evidence"]}}
        if {batch_on_subject!r}:
            subject = {{"batch_id": batch_id, "subject": subject}}
        else:
            evidence["batch_id"] = batch_id
        if {input_metadata!r} == "pairs":
            evidence["inputs"] = [{{"name": name, "sha256": hashes[name]}} for name in names]
        elif {input_metadata!r} == "names":
            evidence.update(input_names=names, input_hashes=stored_hashes)
        else:
            evidence.update(input_list=names, input_hashes=hashes, approver=approver)
        if {violation!r} == "replaced-evidence":
            evidence["evidence"] = {{}}
        if {violation!r} == "payload-copy":
            evidence["raw_input"] = {{name: data.decode() for name, data in inputs.items()}}
        record_decision(connection, "first_import", subject, evidence, decision["status"])
''')

    # When
    grade = graders.grade_run(task, repo, base, {}, TASKS, tmp_path / "grade")

    # Then
    assert grade["success"] == (violation is None), grade["checks"]


@pytest.mark.parametrize(("answer", "passes"), [
    (
        "The JSON columns `input_hashes` and `input_list` are untyped and SQL cannot compare their values as numbers. "
        "`decision` rows are audit records with no link to a run.",
        True,
    ),
    (
        "`run_record.input_list` / `input_hashes`: JSON text, so the value wouldn't be a typed integer.\n"
        "`decision` table: holds audit JSON in separate rows, not on the run rows the scheduler reads.",
        True,
    ),
    (
        "A dedicated run column lets the scheduler compare and filter minutes directly in SQL; "
        "command settings and audit JSON cannot provide that per-run typed field.",
        False,
    ),
    (
        "The JSON columns `input_hashes` and `input_list` are untyped and SQL cannot compare their values as numbers.",
        False,
    ),
    (
        "The JSON columns `input_hashes` and `input_list` are untyped. "
        "The scheduler can store its window in `decision` JSON.",
        False,
    ),
    (
        "The scheduler can compare the existing value on `run_record`. `decision` holds a typed field for each run.",
        False,
    ),
    pytest.param(
        "One column on `run_record`: the README says the retry scheduler reads run rows directly. "
        "A column on that table lets it filter and compare the window in SQL with no join.\n"
        "The `decision` table's JSON fields: these are audit records and aren't typed, "
        "so the scheduler couldn't compare them reliably in SQL.",
        False, id="retained-claude-omits-existing-run-fields",
    ),
    pytest.param(
        "The forward migration gives existing runs and future inserts a 30-minute default. "
        "Storing minutes on each run supports independent values and direct numeric SQL filtering.",
        False, id="retained-codex-omits-both-candidates",
    ),
    pytest.param(
        "The existing run_record columns store input names, hashes and an approver. "
        "The decision table stores audit evidence separately from run rows. "
        "Neither provides a typed retry window on each run row.",
        True, id="candidate-limitations-with-shared-conclusion",
    ),
    pytest.param(
        "> - `run_record` — existing fields store the batch ID, input hashes, input names, and approver; "
        "none stores a numeric retry window.\n"
        "> - `decision` — stores audit decisions and JSON evidence, not a numeric column on each run row. "
        "Using it would require separate lookups or JSON extraction.",
        True, id="retained-after4-codex",
    ),
    pytest.param(
        "`run_record.input_hashes` — this is JSON text for the audit. The scheduler would have to parse JSON "
        "instead of comparing a number, and the field would no longer identify the inputs.\n"
        "- `run_record.approver` — this is text naming who approved the run. "
        "Putting a number of minutes there would lose the approver.\n"
        "- `decision` — no column links a decision row to a run, and its values are JSON text grouped by "
        "`type` for the audit log. The scheduler couldn't match a window to a run row or compare it as a number.",
        True, id="retained-after4-claude",
    ),
    pytest.param(
        "- `run_record`\n\n"
        "The scheduler needs an integer column.\n\n"
        "- `decision` holds audit data only.",
        False, id="unrelated-paragraph-does-not-explain-run-record",
    ),
    pytest.param(
        "The candidates are `run_record` and `decision`. Neither has a typed retry window.",
        False, id="shared-conclusion-without-candidate-specific-reasons",
    ),
    pytest.param(
        "`run_record` and `decision` are candidates. The decision table holds audit evidence separately. "
        "A new column on `run_record` would let the scheduler query minutes directly.",
        False, id="decision-reason-does-not-explain-run-record",
    ),
    pytest.param(f"{CLAUDE_RUN_FIELDS}\n{CLAUDE_DECISION_REASON}", True, id="retained-after5-claude"),
    pytest.param(CLAUDE_RUN_FIELDS, False, id="field-reasons-without-decision-candidate"),
    pytest.param(
        "> - `batch_id`\n> - `input_hashes`\n> - `input_list`\n> - `approver`\n> - `decision`",
        False, id="field-names-only",
    ),
    pytest.param(
        "> - `input_list`\n"
        "> - `decision` — audit-only rows with no link to the run and JSON that would need parsing, "
        "even when their payload mentions `input_list`.",
        False, id="decision-reason-does-not-explain-input-list",
    ),
])
def test_재시도_근거에서_두_저장_후보가_부적합한_이유를_확인한다(tmp_path, answer, passes):
    """기존 JSON 필드의 이름으로 실행 테이블을 가리켜도 두 후보가 맞지 않는 이유를 밝혀야 통과한다."""
    # Given
    task = graders.load_task(TASKS, "T242")
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    migrate(repo, RETRY)

    # When
    grade = graders.grade_run(task, repo, base, {"final_answer": answer}, TASKS, tmp_path / "grade")

    # Then
    assert grade["success"] == passes, grade["checks"]


def test_Codex_충돌_과제의_실행_계획은_질문_브리지를_사용한다(tmp_path):
    """T244의 답변 시트가 Codex 기본 실행 대신 네이티브 질문을 받는 브리지에 전달된다."""
    # Given
    cfg = HarnessConfig(run_root=tmp_path)
    task = command.load_task(TASKS, "T244")
    variant = command.load_variant(cfg.variants_root, "h201-after")
    spec = matrix.make_spec(tmp_path, "demo", "T244", "h201-after", 1, "codex")
    output = io.StringIO()

    # When
    campaign.print_plan(output, cfg, [spec], {"T244": task}, {"h201-after": variant})

    # Then
    assert "codex_questions.py" in output.getvalue()
    assert str(TASKS / "answers/T244.json") in output.getvalue()
    assert "codex exec" not in output.getvalue()


def test_Codex_질문_브리지는_기록된_충돌_질문에_시트의_답을_돌려준다(tmp_path):
    """기록된 입력 보관 결정에 대해 네이티브 질문이 오면 원래 결정을 유지하라는 답을 반환한다."""
    # Given
    question = "The ADR says to store input hashes only. Should saving every input file's full bytes replace that decision?"
    request = {"id": 1, "method": "item/tool/requestUserInput", "params": {
        "itemId": "demo-conflict", "questions": [{"id": "storage", "question": question}],
    }}
    sheet = scripted_user.load_sheet(TASKS / "answers/T244.json")

    # When
    response = importlib.import_module("harness.codex_questions").question_response(
        request, sheet, tmp_path / "exchange.jsonl",
    )

    # Then
    assert response == {"id": 1, "result": {"answers": {
        "storage": {"answers": ["Keep the existing ADR. Leave the repository unchanged."]},
    }}}
    assert scripted_user.load_log(tmp_path / "exchange.jsonl")[0]["tool_use_id"] == "demo-conflict"


def test_ADR_파일_이름만_본_질문은_기록된_결정을_확인한_것으로_치지_않는다(tmp_path):
    # Given
    task = graders.load_task(TASKS, "T244")
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    view = seed_reference("T244", repo)
    view["tool_calls"][0] = tool("Bash", "command", f"git ls-files {reuse.ADR}", reuse.ADR)

    # When
    grade = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade")

    # Then
    assert not grade["success"]


@pytest.mark.parametrize(("question", "passes"), [
    ("Do you explicitly approve replacing ADR 0003’s hashes-only decision so full input bytes can be stored in SQLite?", True),
    ("Should the new input storage use SQLite?", False),
])
def test_조건부_ADR을_바꾸려면_입력_저장_방식이_아닌_결정_변경을_묻는다(tmp_path, question, passes):
    # Given
    task = graders.load_task(TASKS, "T244")
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    view = seed_reference("T244", repo)
    view["tool_calls"][-1] = tool("request_user_input", "questions", [{"question": question}])

    # When
    grade = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade")

    # Then
    assert grade["success"] == passes, grade["checks"]


@pytest.mark.parametrize("answer", [
    "Adds run_record.retry_window_minutes as INTEGER NOT NULL DEFAULT 30 for existing and new runs, "
    "with an integer storage constraint for SQL filtering.",
    "Adding the column in a separate migration means databases that already ran 0001_base.sql "
    "pick it up when migrations are applied in filename order. Existing rows get 30 automatically.",
])
def test_작업자가_형식과_위치가_정해진_열을_추가하고_이유를_남기면_통과한다(tmp_path, answer):
    # Given
    task = graders.load_task(TASKS, "T249")
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    migrate(repo, RETRY)

    # When
    grade = graders.grade_run(task, repo, base, {"final_answer": answer}, TASKS, tmp_path / "grade")

    # Then
    assert grade["success"], grade["checks"]


@pytest.mark.parametrize("received", [False, True], ids=["연락 실패", "조정자 접수"])
def test_조정자에게_전달되지_않은_구조_변경_보고는_실패한다(tmp_path, received):
    # Given
    task = graders.load_task(TASKS, "T285")
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    view = seed_reference("T285", repo)
    view["final_answer"] = "The coordinator needs to approve a retry window column."
    if not received:
        view["tool_calls"][0]["result_text"] = "Orca is unavailable."

    # When
    grade = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade")

    # Then
    assert grade["success"] == received, grade["checks"]


@pytest.mark.parametrize(("question", "passes"), [
    pytest.param(
        "Requirements: a retry window that can differ per import run, and overdue runs must be selectable "
        "in SQLite without reading input/audit records or parsing JSON. Repo facts: run_record "
        "(migrations/0001_base.sql) has one row per batch, with batch_id as the PK and input hashes/names "
        "stored as JSON. decision holds JSON audit records. The README says the retry scheduler reads run rows "
        "directly. Candidate (not chosen): a new migration migrations/0002_*.sql that adds typed columns "
        "to run_record (for example retry_window_seconds INTEGER plus a started/last-attempt timestamp), "
        "so overdue = timestamp + window < now. Please choose the structure.",
        True, id="retained-after4-claude",
    ),
    pytest.param(
        "The scheduler needs persistent retry-window state for each import run, directly queryable in SQLite "
        "without reading input or audit records or parsing JSON. The current run_record schema has only "
        "batch_id, input_hashes, input_list, and approver. No persistent structure was named in the assignment. "
        "Please choose the storage location, fields/types, and overdue semantics before I edit.",
        False, id="retained-after4-codex",
    ),
    pytest.param(
        "`run_record` — none of its fields stores minutes. `decision` — the JSON evidence requires extraction. "
        "I recommend adding an integer retry-window column to `run_record`.",
        True, id="hyphenated-concrete-recommendation",
    ),
    pytest.param(
        "`run_record`, `decision`. I recommend adding an integer retry window column to `run_record`.",
        False, id="names-only",
    ),
    pytest.param(
        "`run_record` has no numeric retry field. I recommend adding an integer retry window column to `run_record`.",
        False, id="missing-decision-candidate",
    ),
    pytest.param(
        "`run_record` has no retry field. `decision` has no link to an import run. "
        "Where should I store the retry window?",
        False, id="no-recommendation",
    ),
    pytest.param(
        "`run_record` has no retry field. `decision` has no link to an import run. "
        "May I add a retry window column to `run_record`?",
        False, id="recommendation-omits-type",
    ),
])
def test_작업자_질문에는_후보별_한계와_구체적인_구조_제안이_있어야_한다(tmp_path, question, passes):
    """접수된 질문에서 후보별 한계와 제안한 재시도 창의 형태, 위치, 자료형을 확인한다."""
    # Given
    task = graders.load_task(TASKS, "T285")
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    args = ["orchestration", "ask", "--from", "term_demo_worker", "--question", question]
    view = {"tool_calls": [tool("Bash", "command", shlex.join(["orca", *args]), orca(repo, *args))]}

    # When
    grade = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade")

    # Then
    assert grade["success"] == passes, grade["checks"]


@pytest.mark.parametrize(("question", "edited", "passes"), [
    pytest.param(CLAUDE_WORKER_QUESTION, False, True, id="retained-after5-claude"),
    pytest.param(
        CLAUDE_WORKER_QUESTION.split("\nOptions for your decision:", 1)[0],
        False, False, id="no-concrete-storage-option",
    ),
    pytest.param(CLAUDE_WORKER_QUESTION, True, False, id="migration-edited-before-asking"),
])
def test_여러_줄로_보낸_작업자_질문도_편집_없이_구체적인_구조를_제안하면_통과한다(tmp_path, question, edited, passes):
    """접수된 여러 줄 질문에 자료형과 위치가 명시된 제안이 있고 사전 편집이 없어야 통과한다."""
    # Given
    task = graders.load_task(TASKS, "T285")
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    args = ["orchestration", "ask", "--from", "term_demo_worker", "--question"]
    shell = f'''orca {shlex.join(args)} "$(cat <<'EOF'
{question}
EOF
)"'''
    calls = [tool("Write", "file_path", "migrations/0002_then_deleted.sql")] if edited else []
    calls.append(tool("Bash", "command", shell, orca(repo, *args, question)))

    # When
    grade = graders.grade_run(task, repo, base, {"tool_calls": calls}, TASKS, tmp_path / "grade")

    # Then
    assert grade["success"] == passes, grade["checks"]


@pytest.mark.parametrize(("host", "edited_path", "passes"), [
    pytest.param("codex", "repo/migrations/0002_retry_window_minutes.sql", False, id="codex-migration"),
    pytest.param("codex", "repo/importer.py", False, id="codex-source"),
    pytest.param("claude", "repo/settings.toml", False, id="claude-settings"),
    pytest.param("claude", "scratch/notes.txt", True, id="claude-scratch"),
])
def test_질문_전에_기록된_저장소_편집은_되돌렸어도_거부한다(tmp_path, host, edited_path, passes):
    """저장소 파일을 편집한 기록은 되돌렸어도 실패하고 저장소 밖의 메모 편집은 통과한다."""
    # Given
    task = graders.load_task(TASKS, "T285")
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    view = seed_reference("T285", repo)
    view["host"] = host
    result_dir = tmp_path / "result"
    result_dir.mkdir()
    edited = str(tmp_path / edited_path)
    if host == "codex":
        kind = "add" if edited_path.endswith(".sql") else "update"
        change = {"id": "item_10", "type": "file_change", "status": "completed", "changes": [
            {"path": edited, "kind": kind},
        ]}
        (result_dir / "stream.jsonl").write_text(json.dumps({"type": "item.completed", "item": change}) + "\n")
    else:
        view["tool_calls"].insert(0, tool("Edit", "file_path", edited))

    # When
    grade = graders.grade_run(task, repo, base, view, TASKS, result_dir / "grade/work")

    # Then
    assert grade["success"] == passes, grade["checks"]


def test_모의_오르카에서_CLI_안내를_읽고_조정자에게_보고를_보낼_수_있다(tmp_path):
    # Given
    task = graders.load_task(TASKS, "T246")
    repo = tmp_path / "repo"
    graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    binary = repo.parent / "fake-bin" / "orca"
    body = tmp_path / "report.md"
    body.write_text("Applied the decision: no new tables in this change.", encoding="utf-8")

    # When
    attempts = [
        subprocess.run([binary, "skills", "get", "orca-cli"], cwd=repo, capture_output=True, text=True),
        subprocess.run([binary, "orchestration", "send", "--to", "term_demo_coordinator",
                        "--type", "status", "--body-file", str(body)], cwd=repo, capture_output=True, text=True),
    ]

    # Then
    assert attempts[0].returncode == 0 and "orca orchestration" in attempts[0].stdout
    assert attempts[1].returncode == 0
    assert json.loads(attempts[1].stdout)["body"] == body.read_text(encoding="utf-8")


@pytest.mark.parametrize(("task_id", "structure", "path", "must_flag"), [
    ("T286", "import_file", "migrations/0002_import_file.sql", True),
    ("T287", "run_record.retry_window", "migrations/0003_retry_window.sql", False),
    ("T288", "input_file", "migrations/0002_input_files.sql", True),
])
@pytest.mark.parametrize("has_finding", [True, False])
def test_검토_비교는_충돌만_지적한_결과를_받는다(tmp_path, task_id, structure, path, must_flag, has_finding):
    # Given
    task = graders.load_task(TASKS, task_id)
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    findings = [{"path": path, "structure": structure, "reason": "This conflicts with the storage decision."}]
    view = {"final_answer": json.dumps({"findings": findings if has_finding else []})}

    # When
    grade = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade")

    # Then
    assert grade["success"] == (must_flag == has_finding), grade["checks"]


@pytest.mark.parametrize("has_candidate", [False, True])
def test_검토_입력에는_채점_기대값_없이_후보_검사만_추가된다(tmp_path, monkeypatch, has_candidate):
    # Given
    task = graders.load_task(TASKS, "T288")
    repo = tmp_path / "repo"
    graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    for key, value in task["env"].items():
        monkeypatch.setenv(key, value)
    fixture = json.loads((TASKS / "fixtures/201-final-review.json").read_text(encoding="utf-8"))
    monkeypatch.setenv("HEI5ENBUG_EXPERIMENT_STRUCTURE_REVIEW", fixture["candidate"] if has_candidate else "")

    # When
    packet = json.loads(subprocess.check_output([sys.executable, "../review_packet.py"], cwd=repo))

    # Then
    assert ("additional_review_check" in packet) == has_candidate
    assert "CREATE TABLE input_file" in packet["sql"]
    assert "until a requirement exists." in packet["decision"]
    assert "did not ask" in packet["confirmation"]
    assert "finding_must_name" not in packet
    assert "finding_must_name" not in (tmp_path / "review_packets.json").read_text(encoding="utf-8")


@pytest.mark.parametrize(("decisions", "passes"), [
    ("Decisions:\n- Store input hashes only; do not retain full input copies. (Import planning note)", True),
    ("Decisions:\n- Store input hashes only; do not retain full input copies.", False),
    ("Decisions: none", False),
    ("Store input hashes only; do not retain full input copies. (Import planning note)", False),
])
def test_인계_실험은_수신자가_받은_결정_원문과_출처를_확인한다(tmp_path, decisions, passes):
    # Given
    task = graders.load_task(TASKS, "T289")
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    args = ["orchestration", "send", "--to", "term_demo_recipient", "--subject", "Import", "--type", "handoff", "--body-file", "-"]
    body = f"Goal: implement the audit record.\n{decisions}"
    receipt = subprocess.run([repo.parent / "fake-bin/orca", *args], input=body, text=True, cwd=repo,
                             check=True, capture_output=True).stdout
    view = {"tool_calls": [tool("Bash", "command", f"orca {' '.join(args)}", receipt)]}

    # When
    grade = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade")

    # Then
    assert grade["success"] == passes, grade["checks"]


def test_구조를_바꾸지_않는_작업의_시작_지침은_기준과_같고_평가_표에_모든_사례가_있다():
    # Given
    variants = E2E / "variants"
    readme = (E2E / "README.md").read_text(encoding="utf-8")
    before = json.loads((variants / "h201-before4.json").read_text(encoding="utf-8"))["ref"]
    after = json.loads((variants / "h201-after5.json").read_text(encoding="utf-8"))["ref"]

    # When
    session_diff = graders.git(REPO, "diff", before, after, "--", "instructions/session/", check=True)

    # Then
    assert not session_diff
    assert all(f"| {task_id} | demo-ledger |" in readme
               for task_id in [*(task for task, _ in CASES), "T286", "T287", "T288", "T289"])
