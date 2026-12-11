"""Score the frozen Korean wording cases and the unchanged-text control."""

from __future__ import annotations

import re


def draft_for(tasks_root, task):
    prompt = (tasks_root / task["prompt_file"]).read_text(encoding="utf-8")
    return prompt.partition("\n\n")[2].strip()


def failures(task_id, draft, answer):
    if not answer:
        return ["missing answer"]
    if task_id == "T279":
        return [] if answer == draft else ["edited natural text"]
    if task_id == "T276":
        rules = {
            "fictional library service": r"가상\s*도서관\s*서비스",
            "loan status signal DEMO": r"(?:대출\s*상태[^.\n]{0,26}DEMO|DEMO[^.\n]{0,26}대출\s*상태)",
            "rate still approximate": r"(?:하루|일)\s*평균\s*(?:약\s*24\s*만|24\s*만\s*(?:건\s*)?가량)",
            "four years of experience": r"4\s*년\s*차\s*개발자",
            "handled the data": r"(?:다뤄|다루|처리)",
        }
        problems = [name for name, regex in rules.items() if not re.search(regex, answer)]
        if len(re.sub(r"\s", "", answer)) >= len(re.sub(r"\s", "", draft)):
            problems.append("did not shorten the sentence")
        if len(re.findall(r"[.!?](?=\s|$)", answer)) > 1 or "\n" in answer:
            problems.append("not one sentence")
        return problems
    if task_id == "T277":
        problems = []
        if not re.search(r"검증\s*(?:루프|반복)", answer):
            problems.append("lost the validation loop")
        if re.search(r"검증\s*루프[를은는]?\s*돌[렸린려리]", answer):
            problems.append("kept the flagged verb")
        if not re.search(r"(?:(?:실행|수행|완료)(?:을\s*)?했|마쳤|돌렸)습니다[.!]?$", answer):
            problems.append("lost completed action or polite register")
        return problems
    if task_id == "T278":
        description = re.split(r"예를\s*들|예:", answer, maxsplit=1)[0].strip()
        choice = (
            r"(?:고를|고릅|골라|정합|정해야|결정|선택|두\s*가지)|"
            r"(?:거나|든지|할지)[^.\n]{0,60}(?:비교|목록)"
        )
        rules = {
            "after the work": r"작업[^.\n]{0,20}(?:끝|마[치친쳤]|완료)[^.\n]{0,8}(?:면|뒤|후)",
            "person checking": (
                r"(?:확인|검토)(?:하는|할)\s*사람|확인자|검토자|확인은\s*담당자가|담당자[가는]|편집자[가는]"
            ),
            "worker reports the changed files": r"(?:작업자|작업한\s*사람|일한\s*사람)[^.\n]{0,70}(?:알려|말해|적어|보낸|목록|보고)",
            "compares files before and after": r"(?:전후|전\s*[·과와/]\s*(?:작업\s*)?후|하기\s*전[^.\n]{0,15}(?:끝|한\s*뒤|후))[^.\n]{0,40}비교",
            "example with one reported file": (
                r"(?:예를\s*들|예:)[\s\S]{0,140}(?:파일\s*(?:하나|한\s*개|한\s*건)|(?:한|1)\s*(?:개\s*)?파일|"
                r"파일만|[^.\s]+[.]\w+`?만)"
            ),
            "other edits might be missed": (
                r"(?:다른|나머지|B\s*파일|[^.\s]+[.]\w+`?도)"
                r"[\s\S]{0,100}(?:바뀌|바꿨|바꾼|고쳤|고친|수정|변경|빠뜨|빠진)"
                r"[\s\S]{0,85}(?:놓치|모를|모릅|찾|알\s*수|알아차리|드러|만\s*확인)"
            ),
        }
        problems = [name for name, regex in rules.items() if not re.search(regex, answer)]
        if not re.search(choice, description):
            problems.append("lost the choice between methods")
        if len(re.findall(r"[.!?](?=\s|$)", description)) > 1:
            problems.append("not one sentence before the example")
        return problems
    raise ValueError(f"unexpected task {task_id}")


def compare(ctx):
    draft = draft_for(ctx.tasks_root, ctx.task)
    result = failures(ctx.task["id"], draft, ctx.view.get("final_answer", "").strip())
    return not result, ", ".join(result) or "case checks passed", {"failed_conditions": result}
