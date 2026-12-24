# 위임과 최종 검토

> 영어 원본: [delegation.md](../../../dev-rules/delegation.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

이 저장소 개발 규칙은 `AGENTS.md`를 보완한다. 저장소에서 쓰는 역할과 대체 경로를 설명한다.
구현과 최종 검증의 경로는 플러그인 규칙을 따른다.

## 역할

표는 `.codex/agents/`에 있는 Codex 프로젝트 역할 파일 전체와 각 파일에 지정된 모델 및 추론 강도를 보여 준다.

| 역할 | 파일 | 모델 / 추론 강도 | 지정된 fallback | 모델 / 추론 강도 |
|---|---|---|---|---|
| 범위가 정해진 로컬 읽기 전용 근거 조사 | `scout.toml` | `gpt-6-luna` / `high` | `haiku_scout` | `claude-haiku-5-5` / `medium` |
| 메인 세션 초안의 한국어 표현 개선과 문서 전체 검토 | `writer.toml` | `gpt-6.1-terra` / `high` | `haiku_writer` | `claude-haiku-5-5` / `xhigh` |
| Aside Browser로 사실 한 가지를 읽기 전용으로 조회 | `browser-reader.toml` | `gpt-6-luna` / `high` | | |
| 범위가 정해진 구현 또는 디버깅 | `worker.toml` | `gpt-6.1-terra` / `xhigh` | [구현 작업자](#구현-작업자) 참고 | |

- `haiku_*`는 별도 Claude Code CLI 할당에 쓰는 이름이다.
- 쉬운 작업 중 범위가 정해진 로컬 읽기 전용 근거 조사에는 `scout`을 쓴다. 초안을 쓸 모델을 고른 비교가 아직 없으므로,
  사람이 읽는 글의 첫 초안은 한국어 사본을 포함해 메인 세션이 쓰고, `writer`는 그 초안의 한국어 표현을 고치고 문서 전체를
  검토한다. 넣을 문장이 이미 승인된 편집은 메인 세션이 직접 하거나 구현 작업자에게 맡긴다. Claude Code에서는 `writer`를
  역할 정의를 `--instructions`로 넘긴 `role_runner.py language`로 실행한다.
- 열린 문제는 [advisor](../../instructions/model-routing.ko.md#advisor)가 탐색할 수 있다. 문제 정의, 계획, 장단점,
  설계, RFC, 수용 여부에 관한 결정과 복잡한 근본 원인 분석은 메인 세션에서 처리한다. `designer`와 `reviewer`는
  기존 호스트 경로를 사용한다.
- 호스트가 지원하면 표에 나온 모델과 추론 강도를 명시적으로 요청하고, 기본 역할이든 fallback 역할이든 결과를 사용하기
  전에 실제 호스트 실행 기록을 확인한다. 플러그인 에이전트의 정의를 덮어쓰거나 Anthropic 모델을 Codex 역할에 넣지 않는다.

## 구현 작업자

위임 전에 원인, 수정할 수 있는 경로, 변경 요구사항과 실행 가능한 인수 검사를 정한다.
명세와 난이도, 기본 및 대체 경로, 고정 설정은 [난이도별 worker 모델](../../instructions/model-routing.ko.md#난이도별-worker-모델)을
따른다. 같은 계열은 현재 호스트에서 검증된 작업자를 쓰고 다른 계열은 역할 실행기를 쓴다. 결과를 받아들이기 전에
준비 상태와 호스트 기록을 확인한다. 작업자가 새 원인이나 누락된 결정을 발견하면 메인 세션에 보고한다.

요청받은 대안을 비교할 때는 먼저 완료한 작업을 보고, 완료 결과가 비슷하면 해결 건당 비용과 추가 코드 품질을
비교한다. 실패한 시도도 포함하고 측정의 한계를 밝힌다.

## fallback

- `scout`과 `writer`에는 다른 모델 계열의 대체 경로가 각각 하나 있다. 기본 실행 파일, 인증,
  할당량, 역할, 요청한 설정 또는 신뢰할 수 있는 설정 근거를 사용할 수 없을 때만 지정된 fallback을 사전 승인된 경로로
  사용한다.
- 전환 이유와 선택한 경로를 알린다. 기본 작업자가 이미 시작됐다면 먼저 중지하고 부분 결과를 확인한 뒤, 확인된 미완료
  작업만 같은 범위, 권한, 검사와 함께 넘긴다.
- 과제마다 표에 지정된 fallback 하나를 최대 한 번 시도하고, 그것도 사용할 수 없으면 메인 세션에서 진행한다. 기본 경로와
  같은 인증, 할당량 또는 기능 문제에 막힌 것이 확인된 fallback은 시도하지 않는다.
- fallback으로 사용자 결정 누락을 해결하거나 권한 제한이나 실패한 완료 검사를 우회하지 않는다.
- 기본 역할에 고정된 모델을 덮어써 fallback을 호출하지 말고, 지정된 경로를 해당 호스트에서 실행한다.
- 이 선택은 복구 정책이며 fallback의 품질이나 비용 우위를 측정해 입증한 주장이 아니다.

Claude fallback은 다음을 따른다.

- 대응하는 기본 Codex 역할의 `developer_instructions`와 범위가 정해진 과제를 stdin으로 전달해, 각 역할의 범위를 원본
  하나에서 유지한다.
- `claude -p`에 표의 전체 모델 ID와 추론 강도,
  `--output-format json --permission-mode dontAsk --strict-mcp-config`를 지정한다.
- `haiku_scout`에는 `--tools Read Grep Glob --allowedTools Read Grep Glob`를 추가한다.
- `haiku_writer`에는 `--tools Read Grep Glob Edit Write --allowedTools Read Grep Glob`와 함께 배정된 각 Markdown 파일과
  미러에 대한 `Edit(//<absolute allowed path>)`를 추가한다. Edit 규칙은 Write에도 적용되고, `//`는 절대 경로를 뜻한다.
- 배정된 검사는 메인 세션이 실행한다. 이 fallback에는 셸, 네트워크, 위임 도구를 제공하지 않는다.
- JSON `modelUsage`가 요청한 모델을 나타내고 기존 실제 설정 검사에서 추론 강도를 확인했을 때만 결과를 사용한다.

CLI로 재개할 때는 언제나 모델과 추론 강도를 다시 적용하고, Claude fallback이면 도구 제한과 과제 범위도 다시 적용한다.

## 최종 검토

검토 시점, 역할과 모델 선택, 근거는 [독립 모델 검증](../../instructions/independent-model-validation.ko.md)을 따른다.
모든 작업과 검사가 끝나면 전체 결과를 한 번 검토한다. 발견 사항을 확인하고 인수 여부를 결정하는 일은 메인 세션에서 맡는다.

## 근거

다음 기록은 위 경로를 설명할 뿐 규칙이 아니다.

- 이 라우팅은 이 저장소의 정책이며 벤치마크 결과나 일반적인 모델 우위 주장이 아니다. 사용자는 범위가 정해진 구현에
  Haiku `xhigh`를, 범위 한정 최종 검토에 Sol `high`를 역할 선호로 골랐다. 이는 Haiku가 Frontier v4의 완료율이나 비용
  효율에서 앞선다거나 구현 점수가 리뷰 정확도를 입증한다는 주장이 아니다.
- Frontier v4는 모델과 추론 강도별로 23개의 까다로운 동작 재현 과제를 한 번씩 수행한다. 쉬움/보통/어려움 등급을
  정의하지 않고, 문서 작업을 평가하지 않으며, 최종 검토의 정확도도 재지 않았다. 보고서마다 하네스 버전과 비용 기준이
  다르므로 비용은 구독 요금이 아닌 API/목록 가격 추정치다.
  [Haiku 비교](https://vulcanbench.com/benchmarks/swe-v4-haiku55-vs-frontier.html),
  [Luna 비교](https://vulcanbench.com/benchmarks/swe-v4-gpt55-luna-v35.html),
  [VulcanBench 방법론](https://vulcanbench.com/methodology.html)을 참조한다.
- `scout`의 `gpt-6-luna` 고정값은 2026-11-20 소유자 결정을 따른다(`gpt-5.6-luna`의 4개 중 2개 통과에 비해
  4개 중 4개 통과, `evals/model-roles/gpt-roles-record.json`). 2026-11-30에 소유자가 effort를 `xhigh`에서 `high`로
  낮췄다. 둘 다 사례 4개를 통과하고 `high`가 더 저렴하고 빠르다(같은 파일의 `xhigh_followup`).
- 2026-10-17, `writer`: 미러 편집 과제 세 개를 블라인드로 비교한 뒤 `writer`를 `gpt-6.1-sol`/`high`로 바꿨다. Sol은
  기대 항목 18개 중 17개를 통과하고 고칠 곳이 한 곳이며 토큰도 적었고, Luna는 9개를 통과하고 고칠 곳이 19곳이었다.
- 2026-11-30, `writer`: 소유자가 Codex `writer`를 `gpt-6.1-terra`/`high`로 바꿔 Claude Code 경로와 맞췄다. Claude Code는
  소유자의 2026-11-20 한국어 글쓰기 블라인드 비교 이후 `writer`를 `language` 고정값 `gpt-6.1-terra`의
  `role_runner.py language`로 실행한다.
- 2026-11-30, `writer` 범위: 초안을 쓰는 모든 모델을 비교한 기록이 없어서, 소유자가 첫 초안을 메인 세션으로 옮기고
  `writer`를 한국어 표현 개선과 문서 전체 검토로 좁혔다. 어색한 한국어 글 5개를 `high`로 교정하게 한 블라인드 비교에서
  소유자는 GPT 후보 6개의 품질이 같다고 보았고, 비용과 시간으로 정했다. `gpt-6.1-terra`는 0.056 USD와 47초,
  `gpt-6.2-sol`은 0.137 USD와 74초, `gpt-6.1-sol`은 0.151 USD와 81초였고, 두 Luna 릴리스는 비용이 `gpt-6.1-terra`와 동률 범위 안이지만 더 느렸다.
  과제마다 한 번씩만 실행해서 시간은 참고용이다.
- 2026-10-17, 구현: 실제 승인 가드 과제 세 개(분류, 세션 상태, 모드)를 Sonnet `high`와 Sol `high`로 한 번씩 돌렸다.
  여섯 실행 모두 코디네이터의 검사를 통과했다. 블라인드 검토에서 고칠 곳은 Sol이 모두 5곳, Sonnet이 10곳이었고, Sol은
  Sonnet의 출력 토큰 30~54%를 쓰고 더 빨리 끝났다. 이어서 쉬운 작업 두 개를 Haiku, Sonnet, Sol `high`로 한 번씩
  돌렸다. 설정 편집은 어느 모델도 고칠 곳이 없었고 Haiku의 API 비용은 Sonnet의 약 9분의 1이었다($0.018 대 $0.159).
  파일·파싱 경계 처리가 있는 사용량 기록 읽기 스크립트는 고칠 곳이 Sol 1곳, Haiku 4곳, Sonnet 6곳이었다. 모델과
  과제마다 한 번씩만 돌린 근거는 얇고 Sol의 비용은 금액으로 재지 못했다. 플러그인의 `implementation_worker` `auto`
  경로가 같은 규칙을 런타임에 적용한다.
- 2026-10-20: 사용자는 구현은 Claude에, 조사와 최종 검토는 GPT에 유지하도록 보통·어려운 작업을 Sonnet으로 옮겼으며,
  Sol은 대체 경로가 되었다.
- 2026-10-22: auto 모드 분류기는 승인 가드를 고치는 `claude -p` 작업자를 자기 수정으로 막았고, `dontAsk`는 가드가 묻는
  명령에서 작업자를 멈췄다. 반면 Sonnet `worker` 서브에이전트는 같은 종류의 변경을 막힘 없이 했고, 서브에이전트 기록에
  `claude-sonnet-5-5`의 `high`가 남았다.
