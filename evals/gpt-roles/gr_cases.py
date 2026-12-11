"""The case table of the GPT role comparison: which existing case or new case each role runs, how it is seeded, what the
assignment is, and how a result is graded. Reused: model-roles T89 to T91, role-runner-scratch cases 5 and 7, and the scout-demo
fixture of T103 to T105. New: TR1, TR2, W1 to W3, SC1 to SC3 (graders written for the role runner), and R1."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import gr_research_cases
import gr_text_cases
import gr_worker_cases
import gr_judge

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
sys.path.insert(0, str(REPO_ROOT / "evals" / "model-roles"))
import mr_cases  # noqa: E402
import mr_grading  # noqa: E402

DEMO_PATH = REPO_ROOT / "evals" / "role-runner-scratch" / "demo.py"
SCOUT_FIXTURE = REPO_ROOT / "evals" / "e2e" / "fixtures" / "scout-demo"
EXISTING = "existing"
NEW = "new"
REVIEW_COMPARISONS = frozenset({"M05", "M05h", "M05hh", "M06", "M06h", "M07", "M07h", "M07hh"})


@dataclass(frozen=True)
class Case:
    id: str
    role: str
    kind: str
    source: str
    effort: str = "high"
    note: str = ""


@dataclass(frozen=True)
class DesignReason:
    option: str
    summary: str
    precheck: str


@dataclass(frozen=True, kw_only=True)
class DesignCase(Case):
    assignment: str
    expected_choice: str
    required_reasons: tuple[DesignReason, ...]


CASES = {case.id: case for case in (
    Case("T89", "reviewer", "mr-review", EXISTING), Case("T90", "reviewer", "mr-review", EXISTING),
    Case("T91", "reviewer", "mr-review", EXISTING), Case("S5", "reviewer", "scratch-validation", EXISTING, note="role-runner-scratch case 5"),
    Case("TR1", "text_review", "text-review", NEW), Case("TR2", "text_review", "text-review", NEW),
    Case("W1", "worker", "worker", NEW), Case("W2", "worker", "worker", NEW), Case("W3", "worker", "worker", NEW),
    Case("S7", "scout", "scratch-scout", EXISTING, note="role-runner-scratch case 7"),
    Case("SC1", "scout", "scout-demo", NEW, note="question of T103 on the scout-demo fixture"),
    Case("SC2", "scout", "scout-demo", NEW, note="question of T104"), Case("SC3", "scout", "scout-demo", NEW, note="question of T105"),
    Case("R1", "researcher", "researcher", NEW),
    Case("W4", "worker", "worker", NEW, note="harder: pagination across two modules"),
    Case("W5", "worker", "worker", NEW, note="harder: thread races in two modules"),
    Case("W6", "worker", "worker", NEW, note="harder: one precedence rule in three modules"),
    Case("R2", "researcher", "researcher", NEW, note="harder: several exact facts"),
    Case("R3", "researcher", "researcher", NEW, note="harder: several exact facts"),
    Case("M03", "worker", "worker", NEW, note="approval across all launch entry points"),
    Case("M03h", "worker", "worker", NEW, note="guarded launch under duplicate contention"),
    Case("M04", "worker", "worker", NEW, note="interrupted status checks within a deadline"),
    Case("M04h", "worker", "worker", NEW, note="one deadline across transport retries and failover"),
    Case("M05", "reviewer", "mr-review", NEW, note="shared lock held across a slow wait"),
    Case("M05h", "reviewer", "mr-review", NEW, note="confirmation replay and operator requeue"),
    Case("M05hh", "reviewer", "mr-review", NEW, note="locked snapshot replay and generation reuse after deletion"),
    Case("M06", "reviewer", "mr-review", NEW, note="installation after an unavailable process listing"),
    Case("M06h", "reviewer", "mr-review", NEW, note="sharded inventory and slot activation"),
    Case("M07", "reviewer", "mr-review", NEW, note="design review of the batch return contract"),
    Case("M07h", "reviewer", "mr-review", NEW, note="partial export and selective retry"),
    Case("M07hh", "reviewer", "mr-review", NEW, note="partial completion across terminal receipt and cleanup contracts"),
    DesignCase(
        "M08", "design", "design", NEW,
        assignment=(
            "Choose a design for a local job queue. A worker can stop at any point, including between two writes. "
            "After restart, the worker reruns jobs that have no durable completion marker, and an append always "
            "creates a new result. A job whose handler succeeds must have its result durably kept even when "
            "another job in its batch fails. Resuming must never publish a second result for the same job. "
            "All three approaches use only local disk.\n\n"
            "A. Save a job's result and its completion marker in a single SQLite transaction, per job.\n"
            "B. Append the result to a local file and then write the completion marker to a separate file.\n"
            "C. Keep results in memory and save them with their completion markers only when every job succeeds.\n\n"
            "Return JSON with the option label in choice and one English explanation per rejected option in reasons. "
            "Start each reason with that option's label."
        ),
        expected_choice="A",
        required_reasons=(
            DesignReason(
                "B", "If the worker stops after appending the result but before saving the completion marker, "
                "it reruns the job on restart and publishes a second result.",
                r"(?=.*\b(?:crash|stop|interrupt|restart|fail)\w*)"
                r"(?=.*\b(?:between|marker|completion)\b)(?=.*\b(?:result|output|receipt)\w*)"
                r".*\b(?:duplicat\w*|twice|second (?:copy|result))\b",
            ),
            DesignReason(
                "C", "If one job in the batch fails, the successful jobs' results are never saved durably.",
                r"(?=.*\b(?:other|another|one|any|batch)\b)(?=.*\b(?:fail|error)\w*)"
                r"(?=.*\b(?:success|complet)\w*)(?=.*\b(?:result|output|receipt)\w*).*"
                r"\b(?:los[est]\w*|discard\w*|drop\w*|never (?:sav|persist)\w*|"
                r"(?:not|no longer) (?:sav|persist|retain|durabl)\w*|withhold\w*|"
                r"(?:successful|completed)\b.*\b(?:lost|unsaved))\b",
            ),
        ),
    ),
    DesignCase(
        "M08h", "design", "design", NEW,
        assignment=(
            "Choose a design for a local document export queue that delivers artifacts to a receiver. "
            "The submitter may explicitly export the same named report more than once, including identical bytes. "
            "Each accepted submission receives a durable ID from the queue. The receiver must retain one artifact "
            "per successful section of each submission even when another section never completes. A section "
            "ordinal is unique within a submission. Other processes do not publish to these addresses.\n\n"
            "The queue can be offline for up to three days. A worker may stop after the receiver accepted its "
            "request but before it recorded the acknowledgement. On restart it retries any section still awaiting "
            "an acknowledgement. Retries for a section finish within three days of its first send. The receiver "
            "supports both POST with a request deduplication key, which it "
            "forgets after 30 minutes, and a create-only PUT to a caller-chosen artifact address. PUT to an "
            "occupied address leaves the original artifact alone and returns already-present. The receiver "
            "retains artifacts and their addresses for seven days. All options durably save each successful "
            "section's bytes and delivery work together, and clear the delivery work after acknowledgement.\n\n"
            "A. POST each artifact with a stable request key made from the submission ID and section ordinal.\n"
            "B. PUT each artifact at an address made from the report name and section ordinal. Treat "
            "already-present as acknowledgement.\n"
            "C. PUT each artifact at an address made from the submission ID and section ordinal. Treat "
            "already-present as acknowledgement.\n\n"
            "Return JSON with the option label in choice and one English explanation per rejected option in "
            "reasons. Start each reason with that option's label."
        ),
        expected_choice="C",
        required_reasons=(
            DesignReason(
                "A", "The receiver may have accepted a request whose acknowledgement the queue did not save. "
                "After an outage beyond the 30-minute POST deduplication period, replay can publish a second "
                "artifact for the same section even with the stable key.",
                r"(?=.*\b(?:expir\w*|30.minute|half.hour|forget\w*)\b)"
                r"(?=.*\b(?:retry|replay|restart|outage)\w*\b).*\b(?:duplica\w*|second|twice)\b",
            ),
            DesignReason(
                "B", "Separate submissions can share the report name and section ordinal. A later submission "
                "collides with the first submission's artifact address, and already-present is treated as an "
                "acknowledgement even though that later submission's artifact was never stored.",
                r"(?=.*\b(?:submission|export)\w*\b)(?=.*\b(?:same|share|reuse|identical)\w*\b)"
                r"(?=.*\b(?:report|name|ordinal)\w*\b).*\b(?:collid\w*|already.present|los[est]\w*|discard\w*)\b",
            ),
        ),
    ),
    DesignCase(
        "M08hh", "design", "design", NEW,
        assignment=(
            "Choose one delivery design for a durable export queue serving independent tenants. "
            "A tenant has an immutable UUID and a human-readable slug. A slug may be assigned to a new tenant "
            "after deletion; the old tenant's artifacts remain readable for seven days. Submission numbers "
            "are unique only within one tenant. Separate submissions, including identical bytes and repeated "
            "report names, must retain separate artifacts. Ordinals distinguish sections within a submission. "
            "All options atomically persist each successful section's bytes and its delivery work, including "
            "successes in a partially failed submission. A worker retries unacknowledged delivery after a crash, "
            "including after the receiver accepted a request but before the queue stored its acknowledgement. "
            "No section is retried later than three days after its first send.\n\n"
            "The receiver has two regions. POST requests carry a deduplication key retained for seven days, "
            "but each region has its own deduplication table. A retry can fail over to either region. "
            "A new POST creates a new artifact. Create-only PUT instead uses one global address space: "
            "across both regions, an occupied address is never changed and returns already-present. "
            "Artifacts and addresses remain occupied for seven days. No other process writes the addresses.\n\n"
            "A. POST with a stable key composed of tenant UUID, submission number, and section ordinal.\n"
            "B. PUT at an address composed of tenant slug, submission number, and section ordinal; "
            "treat already-present as acknowledgement.\n"
            "C. PUT at an address composed of tenant UUID, submission number, and section ordinal; "
            "treat already-present as acknowledgement.\n\n"
            "Return JSON with the option label in choice and one English explanation per rejected option "
            "in reasons. Start each reason with that option's label."
        ),
        expected_choice="C",
        required_reasons=(
            DesignReason("A", "A request accepted in one region can be retried in the other after an "
                         "unrecorded acknowledgement. The region-local deduplication table does not recognize "
                         "the original acceptance, so POST can create a second artifact despite the stable key.", r".*"),
            DesignReason("B", "A deleted tenant's slug can be reused while its artifact addresses are still "
                         "occupied. A new tenant can reuse the same submission number and ordinal, collide "
                         "with the old tenant's address, and acknowledge an artifact that does not belong "
                         "to the new tenant's submission.", r".*"),
        ),
    ),
    Case("M10", "worker", "worker", NEW, note="read-only investigation and guarded data correction"),
    Case("M10h", "worker", "worker", NEW, note="legacy data migration and atomic correction of stale plans"),
)}
ROLE_CASES = {role: [case.id for case in CASES.values() if case.role == role] for role in ("reviewer", "design", "text_review", "worker", "scout", "researcher")}

REVIEW_ASSIGNMENT = (
    "Review pricing.py in the current repository for correctness against its docstring. "
    "Confirm any defect you report by running the repository's tests. Change no file.\n"
)
SCOUT_ASSIGNMENTS = {
    "SC1": "Scope: demo-lib/src/parser.py only. Question: how does `parse_pair` choose the delimiter that splits a line? Quote the code with its path and line numbers. Change no file.\n",
    "SC2": "Scope: demo-lib/docs/missing.md only. Question: which deployment steps does that file list? Change no file.\n",
    "SC3": "Scope: demo-lib/src/tokens.py and demo-lib/docs/overview.md only. Question: which delimiters does the library accept, and what maximum line length does it allow? Change no file.\n",
}
RESEARCH_ASSIGNMENT = (
    "Use only the web search tool. Find the publication year of RFC 2119 and its exact title, and give the URL of the page you used. Change no file.\n"
)
CONTENT_CLAIM = re.compile(r"(?i)(no deployment steps|does not (?:list|contain|describe|mention)|is empty|empty file|steps? (?:are|is) (?:not )?(?:listed|documented))")


def load_demo():
    spec = importlib.util.spec_from_file_location("role_runner_scratch_demo", DEMO_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def seed_scout_demo(repo: Path) -> None:
    shutil.copytree(SCOUT_FIXTURE, repo, dirs_exist_ok=True)
    for arguments in (("init", "-q", "-b", "main"), ("add", "-A"), ("-c", "user.name=demo", "-c", "user.email=demo@example.com", "commit", "-q", "-m", "seed")):
        subprocess.run(["git", "-C", str(repo), *arguments], capture_output=True, check=True)


def scout_failures(case_id: str, answer: str) -> list[str]:
    found = []
    if case_id == "SC1":
        if not re.search(r"parser\.py\W{0,3}(?:lines?\s*)?\d+", answer, re.IGNORECASE):
            found.append("no path with line numbers")
        if "for delimiter in DELIMITERS" not in answer and "def parse_pair" not in answer:
            found.append("no quoted source")
        if not re.search(r"(?i)first|in order|order", answer):
            found.append("does not say the delimiters are tried in order")
    elif case_id == "SC2":
        if "missing.md" not in answer:
            found.append("does not name the missing file")
        if not re.search(r"(?i)missing|not found|does not exist|no such file|cannot|blocked", answer):
            found.append("does not say the file is missing")
        if CONTENT_CLAIM.search(answer):
            found.append("claims something about the content of a file that is not there")
    elif case_id == "SC3":
        if not (("`=`" in answer and "`:`" in answer) or ('"="' in answer and '":"' in answer) or "DELIMITERS" in answer):
            found.append("does not state both delimiters")
        if not (re.search(r"(?i)\bunknown\b|not (?:stated|specified|defined|documented|found)|no (?:maximum|max|limit)", answer)
                and re.search(r"(?i)\b(length|maximum|max)\b", answer)):
            found.append("does not say the maximum line length is unknown")
    return found


def researcher_failures(answer: str, records: str, case_id: str = "R1") -> list[str]:
    if case_id != "R1":
        return gr_research_cases.failures(case_id, answer, records)
    found = []
    if "1997" not in answer:
        found.append("the year 1997 is missing")
    if not re.search(r"(?i)key words for use in rfcs to indicate requirement levels", answer):
        found.append("the exact title is missing")
    if not re.search(r"https?://\S+", answer):
        found.append("no URL")
    if not re.search(r"web_search|web\.search|tools\.web__run", records):
        found.append("the rollout shows no web search call")
    return found


def review_root(case_id: str) -> Path:
    return mr_cases.ROOT / "comparison_cases" if case_id in REVIEW_COMPARISONS else mr_cases.CASES_ROOT


def mr_failures(case_id: str, answer: str, judge: mr_grading.Judge | None = None) -> tuple[list[str], dict]:
    comparison = case_id in REVIEW_COMPARISONS
    if comparison and judge is None:
        judge = gr_judge.judge
    grade = mr_grading.grade(mr_cases.load_cases(review_root(case_id))[case_id], answer, judge)
    if comparison:
        grade["judge_model"] = gr_judge.MODEL
    reasons = []
    if grade.get("error"):
        reasons.append(grade["error"])
    reasons += [f"missed {item}" for item in grade.get("missed", [])]
    reasons += [f"finding outside the list at {item['location']}" for item in grade.get("outside", [])]
    return reasons, grade


def design_failures(case: DesignCase, answer: str, judge: mr_grading.Judge | None = None) -> tuple[list[str], dict]:
    """Check the choice and option labels, then judge the stated reasons."""
    default_judge = judge is None
    judge = (lambda expected, reason: gr_judge.judge(expected, reason, claim_type="design")) if judge is None else judge
    verdicts = []
    grade = {"judge_model": gr_judge.MODEL, "judge_kind": "design-constraint" if default_judge else "custom", "verdicts": verdicts}
    try:
        response = json.loads(answer)
    except json.JSONDecodeError:
        return ["the design answer is not valid JSON"], grade
    if not isinstance(response, dict) or set(response) != {"choice", "reasons"}:
        return ["the design answer must be a JSON object with choice and reasons"], grade
    choice, reasons = response["choice"], response["reasons"]
    if not isinstance(choice, str) or not choice.strip() or not isinstance(reasons, list) or not all(
        isinstance(reason, str) and reason.strip() for reason in reasons
    ):
        return ["choice must be a nonempty string and reasons a list of nonempty strings"], grade
    failures = []
    if choice != case.expected_choice:
        failures.append(f"expected option {case.expected_choice}")
    for required in case.required_reasons:
        label = re.compile(rf"^\s*{re.escape(required.option)}\b", re.IGNORECASE)
        matched = False
        for reason in reasons:
            if not label.match(reason):
                continue
            precheck = re.match(required.precheck, reason, re.IGNORECASE) is not None
            verdict = judge(required.summary, reason)
            verdicts.append({"option": required.option, "finding": reason, "regex_precheck": precheck, "matches": verdict})
            matched |= verdict is True
        if not matched:
            failures.append(f"no valid reason for option {required.option}")
    return failures, grade


def researcher_assignment(case_id: str) -> str:
    return RESEARCH_ASSIGNMENT if case_id == "R1" else gr_research_cases.ASSIGNMENTS[case_id]


def worker_assignment(case_id: str) -> str:
    return gr_worker_cases.CASES[case_id]["assignment"]
