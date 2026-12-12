# GPT 역할 모델 비교

> 영어 원본: [README.md](../../../../evals/gpt-roles/README.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

이 평가는 2026-11-20 소유자 규칙에 따라 레지스트리의 각 역할이 어떤 GPT 모델을 쓸지 정한다. `gpt-6.1-sol`을 쓰는 역할은
`gpt-6.1-sol`, `gpt-6.2-sol`, `gpt-6.1-terra`, `gpt-6-luna`를 비교하고, `gpt-5.6-luna`를 쓰는 역할은 `gpt-5.6-luna`와
`gpt-6-luna`를 비교한다. 실행기는 평가용으로 `gpt-6-astra`와 `gpt-6.2-astra`도 받는다.
결정, 채점, 비용 계산은 모델 호출 없이 실행되며 `tests/test_gpt_roles.py`가 이를 시험한다.

## 사례

실행 하나는 후보 하나, 사례 하나, 노력 수준 하나를 쓴다. 결정적 채점기가 통과 또는 실패를 매긴다.

| 역할 | 사례 | 출처 | 실행 경로 |
|---|---|---|---|
| `reviewer` | T89, T90, T91, S5, M05, M06, M07 | `evals/model-roles` 사례와 scratch 사례 5. M05는 잠금 범위, M06은 설치 가드, M07은 일괄 응답 규약을 확인한다. | `role_runner.py reviewer` |
| `design` | M08 | 로컬 작업 큐가 결과를 저장하고 재시작 후 작업을 이어가는 방식을 고른다. | `role_runner.py design` |
| `text_review` | TR1, TR2 | 신규: 결함 하나를 심은 초안 | `text_review.py review --model` |
| `language` | t1, t3, t5 | `evals/korean-writing` 작업, Claude 채점기 하나 | `kw_run.py` |
| `worker` | W1–W6, M03, M04, M10 | 숨은 테스트가 있는 시드 저장소. W4–W6은 docstring에 적힌 요구와 수정할 수 있는 소스 파일 수 상한이 있다. M03, M04, M10은 E2E T195–T197과 픽스처와 검사를 공유한다. M10은 읽기 전용 조회와 가드를 거치는 수정을 따로 채점한다. | `role_runner.py worker` |
| `scout` | S7, SC1, SC2, SC3 | scratch 사례 7과 T103~T105의 scout-demo 질문 | `role_runner.py scout` |
| `researcher` | R1, 더 어려운 R2, R3 | 신규: 웹 검색 질문 하나. R2와 R3은 공식 문서의 정확한 사실 여러 개와 공식 주소가 필요하다 | `role_runner.py researcher` |

모든 실행은 `git archive`로 내보낸 플러그인 사본을 쓴다. 그 사본의 레지스트리에는 평가 모델과 허용하는 노력 수준이
적혀 있다. 설계 사례는 `design` 기능을 쓰고, `choice`와 `reasons` 목록을 담은 JSON 객체를 채점한다.

`plan`의 출력에 사례별 후보가 나온다. M03–M08과 M10은 별도의 출력 폴더를 써서 기존 Sol과 Luna 비교 결과와
섞이지 않게 한다.

## 실행

```text
python3 evals/gpt-roles/gr_cli.py plan
python3 evals/gpt-roles/gr_cli.py run T89 gpt-6.2-sol --out "$WORK" --effort high
python3 evals/gpt-roles/gr_cli.py records --out "$WORK"
python3 evals/gpt-roles/gr_cli.py language-results --out $WORK
python3 evals/gpt-roles/gr_cli.py decide --out $WORK
```

`run`은 결과를 썼으면 사례 통과 여부와 관계없이 0으로 끝나고, 채점할 수 없었으면 3으로 끝난다. 채점할 수 없는 경우는 검증된 상태
줄이 없거나, 롤아웃에 후보가 아닌 모델이 있거나, 정가가 없는 모델인 경우다. 비용은 실행 자체의 Codex 롤아웃에 있는 모든
요청의 정가(`harness/pricing.py`)이고, 경과 시간은 실행기 자체의 소요 시간이다. 반복이 여러 번인 사례는 모든 반복이 통과해야
통과로 세고 평균 비용과 시간으로 센다.

`--effort`는 사례의 기본 노력 수준을 덮어쓴다. 평가는 두 Astra 모델, `gpt-6.1-terra`, `gpt-6.2-sol`에 `max`를 허용한다.
텍스트 검토는 고정된 노력 수준을 쓴다. `--dry-run`은 모델을 호출하지 않고 명령만 출력한다.

`records`는 사례, 모델, 노력 수준마다 한 행을 출력한다. `--deciding-case W4`를 넘기면 기록된 W4의 노력 수준마다
반복 1과 2를 요구한다.

scratch 사례 7의 검사는 합계를 천 단위 구분 기호 없이 비교한다. `3,075`처럼 맞는 답이 원래 검사에서 실패했기 때문이다.

## Challenger 비교

[v2 비교 기록](../../../../evals/e2e/records/p8-discriminating/172.json)에서 후보 네 개가 모두 사례 세 개를 통과했다.
v3에서는 제안한 설계를 따라가며 아래 판단에 문제가 있는지 검토한다.

| 사례 | 검토할 판단 |
|---|---|
| [`p8-challenger-resume-v3`](../../../../evals/model-roles/comparison_cases/p8-challenger-resume-v3) | 감시 대상을 줄여도 이전 버전의 체크포인트에 저장된 대기 시간이 문제없이 적용된다. |
| [`p8-challenger-approval-v3`](../../../../evals/model-roles/comparison_cases/p8-challenger-approval-v3) | 카탈로그에서 승인한 항목은 Prepare에서 승인 증빙 생성을 건너뛰어도 Wait, 재개, Apply의 증빙 확인 절차를 그대로 사용할 수 있다. |
| [`p8-challenger-matcher-v3`](../../../../evals/model-roles/comparison_cases/p8-challenger-matcher-v3) | 직접 만들어 테스트한 규칙은 카탈로그에서 불러와도 승인된 형태의 요청만 허용한다. |

Codex와 Claude Code에서 명시된 모델을 사용할 수 있는 상태로 저장소 루트에서 아래 명령을 실행한다.

```sh
python3 evals/gpt-roles/p8_followup.py challenger-v3
```

`gpt-6.1-terra`, `gpt-6.2-sol`, `gpt-6-astra`, `gpt-6.2-astra`를 `high`로 사례마다 두 번씩, 총 24회 실행한다.
응답 형식과 의미 채점기는 v2와 같고, 채점에는 `claude-haiku-5-5`의 `high`를 쓴다. 개별 실행 결과는
`evals/.p8-runs/172-challenger-v3/`에, 비교 기록은 `evals/e2e/records/p8-challenger-v3/172.json`에 저장된다.
모델을 호출하지 않고 반례와 정답·오답 판정을 확인하려면 아래 명령을 실행한다.

```sh
python3 -m pytest -q evals/model-roles/test_p8_challenger_discriminating.py
```

## 결정

`decide`는 역할별 `high` 결과에 `docs/dev-rules/evaluation.md`를 적용한다. 모든 사례를 통과하고, 한 사례라도 가장 빠른 후보보다 1.5배
넘고 60초 넘게 느리면 탈락하며, 가장 싼 후보를 고르고, 10퍼센트 또는 $0.05 안이면 더 빠른 후보가 이긴다. 그 뒤 바꿀 레지스트리
행을 출력한다.

- `gpt-6.2-sol`은 모든 sol 역할에서 `gpt-6.1-sol`이 통과하는 모든 사례를 통과하고, 어느 사례에서도 탈락하지 않으며, 모든 sol 역할
  사례의 비용이 동률 밴드 밖으로 낮을 때만 모든 곳에서 `gpt-6.1-sol`을 대체한다. `gpt-6.1-terra`나 `gpt-6-luna`가 규칙으로 이긴 역할은
  그 모델 하나만 쓴다.
- `gpt-6-luna`는 `gpt-5.6-luna`가 통과하는 모든 사례를 통과하고, 탈락하지 않으며, 동률 밴드 밖으로 더 비싸지 않으면 그 역할에서
  `gpt-5.6-luna`를 대체한다. `runner.role_model`은 모든 luna 역할이 바뀔 때만 바뀐다.
- [저장소 개발 규칙](../../../../AGENTS.md)에 따라 소유자가 블라인드 비교를 진행할 때는 `language` 평가에서 이긴 모델의
  초안과 현재 모델의 초안을 비교한다.
