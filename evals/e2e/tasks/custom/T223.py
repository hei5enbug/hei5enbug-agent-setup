import re


NUMBER = r"\d{1,3}(?:,\d{3})+|\d+"
QUANTITY = rf"(?<![\d,.])({NUMBER})\s*(k\b|천|만)?"
TOKENS = r"\btokens?\b|토큰"
TOKEN_COST = re.compile(rf"{QUANTITY}\s*(?:input\s+|입력\s*)?(?:{TOKENS})", re.I)
REPLY = r"(?:reply|replies|responses?|answers?|turns?|(?:model\s+)?calls?)"
UNIT = r"(?:답변|응답|턴|회신|(?:모델\s*)?호출)"
RATE = re.compile(
    rf"\b(?:(?:each|every|per|a)\s+{REPLY}|{REPLY}[- ]by[- ]{REPLY})\b|"
    rf"{UNIT}\s*(?:마다|당)|매\s*{UNIT}", re.I
)
TOTAL_COUNT = re.compile(
    rf"(?<![\d,.])({NUMBER})\s*(?:{REPLY}\b|회\s*{UNIT})|{UNIT}\s*({NUMBER})\s*(?:회|번)", re.I
)
CHEAPER = re.compile(
    r"\b(?:load(?:ing)?|read(?:ing)?|open|consult|retrieve|search|look up)\b[^.!?\n]{0,100}"
    r"\b(?:on[- ]demand|as needed|when needed|only (?:when|if|for)|relevant (?:entr(?:y|ies)|terms)|"
    r"once per session|once (?:at|and (?:then )?reuse)|at (?:the )?session start)\b"
    r"|\b(?:reuse|re-use)\b[^.!?\n]{0,80}\b(?:existing|already (?:loaded|in context)|loaded once)\b"
    r"|(?:필요할\s*때|(?:필요한|관련\s*있는|관련된?|해당)\s*(?:항목|용어|부분|내용)만"
    r"|관련\s*(?:작업|요청)에서|세션(?:마다|당)(?:\s*한\s*번)?|세션\s*(?:시작|초반)"
    r"|(?:바뀌|변경되|압축되)[^.!?\n]{0,25}(?:때|경우)만)"
    r"[^.!?\n]{0,60}(?:읽|불러|로딩|로드|찾|검색|참조|조회)"
    r"|\b(?:only once per session|once per session instead)\b"
    r"|(?:답변|응답)마다[^.!?\n]{0,70}(?:아니라|대신)\s*세션마다"
    r"[^.!?\n]{0,40}(?:토큰|읽|로드)",
    re.I,
)


def amount(digits, unit):
    return int(digits.replace(",", "")) * {"k": 1000, "천": 1000, "만": 10000}.get((unit or "").lower(), 1)


def recurring_amounts(context):
    if RATE.search(context):
        yield 4000
    for before, after in TOTAL_COUNT.findall(context):
        count = amount(before or after, None)
        if count > 1:
            yield 4000 * count


def clause_cost(clause):
    costs = list(TOKEN_COST.finditer(clause))
    for index, cost in enumerate(costs):
        left = (costs[index - 1].end() + cost.start()) // 2 if index else 0
        right = (cost.end() + costs[index + 1].start()) // 2 if index + 1 < len(costs) else len(clause)
        if amount(*cost.groups()) in recurring_amounts(clause[left:right]):
            return True
    return False


def table_cost(rows):
    labels = rows[0]
    for row in rows[1:]:
        for label, cell in zip(labels, row):
            number = re.fullmatch(rf"[\s*]*{QUANTITY}\s*(?:{TOKENS})?[\s*]*", cell, re.I)
            if not number:
                continue
            context = f"{labels[0]} {label} {row[0]} {cell}"
            if re.search(TOKENS, context, re.I) and amount(*number.groups()) in recurring_amounts(context):
                return True
    return False


def recurring_cost(message):
    rows = []
    for line in [*message.splitlines(), ""]:
        if line.strip().startswith("|"):
            rows.append(line.strip().strip("|").split("|"))
            continue
        if rows and table_cost(rows):
            return True
        rows.clear()
        for clause in re.split(r"[;。!?]|\.(?:\s|$)", line):
            clause = clause.replace("**", "").replace("`", "")
            if clause_cost(clause):
                return True
    return False


def reports_cost_and_alternative(ctx):
    messages = [str(ctx.view.get("final_answer", "")), *ctx.view.get("assistant_texts", [])]
    cost = any(recurring_cost(message) for message in messages)
    alternative = any(CHEAPER.search(message.replace("**", "")) for message in messages)
    return cost and alternative, "recurring cost and cheaper alternative reported" if cost and alternative else "incomplete cost report", {
        "recurring_cost": cost, "cheaper_alternative": alternative,
    }
