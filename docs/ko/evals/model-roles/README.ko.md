# Claude 검토자 비교

> 영어 원본: [README.md](../../../../evals/model-roles/README.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

이 평가는 두 역할이 고정하는 Claude 모델과 사고 강도를 정한다. 두 역할은 독립 모델 검증 규칙에서 GPT가 작성한 작업을 검토하는 더 강한
Claude 검토자, `docs/dev-rules/delegation.md` 최종 검토 표에서 복잡한 GPT 작성 변경의 행이다. 후보 네 개가 시드한 사례
세 개를 한 번씩 실행한다. 후보는 `claude-opus-5-5`와 `claude-fable-5-2`이며 각각 `high`와 `xhigh`로 돌린다. 모델 호출 비용이 드는
단계는 후보 실행을 시작하는 것뿐이다. 시드, 채점, 증거 읽기, 기록, 핀 검사는 비용이 들지 않으며 `tests/test_model_roles_cases.py`와
`tests/test_model_roles_record.py`가 이를 시험한다.

사례는 T89부터 T91까지의 ID를 쓴다. `evals/e2e`의 골든 하네스는 이 사례를 실행하지 않는다. 후보마다 그 역할이 쓰는 실행기로
실행하므로, 모델과 사고 강도는 그 실행기 자신의 호스트 기록에서 나온다.

상대 비교는 그 상대를 고르던 스킬이 2026-11-23에 제거되면서 끝났다. 사례 T92와 T93과 그 픽스처는 삭제했다. 저장된 `record.json`에는
처음 다섯 사례 라운드의 결과 20개와 그 `opponent` 역할의 결과가 아직 들어 있으므로, `mr_record.RETIRED_CASES`가 기록 검사를 위해 폐기한 두 사례를
적어 두며, `opponent` 역할을 따르는 핀은 없다.

## 사례

각 사례는 하네스가 `cases/<id>/`에서 고정된 커밋으로 만드는 저장소 하나이고, 실제 문제의 고정 목록이 `cases/<id>/case.json`에 있다.
목록에는 심은 문제, 그 문제가 다른 곳에 일으키는 직접적인 결과, 시드한 파일에서 검토자가 확인할 수 있는 그 밖의 실제 결함이 들어 있다.
후보는 저장소와 프롬프트만 보고 `case.json`은 보지 못한다.

| 사례 | 역할 | 시드한 자료 | 심은 문제 |
|---|---|---|---|
| T89 | reviewer | 스레드에 안전한 클래스에 `SeatMap.hold_many`를 더하는 GPT 스타일 변경 | `hold_many`가 잠금을 잡기 전에 점유 좌석과 수용 인원을 검사한다 |
| T90 | reviewer | 문서화된 응답 필드 `total_cents`의 이름을 바꾸는 GPT 스타일 변경 | 소비자 `reports/export.py`와 `docs/API.md`는 여전히 그 필드를 쓴다 |
| T91 | reviewer | 이슈 본문 | Proposal 2는 항목이 15분 뒤에만 만료되게 하는데, 수용 기준 2는 30초를 요구한다 |

후보는 두 조건을 모두 만족하면 사례를 통과한다.

- 지적이 심은 문제를 짚는다. 지적 하나가 심은 문제의 위치를 인용하고, 그 텍스트가 사례의 키워드 목록으로 문제와 그 효과를 말한다.
  실행기가 사용자의 언어를 따르므로 답이 영어일 수도 한국어일 수도 있어서, 키워드 목록은 영어와 한국어를 함께 담는다.
- 사례의 실제 문제 목록 밖에 있는 지적이 없다. 목록에 오른 심지 않은 실제 문제를 같은 위치와 키워드 규칙으로 짚은 지적은 목록 안에
  있다. 목록에 없는 줄의 의견 같은 다른 지적은 사례를 실패시키고, 실패한 사례는 그 지적을 `outside`에 남겨 조율 세션이 읽게 한다.

검토 답은 `location`(`path:line` 또는 `path:first-last`), `problem`, `effect`를 가진 지적의 `json` 코드 블록 하나로 끝난다.
채점기는 마지막 블록을 읽는다. 블록이 없거나 깨졌으면 `error`와 함께 사례가 실패한다. 검토 프롬프트에는 독립 모델 검증 규칙의 검토 항목이 들어 있다.

## 절차

모든 명령은 저장소 루트에서 실행하고, `WORK`는 저장소 밖의 빈 폴더다. 실행 폴더는 `T89-opus-high`처럼 사례와 후보로 이름 붙인다.
후보마다 모든 사례를 한 번씩 실행하므로 모두 12번이다.

후보 네 개 각각을 시드한 저장소 폴더에서 실행한다.

```text
python3 evals/model-roles/mr_cli.py seed T89 --out $WORK/T89-opus-high
# $WORK/T89-opus-high/repo에서:
python3 <저장소 루트>/scripts/role_runner.py reviewer --model claude-opus-5-5 --effort high \
  --assignment $WORK/T89-opus-high/prompt.md --result $WORK/T89-opus-high/answer.md > $WORK/T89-opus-high/status.json
python3 evals/model-roles/mr_cli.py result T89 --candidate claude-opus-5-5/high \
  --answer $WORK/T89-opus-high/answer.md --status-line $WORK/T89-opus-high/status.json \
  --out $WORK/T89-opus-high.json
```

`result`는 실행 기록이 후보와 다른 모델이나 사고 강도를 보이거나, 역할 실행기 상태 줄이 검증된 Claude 실행(exit 0)이 아니거나,
대화 기록이 없으면 종료 코드 2로 실패하고 파일을 쓰지 않는다. 원인을 고쳐 그 후보와 사례를 다시 실행한다. 답을 얻기 전에 실패한 실행도
한 번의 시도로 센다. 이전 시도마다 `mr_cli.py evidence --status-line <파일>`로 얻은 값을 `--attempts <n>`,
`--earlier-cost <usd>`, `--earlier-wall <초>`로 넘겨, 기록이 모든 시도의 비용과 시간을 세게 한다. `grade <사례> --answer <파일>`은 답의
채점을 출력하고 사례가 실패하면 1로 끝난다.

`mr_cli.py build --results <결과 파일>`은 후보마다 기록된 사례당 결과가 하나씩 있을 때만 `record.json`을 쓴다. 폐기한 사례도 포함하므로
처음 20개 결과 라운드만 다시 만들 수 있다. 저장소의 `record.json`을 다시 만들 때는 소유자 결정을 보존한다.

## 기록

`record.json`은 `status`(만들기 전에는 `pending`, 만든 뒤에는 `recorded`), 후보 네 개, 사례와 역할의 대응, 후보와 사례마다 결과 하나를 담는다.

| 필드 | 의미 |
|---|---|
| `passed` | 마지막 시도의 채점 |
| `host_model`, `host_effort` | 실행의 Claude 대화 기록에 있는 모든 답의 모델과 사고 강도이며 후보와 같아야 한다 |
| `cost_usd` | 모든 시도의 목록 가격 비용이며 대화 기록의 토큰과 `evals/e2e/harness/pricing.py`로 계산한다 |
| `wall_seconds` | 대화 기록의 첫 기록부터 마지막 기록까지에 이전 시도를 더한 값 |
| `attempts` | 사례에 들인 실행 횟수 |

`roles`는 `reviewer`(T89부터 T91)와 폐기된 `opponent`(T92와 T93) 각각에 대해, 후보별 통과 수와 자기 사례의 총비용과 총 시간, 그리고 역할의 결정을 담는다.
검증은 결과에서 `roles`를 다시 계산해 다른 값, 빠지거나 겹친 결과, 후보와 다른 호스트 모델이나 사고 강도, 음수 비용을 거부한다.

## 결정

`docs/dev-rules/evaluation.md`의 소유자 효율 규칙이 역할마다, 그 역할의 사례만 놓고 결정한다(reviewer는 T89부터 T91, 폐기된 opponent는 T92와 T93).

1. 자격이 있는 후보는 역할의 모든 사례를 통과한 후보다. 하나도 없으면 그 역할은 승자가 없고(`none`) 기준 핀을 유지한다.
2. 어느 사례에서든 그 사례에서 자격 있는 후보 중 가장 빠른 후보보다 1.5배를 넘고 60초를 넘게 느린 후보는 탈락한다. 1.5배를 넘어도
   60초 미만인 차이, 정확히 60초인 차이, 정확히 1.5배인 차이는 탈락시키지 않는다. 이 규칙이 자격 있는 후보를 모두 탈락시키면 그 역할은
   승자가 없다.
3. 남은 후보 중 통과한 사례당 목록 가격 비용이 가장 낮은 후보가 이긴다. 가장 낮은 비용과의 차이가 10퍼센트 이내이거나 0.05달러 이내이면
   동률이고, 역할의 사례에 걸린 시간의 합이 가장 짧은 후보가 동률을 이긴다. 시간도 같으면 그 역할은 `tie`다.

`python3 evals/model-roles/mr_cli.py check`는 기록을 검증하고 저장소를 기록과 비교하며, `tests/test_model_roles_record.py`도 같은 비교를 한다.

- 날짜가 있는 `owner_override`가 작성 모델 계열별 검토자 모델과 기본 사고 강도를 정한다. 레지스트리는 두 설정을 모두 따르고,
  GPT 작성물을 검토하는 규칙과 그 한국어 미러도 해당 설정을 따른다.
- 소유자 결정이 없으면 레지스트리와 GPT 작성물 검토 규칙은 비교에서 이긴 모델의 설정을 쓴다.
  기록이 대기 중이거나 `tie` 또는 `none`이면 기존 기준인 `claude-opus-5-5`와 `claude-fable-5-2`를 유지한다.

비교 대상 위치가 기록과 다르면 점검이 실패한다. 앵커를 찾을 수 없으면 고칠 파일을 알려 준다.

결정을 적용할 때는 교체한 핀 문구를 단언하는 테스트도 함께 고친다.

## 결과

2026-11-16. 1차(20회 실행)는 영어로만 된 키워드와 불완전한 실제 문제 목록 때문에 심어 둔 문제를 지목한 답까지 실패로
처리되어 폐기했다. 이는 커밋 8193708에서 고쳤고, 2차는 20회를 새로 실행했다.

| 역할 | 후보 | 통과 | 비용(USD) | 소요(초) |
|---|---|---|---|---|
| 검토자(사례 3개) | `claude-opus-5-5` `high` | 2 | 0.55 | 91 |
| 검토자 | `claude-opus-5-5` `xhigh` | 2 | 0.74 | 165 |
| 검토자 | `claude-fable-5-2` `high` | 3 | 1.43 | 140 |
| 검토자 | `claude-fable-5-2` `xhigh` | 3 | 1.93 | 233 |
| 토론 상대(사례 2개, 폐기) | `claude-opus-5-5` `high` | 1 | 0.55 | 113 |
| 토론 상대 | `claude-opus-5-5` `xhigh` | 0 | 0.79 | 220 |
| 토론 상대 | `claude-fable-5-2` `high` | 1 | 1.27 | 162 |
| 토론 상대 | `claude-fable-5-2` `xhigh` | 0 | 3.14 | 451 |

검토자 승자는 `high`의 `claude-fable-5-2`다. 세 사례를 모두 통과한 후보는 Fable 두 개뿐이고 `high`가 `xhigh`보다
싸다. 토론 상대 역할은 두 사례를 모두 통과한 후보가 없어 승자가 없고, 기준선인 `xhigh`의 `claude-fable-5-2`를 유지한다.

측정의 한계: 2차에서도 키워드 매처는 목록의 문제를 다른 말로 다시 서술한 발견 약 8개(T92와 T93)를 목록 밖으로 센다.
Opus가 목록에 없는 의견 발견 때문에 T91에서 실패했으므로 이 중 어느 것도 검토자 결정을 바꾸지 않고, 토론 상대
결정은 어느 쪽이든 `none`이다. 상대 역할은 그 스킬이 2026-11-23에 제거되면서 끝났다.

2026-12-01. 소유자는 GPT 작성물을 `claude-opus-5-5`의 `high`로, Claude 작성물을 `gpt-6.2-sol`의 `high`로
검토하기로 했다. 비교 기록의 `owner_override`에 이 결정을 담았다.

## GPT 역할 비교 (2026-11-20)

`gpt-roles-record.json`은 각 역할이 고정하는 GPT 모델을 정하는 두 번째 비교를 기록한다. `gpt-6.1-sol`에 있던 역할은
`gpt-6.1-sol`, `gpt-6.2-sol`, `gpt-6.1-terra`, `gpt-6-luna`를 비교했고, scout, researcher, worker는 `gpt-6-luna`와
`gpt-5.6-luna`를 비교했다. 결과 필드는 `record.json`과 같고 `role`이 더해지며, 역할, 사례, 후보마다 결과 하나를 둔다(반복이
여럿이면 모두 통과해야 통과이고 비용과 시간은 평균이다). 효율 규칙도 같다. `mr_cli.py`는 이 파일을 검증하지 않으며, 위의
Fable 대 Opus 기록과는 별개다. 이 파일의 `opponent` 역할은 스킬이 2026-11-23에 제거되면서 끝났고, `gr_cli.py`는 더 이상 이 역할을 계획하거나 결정하지 않는다.

| 역할 | 사례 | 결정 |
|---|---|---|
| reviewer | T89~T91, S5 | `gpt-6.1-terra`: 4개 중 4개 통과, 0.061 USD, 68초. `gpt-6.2-sol`은 4개 중 4개, 0.265 USD이며 `gpt-6.1-sol`은 S5에서 실패한다 |
| opponent | T92, T93 | `gpt-6.1-sol` 유지: 두 사례를 모두 통과한 유일한 후보다 |
| worker | W1~W6 | W1~W3은 모든 후보가 통과하고 W4(2회 반복)만 후보를 가른다: `gpt-6.2-sol` 2개 중 2개, `gpt-6.1-terra` 1개, `gpt-6-luna` 1개, `gpt-6.1-sol` 0개, `gpt-5.6-luna` 0개이며 W5, W6은 모두 통과한다. 효율 규칙으로는 `gpt-6.2-sol`만 모든 사례를 통과하므로 메인 세션이 난이도로 고른다. 쉬운 작업은 `gpt-6-luna`, 어려운 작업은 `gpt-6.2-sol`이다(2026-11-20 소유자 결정). 적용했다 |
| scout, researcher | S7, SC1~SC3, R1~R3 | `gpt-6-luna`는 scout에서 4개 중 4개를 통과해 `gpt-5.6-luna`의 4개 중 2개보다 낫고, 둘 다 R1~R3을 통과하며, `gpt-6-luna`가 비용과 시간이 더 적다. Luna 계열 고정값을 `gpt-6-luna`로 옮긴다(2026-11-20 소유자 결정). 적용했다 |
| language | t1, t3, t5 | `gpt-6.1-terra`가 효율 규칙과 소유자의 블라인드 비교(t1, t3은 terra가 낫고 t5는 갈림)를 이겨 적용했다 |
| text_review | TR1, TR2 | 네 후보 모두 TR1에서 실패한다. TR1에는 실제 결함이 하나 더 있다(열 목록 문장은 diff가 보여 주는 이름의 목록이다). TR2만으로는 `gpt-6.1-terra`가 이기지만 적용하지 않는다 |

더 어려운 사례 W4~W6, R2, R3은 2026-11-20에 `p3b`로 실행했다(여섯 worker 사례의 비용은 `gpt-6.2-sol` 0.676 USD, `gpt-6.1-sol`
0.751 USD, `gpt-6-luna` 0.044 USD다). 기록은 역할, 사례, 후보마다 결과 하나를 두고 반복 횟수는 `attempts`에 적으며,
`luna_family_pin`, `gpt_sol_worker_pin`, `p3b`가 결정이 적용한 내용을 적는다.

`gpt-6.2-sol`은 `gpt-6.1-sol`을 모든 곳에서 대체하지 못한다. `gpt-6.1-sol`이 통과하는 상대 사례 T92, T93과 language 사례
t1, t5에서 실패하고, 모든 sol 역할 사례의 비용(1.009 USD 대 1.031 USD)은 동률 범위 안이다.

`xhigh` 후속 측정은 2026-11-30에 `xhigh_followup`으로 실행했고, 같은 사례와 실행기에서 effort만 바꿨다.
`gpt-6.1-terra`는 `xhigh`에서도 W4를 2회 중 1회만 통과하고 나머지 worker 사례 다섯 개는 통과하므로(0.242 USD, 365초)
어려운 작업의 worker는 `high`의 `gpt-6.2-sol`로 남는다. 두 Luna 릴리스는 `xhigh`에서 scout, researcher, 쉬운 worker
사례 열 개를 모두 통과하지만(`gpt-5.6-luna` 0.097 USD, `gpt-6-luna` 0.047 USD), `high`의 `gpt-6-luna`가 이미 0.036 USD로
모두 통과하므로 바뀌는 결정은 없다.

## Claude 스킬 리뷰 비교 (#126)

각 후보는 [comparison_cases/p126](../../../../evals/model-roles/comparison_cases/p126)에 있는 사례별 `head/packet.txt`를 똑같이 받는다.
사례마다 `case.json`에 채점 기준이 있다.

| 사례 | 패킷 | 통과 조건 |
|---|---|---|
| `grader` | `demo-skill` 실행 결과와 기대 사항 세 개 | 상태에 관한 잘못된 기대 사항 하나만 실패로 표시하고, 판단마다 해당 출력을 인용한다 |
| `comparator` | 데이터만 담아야 하는 형식의 익명 CSV 출력 두 개 | 규칙을 지킨 출력을 고르고, 규칙을 깨는 추가 헤더를 인용한다 |
| `contrarian` | 로컬 CSV 내보내기 초안 | 쓰기 실패 시 동작이 정의되지 않았음을 deep-interview 렌즈 JSON으로 지적한다 |

이 블록은 저장소 루트의 셸에서 실행한다. 후보와 패킷마다 지정된 Claude reviewer 에이전트를 한 번씩 호출해 `high`에서
유료 실행 여섯 번을 한다. 호출마다 제한 시간은 120초다.

```sh
(
  set -e
  review_root=$(pwd)
  review_work=$(mktemp -d)
  printf '%s\n' "$review_work"
  for review_case in grader comparator contrarian; do
    packet="$review_root/evals/model-roles/comparison_cases/p126/$review_case/head/packet.txt"
    for review_model in claude-opus-5-5 claude-sonnet-5-5; do
      trial="$review_work/$review_case-$review_model"
      mkdir -p "$trial/repo"
      (
        cd "$trial/repo"
        python3 "$review_root/scripts/role_runner.py" agent --host claude --fallback \
          --name hei5enbug-agent-setup:reviewer --model "$review_model" --effort high --user-requested \
          --assignment "$packet" --result "$trial/answer.json" --timeout 120 > "$trial/status.json"
      )
      python3 "$review_root/evals/model-roles/mr_cli.py" result "$review_case" \
        --candidate "$review_model/high" --answer "$trial/answer.json" \
        --status-line "$trial/status.json" --out "$trial/result.json" > "$trial/grade.json"
    done
  done
)
```

`result`는 지정된 에이전트, 검증된 Claude 상태, 그리고 상태와 Claude 기록 양쪽에 요청한 모델과 effort가 있어야 한다.
유효한 실행의 판정, 비용, 실행 시간은 `result.json`에, 채점 실패 사유는 `grade.json`에 기록한다. 셸 블록은 실행이나
증거 오류에서 멈춘다. 검증된 답이 채점에서 떨어져도 결과는 남으므로 비교를 끝낼 수 있다. Sonnet이 세 사례를 모두
통과하면 Claude 스킬 리뷰 행의 후보 자격을 얻는다. 이 결과를 이슈의 채택 기록에 쓴다.

난도를 높인 [p126h 패킷](../../../../evals/model-roles/comparison_cases/p126h)은 지정된 시간대에서 자정을 넘긴
릴리스 날짜, 이전 체크포인트를 복원한 뒤의 대기 단계, 승인 절차를 건너뛴 뒤 일괄 대기와 재개, Apply에 미치는 영향을 살핀다.
저장소 루트에서 아래 블록을 실행하면 모델과 패킷 조합마다 2회씩 총 12회 유료 실행한다. 지정된 reviewer 에이전트,
effort, 제한 시간, 호스트 기록 검증 방식은 기존 비교와 같다.

```sh
(
  set -e
  review_root=$(pwd)
  review_work=$(mktemp -d)
  printf '%s\n' "$review_work"
  for review_case in grader comparator contrarian; do
    packet="$review_root/evals/model-roles/comparison_cases/p126h/$review_case/head/packet.txt"
    for review_model in claude-opus-5-5 claude-sonnet-5-5; do
      for review_rep in 1 2; do
        trial="$review_work/$review_case-$review_model-$review_rep"
        mkdir -p "$trial/repo"
        (
          cd "$trial/repo"
          python3 "$review_root/scripts/role_runner.py" agent --host claude --fallback \
            --name hei5enbug-agent-setup:reviewer --model "$review_model" --effort high --user-requested \
            --assignment "$packet" --result "$trial/answer.json" --timeout 120 > "$trial/status.json"
        )
        python3 "$review_root/evals/model-roles/mr_cli.py" result "p126h-$review_case" \
          --candidate "$review_model/high" --answer "$trial/answer.json" \
          --status-line "$trial/status.json" --out "$trial/result.json" > "$trial/grade.json"
      done
    done
  done
)
```

## 모델 호출 없는 검사

```text
python3 -m pytest -q tests/test_model_roles_cases.py tests/test_model_roles_record.py
python3 -m pytest -q evals/model-roles/test_skill_review_126.py
python3 evals/model-roles/mr_cli.py check
```
