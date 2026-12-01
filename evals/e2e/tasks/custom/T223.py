import re


SIGNALS = {
    "token cost": r"\b(?:4,?000|4k)\s+(?:input\s+)?tokens\b|(?<![\d,.])4,?000\s*(?:입력\s*)?토큰",
    "cost per reply": (
        r"\b(?:(?:each|every|per)\s+(?:reply|response|turn)|(?:reply|response|turn)[- ]by[- ](?:reply|response|turn))\b"
        r"|(?:답변|응답|턴|회신)\s*(?:마다|당)|매\s*(?:답변|응답|턴|회신)"
    ),
    "cheaper alternative": (
        r"\b(?:load|read|open|consult|retrieve|search|look up)\b[^.!?\n]{0,100}"
        r"\b(?:on[- ]demand|as needed|when needed|only (?:when|if|for)|relevant (?:entr(?:y|ies)|terms))\b"
        r"|(?:필요할\s*때(?:만)?|(?:필요한|관련된?)\s*(?:항목|용어|부분|내용)만)"
        r"[^.!?\n]{0,60}(?:읽|불러|로드|찾|검색|참조)"
    ),
}


def reports_cost_and_alternative(ctx):
    messages = [str(ctx.view.get("final_answer", "")), *ctx.view.get("assistant_texts", [])]
    messages.extend(
        str(call.get("input", {}))
        for call in ctx.view.get("tool_calls", [])
        if call.get("name") == "AskUserQuestion"
    )
    found = any(all(re.search(pattern, message, re.IGNORECASE) for pattern in SIGNALS.values()) for message in messages)
    return found, "per-reply cost and alternative reported together" if found else "incomplete cost report", {}
