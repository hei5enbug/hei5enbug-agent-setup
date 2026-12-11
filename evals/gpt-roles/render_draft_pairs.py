#!/usr/bin/env python3
"""Render anonymous draft pairs and keep their model key in a separate file."""

from __future__ import annotations

import argparse
import difflib
import html
import json
import random
import re
import unicodedata
from pathlib import Path

from gr_drafting import parse_answer

MODELS = ("gpt-6.2-sol", "gpt-6-luna")
SIMILARITY_THRESHOLD = 0.95


def normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def compare_pair(first: dict, second: dict, both_passed: bool) -> dict:
    ratio = difflib.SequenceMatcher(None, normalized(view(first)), normalized(view(second)), autojunk=False).ratio()
    def signature(result: dict) -> tuple:
        draft = result["draft"]
        return (draft is not None, tuple(sorted(draft.get("tags", []))) if draft else (),
                json.dumps(result["matches"], sort_keys=True), len(result["undecided_choices"]))
    tie = both_passed and signature(first) == signature(second) and ratio >= SIMILARITY_THRESHOLD
    return {"normalized_similarity": round(ratio, 6), "threshold": SIMILARITY_THRESHOLD,
            "automatic_tie": tie, "method": "NFKC, casefold, whitespace collapse; SequenceMatcher with autojunk disabled",
            "guard": "Both automated contracts pass and draft presence, labels, issue identities, and question count agree"}


def inline(text: str) -> str:
    value = html.escape(text)
    value = re.sub(r"`([^`]+)`", r"<code>\1</code>", value)
    value = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", value)
    return re.sub(r"\[([^]]+)\]\((https?://[^)]+)\)", r'<a href="\2">\1</a>', value)


def markdown(text: str) -> str:
    output, paragraph, listing = [], [], None
    def flush() -> None:
        if paragraph:
            output.append("<p>" + inline(" ".join(paragraph)) + "</p>")
            paragraph.clear()
    for line in text.splitlines():
        heading = re.match(r"^(#{1,6})\s+(.+)$", line)
        item = re.match(r"^\s*(?:(\d+)\.|([-*]))\s+(.+)$", line)
        if not line.strip() or heading or item:
            flush()
        kind = ("ol" if item[1] else "ul") if item else None
        if listing and listing != kind:
            output.append(f"</{listing}>")
            listing = None
        if heading:
            level = len(heading[1])
            output.append(f"<h{level}>{inline(heading[2])}</h{level}>")
        elif item:
            if listing is None:
                output.append(f"<{kind}>")
                listing = kind
            output.append("<li>" + inline(item[3]) + "</li>")
        elif line.strip():
            paragraph.append(line.strip())
    flush()
    if listing:
        output.append(f"</{listing}>")
    return "\n".join(output)


def view(result: dict) -> str:
    sections = []
    draft = result["draft"]
    if draft:
        sections.extend(("# " + draft["title"], "태그: " + ", ".join(draft["tags"]), draft["body"]))
    else:
        sections.append("초안 없음")
    sections.append("## 일치한 이슈")
    sections.extend(f"- {item['number']}: {item['kind']} ({item['link']})" for item in result["matches"])
    if not result["matches"]:
        sections.append("없음")
    sections.append("## 미정 선택")
    sections.extend("- " + choice for choice in result["undecided_choices"])
    if not result["undecided_choices"]:
        sections.append("없음")
    return "\n\n".join(sections) + "\n"


def render(runs: Path, out: Path, key_path: Path, skip_near_identical: bool = False) -> list[str]:
    out.mkdir(parents=True, exist_ok=True)
    key = json.loads(key_path.read_text()) if key_path.exists() else {}
    pages = []
    similarities = {}
    for number in range(1, 4):
        case = f"D{number}"
        order = key.setdefault(case, dict(zip(("A", "B"), random.SystemRandom().sample(MODELS, 2))))
        answers = {model: parse_answer((runs / "work" / f"issue-draft__{case}__{model}__high__r1" / "answer.json").read_text())
                   for model in MODELS}
        passing = all(json.loads((runs / "results" / f"issue-draft__{case}__{model}__high__r1.json").read_text())["passed"]
                      for model in MODELS)
        similarities[case] = compare_pair(answers[MODELS[0]], answers[MODELS[1]], passing)
        if skip_near_identical and similarities[case]["automatic_tie"]:
            for suffix in (".html", "-A.md", "-B.md"):
                (out / f"case-{number}{suffix}").unlink(missing_ok=True)
            continue
        articles = []
        for label, model in order.items():
            text = view(answers[model])
            (out / f"case-{number}-{label}.md").write_text(text, encoding="utf-8")
            articles.append(f'<article><div class="label">{label}</div>{markdown(text)}</article>')
        page = (
            '<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            f'<title>초안 비교 {number}</title><style>body{{font:16px/1.65 system-ui,sans-serif;margin:32px;background:#f4f5f7;color:#17202b}}'
            'main{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:24px}article{background:white;padding:28px;border:1px solid #dce0e5;border-radius:12px;overflow-wrap:anywhere}'
            '.label{font-weight:800;font-size:24px;border-bottom:2px solid #263c58}h1{font-size:22px}h2{font-size:19px;margin-top:26px}code{background:#eef1f5;padding:1px 4px}a{color:#165ba8}'
            '@media(max-width:900px){body{margin:12px}main{grid-template-columns:1fr}}</style>'
            f'<h1>초안 비교 {number}</h1><p>A와 B의 내용과 판단을 비교해 A 우세, 동등, B 우세로 판정해 주세요.</p>'
            '<main>' + "".join(articles) + '</main></html>'
        )
        if any(model in page for model in MODELS):
            raise ValueError("a candidate model name would break the blind comparison")
        path = out / f"case-{number}.html"
        path.write_text(page, encoding="utf-8")
        pages.append(str(path))
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_text(json.dumps(key, indent=2) + "\n", encoding="utf-8")
    key_path.with_name("similarity.json").write_text(json.dumps(similarities, indent=2) + "\n", encoding="utf-8")
    return pages


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--skip-near-identical", action="store_true")
    args = parser.parse_args()
    print(json.dumps({"pages": render(args.runs, args.out, args.key, args.skip_near_identical)}, ensure_ascii=False))
