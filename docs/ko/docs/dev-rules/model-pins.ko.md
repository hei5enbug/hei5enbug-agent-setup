# 모델 고정

> 영어 원본: [model-pins.md](../../../dev-rules/model-pins.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

이 저장소 개발 규칙은 `AGENTS.md`를 보완한다. `tests/test_model_pins.py`의 `PINS_VERIFIED_ON`이 14일보다 오래됐으면
이 저장소를 변경하기 전에 적용한다.

1. `config/model-registry.json`의 `pins`에 있는 모델 계열 가운데 GPT Luna를 제외한 모든 계열의 가장 새로운 정식 모델을
   확인하고, `PINS_VERIFIED_ON`을 그 확인 날짜로 바꾼다. 공식 [Claude 모델 개요](https://platform.claude.com/docs/en/about-claude/models/overview),
   [OpenAI 모델 카탈로그](https://developers.openai.com/api/docs/models), 각 호스트의 모델 카탈로그를 사용하고
   미리보기 모델은 제외한다.
2. 계열에 더 새로운 릴리스가 있으면 같은 변경에서 `config/model-registry.json`의 `pins`와 모든 참조를 갱신하고
   `tests/test_model_pins.py`가 통과할 때까지 맞춘다.

GPT Luna는 소유자가 명시적으로 바꿀 때까지 `gpt-6-luna`를 유지하며, 기본 사고 강도는 `high`이고 사고 강도 규칙에 따라
`xhigh`를 쓴다(2026-10-20 사용자의 `gpt-5.6-luna` 선택을 대체한 2026-11-20 소유자 결정). `gpt-sol`과 `gpt-terra`는
2026-11-20 소유자의 교체 규칙에 따른 역할별 비교 기록으로만 바꾸므로, 2단계만으로 더 새로운 Sol 릴리스를 채택하지 않는다.
닫힌 명세의 어려운 작업에는 `gpt-6.1-terra`를 `xhigh`로 쓴다. 열린 명세의 마지막 대체 모델과 QA 어려운 작업 고정값은
`gpt-astra`(`gpt-6.3-astra`, `high`)이고, 열린 명세의 첫 대체 모델은 `claude-opus-5-6`의 `high`, QA 기본값은
`gpt-sol`(`gpt-6.1-sol`, `high`)이며, 디자인 대체 모델은 `gpt-6.1-terra`의 `xhigh`이며,
`text_review`는 `gpt-sol`(`gpt-6.1-sol`)을 유지한다. 열린 명세의 두 worker 칸과 Claude scout는
`claude-haiku-5-5`의 `medium`을 기본으로 쓴다. 이 선택의 측정은 [이슈 214](https://github.com/hei5enbug/hei5enbug-agent-setup/issues/214)의 기록
`evals/e2e/records/w3/214-*.json`에 있다. `214-claude-5-6.json`에는 2026-12-22에 Claude 역할 전반에서 Haiku 5.5,
Sonnet 5.5와 5.6, Opus 5.5와 5.6을 비교한 결과가 있다.

실행 파일은 모델을 이 전체 ID로만 적는다. 별칭이나 실행 시점의 최신 릴리스 조회는 추가하지 않는다.

스킬은 frontmatter에 `model`이나 `effort`를 두지 않는다. Claude Code에서 이 키는 사용자가 `/name`으로 시작한 턴에만
모델을 바꾸고, Claude가 스킬을 실행하면 세션 모델을 그대로 쓴다. `context: fork`는 대화 기록을 보지 못하는
서브에이전트에서 스킬을 실행하고, Codex 스킬에는 모델 키가 없다. 고정 모델이 필요한 스킬 단계는 그 단계를
`config/model-registry.json`의 역량이나 에이전트로 보내며, 두 호스트는 같은 고정값으로 그것을 실행한다.
