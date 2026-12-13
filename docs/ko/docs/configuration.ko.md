# 설정

> 영어 원본: [configuration.md](../../configuration.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

이 문서는 플러그인 옵션, 호스트 설정 검사, 플러그인이 바꿀 수 있는 설정을 설명합니다.

## 호스트 설정

일부 호스트 설정은 승인 프롬프트를 늘리거나, 가드가 실행되지 못하게 하거나, 내장 서브에이전트가 실행되게 합니다.
`scripts/host_settings.py`는 이를 점검하고 호스트마다 짧은 허용 목록을 고칩니다.

```bash
python3 <plugin root>/scripts/host_settings.py check [--host claude|codex] [--json]
python3 <plugin root>/scripts/host_settings.py apply [--host claude|codex] [--json]
```

두 명령 모두 `--claude-dir`, `--codex-home`도 받습니다. 호스트는 기본적으로 명령을 실행하는 호스트입니다.
`check`는 읽기이며 아무것도 쓰지 않습니다. 문제마다 한 줄을 보고합니다.

- Claude Code: `defaultMode`가 `dontAsk`인 경우와 Bash나 MCP 도구에 적용되는 `permissions.ask` 규칙(최대 세 개 표시).
- Claude Code: `agent_guard`가 켜져 있는데 사용자 설정 파일의 `permissions.deny`에 `Agent(general-purpose)`, `Agent(Explore)`,
  `Agent(Plan)`, `Agent(claude)` 중 하나가 없는 경우.
- Claude Code: 유효한 `cleanupPeriodDays`가 3650보다 작거나 없어서 Claude Code가 그 일수(없으면 30일) 뒤에 세션 기록을 삭제하는 경우.
  관리형, 프로젝트 로컬, 프로젝트 공유, 사용자 설정 파일 중 정수를 정한 첫 파일의 값을 쓴다. 두 명령 모두 이 설정을 쓰지 않는다.
- `~/.codex/config.toml`에 `[features] hooks = false`(또는 폐기된 별칭 `codex_hooks = false`)가 있는 경우(양쪽 호스트).
  Codex는 훅을 기본으로 켜므로 키가 없는 것은 문제가 아닙니다. `plugin_hooks`는 Codex 0.170.0에서 제거되어 확인도 쓰기도 하지 않습니다.
- Codex만: 플러그인 훅이 확인되지 않은 경우(heartbeat 해시 불일치), `config.toml`이 올바른 TOML이 아닌 경우,
  `rules/hei5enbug.rules`가 없거나 읽을 수 없거나 구버전이거나 플러그인 소유가 아닌 경우, MCP 서버에 `prompt` 승인 모드가 없는 경우,
  `approval_guard`가 꺼져 있어 모드 단계를 건너뛴 경우, 가드가 다루는 MCP 도구에 읽기에도 묻는 도구별 `prompt`가 있는 경우.
- Codex만: 사용자 소유 `rules/*.rules` 파일에서 `kubectl get`, `helm list`, `az show`, `git status` 같은 읽기 접두에 대한
  `prompt`·`forbidden` 규칙.

`apply`는 이 허용 목록만 바꿉니다.

- Claude Code: `agent_guard`가 켜져 있는 동안 `Agent(general-purpose)`, `Agent(Explore)`, `Agent(Plan)`, `Agent(claude)` 중 빠진 항목을
  사용자 설정 파일(`~/.claude/settings.json`, 또는 `CLAUDE_CONFIG_DIR` 아래)의 기존 `permissions.deny` 항목 뒤에 덧붙입니다. 파일이나 키가
  없으면 만듭니다. 파일의 다른 내용은 지우거나 순서를 바꾸거나 다시 쓰지 않으며, JSON은 파일이 쓰던 들여쓰기로 저장합니다. 파일이 JSON 객체가
  아니거나 `permissions.deny`가 목록이 아니면 아무것도 쓰지 않고 그렇게 알립니다. 이 규칙은 Claude Code가 직접 적용하므로 mod가 로드되지
  않은 세션에서도, 플러그인이 쓴 뒤라면 유효합니다. Claude Code는 `subagent_type`을 생략한 호출이, 세션에 대체할 `general-purpose`
  서브에이전트가 없으면 `subagent_type is required`로 실패한다고 문서화합니다. `Agent(general-purpose)`에 대한 `permissions.deny`
  항목이 "없음"으로 치는지는 문서화하지 않았으므로 이 문서는 그에 대해 아무 주장도 하지 않습니다.
- Codex: 플러그인 소유 파일 `~/.codex/rules/hei5enbug.rules`: 플러그인 버전의 텍스트로 만들거나 갱신합니다. [승인 가드](approval-guard.ko.md#승인-가드)가
  쓰는 래퍼 스크립트에 대한 `prompt` 규칙을 담고 있습니다. 그 경로가 심볼릭 링크이거나 기존 파일에 플러그인 소유 헤더
  줄이 없으면 `apply`는 알리기만 하고 아무것도 쓰지 않습니다.
- Codex: `approval_guard`가 켜져 있는 동안 모든 `[mcp_servers.<name>]` 표의 `default_tools_approval_mode = "prompt"`와, 이미 다른
  모드를 지정한 도구별 표의 `approval_mode = "prompt"`. 그 줄만 고치며, 결과가 의도대로 파싱되지 않으면 아무것도 쓰지 않습니다.

`apply`는 기존 파일을 바꾸기 전에 `<file>.bak-hei5enbug-<YYYYMMDD>`로 복사해 두며, 하루에 한 번만 만듭니다. 바꾼 항목마다 한 줄을
출력하고, 두 번째 실행은 아무것도 바꾸지 않습니다. 사용자 소유 규칙 파일, 그 밖의 Claude Code 설정, 훅 신뢰는 절대 고치지 않습니다.

세션 시작 시 훅이 하는 일은 `host_settings` 옵션이 정합니다. `apply`(기본값)는 두 호스트 모두에서 먼저 `apply`를 실행해 바꾼 내용을 알리는
안내 한 줄을 추가하고, 이어서 `check`가 찾은 나머지 문제를 보고합니다. `report`는 보고만 합니다. 다른 값은 `apply`로 취급합니다.
Claude Code는 이 옵션을 `/config`에서 읽고, Codex는 `HEI5ENBUG_HOST_SETTINGS`에서 읽습니다.

## 기능 옵션

끌 수 있는 boolean 기능은 일곱 가지이며 각각 기본값은 켜짐입니다. Claude Code의 구현 worker 경로, worker 모델과 사고 강도,
검토 모델, 호스트 설정 모드, 에이전트 세션을 시작하는 데 필요한 최소 여유 메모리(`session_memory_min_mb`), 유휴 세션 메모리 점검(`memory_resume`), 요청 한도(`request_run_cap`, `request_retry_cap`),
훅 Python 인터프리터, 이 플러그인과 함께
새로고침할 플러그인(`refresh_plugins`)은 문자열 옵션입니다. 경로는 구현 작업자 설정 표에서 고르고, 값이 비어 있거나 알 수 없으면
`auto`를 씁니다.
`auto`에서는 메인 세션이 작업마다 worker를 고릅니다. 호스트 설정 모드는 `apply`와 `report` 중 하나를 고르고, 값이 비어 있거나
알 수 없으면 `apply`를 씁니다. 이 모드는 `SessionStart`가 허용 목록의 호스트 설정을 바꿔도 되는지 정합니다.
[호스트 설정](#호스트-설정)을 참고하세요.
검토 모델은 스킬 검토 역할을 `high`로 실행하며,
[모델 라우팅](../../../instructions/model-routing.md#keep-role-settings-fixed)의 사고 강도 규칙에 따라 `xhigh`로 실행합니다. 독립 검증은 이 설정을
쓰지 않습니다.
목록에 있는 모델 ID 중 하나를 고릅니다. 값이 비어 있거나
알 수 없으면 `gpt-6.1-terra`를 씁니다. 플러그인 옵션은 `/config`나 `claude plugin configure`에서 설정합니다. Codex에서는 세션 시작 전에 환경변수를
설정합니다. boolean 기능은 값이 `false`, `0`, `off`, `no`(대소문자 무시)이면 꺼집니다.

Claude Code `worker` 에이전트는 `worker_effort`의 사고 강도로, `implementation_worker` 아래에서 메인 세션이 호출마다 넘기는 모델로 실행됩니다.
mod가 둘을 강제하며, 잘못된 사고 강도이면 레지스트리 고정값을 씁니다. 세션 컨텍스트는 사고 강도를 `Worker agent effort: <effort>.` 줄로 알립니다. Codex에는 플러그인 설정 화면이 없으므로 세션 훅이
Claude Code가 저장한 설정(`~/.claude/settings.json`의 `pluginConfigs`, 또는 `CLAUDE_CONFIG_DIR` 아래)에서 `codex_worker_model`과
`codex_worker_effort`를 읽기 전용으로 읽습니다. 환경변수가 이 값을 덮어쓰고, 잘못된 값이면 한 줄 안내와 함께 기본값을 씁니다. 세션 컨텍스트는
`Codex worker model: <model> at <effort>.` 줄로 알립니다. 값은 다음 Codex 세션부터 적용되며, 이 값을 읽을 때는
Codex 설정이나 Claude 설정을 쓰지 않습니다. 설정을 쓰는 것은 [호스트 설정](#호스트-설정)의 허용 목록 변경뿐입니다.

| 기능 | Claude Code `/config` 키 | Codex 환경변수 |
|---|---|---|
| 내장 서브에이전트 차단 | `agent_guard` | `HEI5ENBUG_AGENT_GUARD` |
| 역할 모델 고정 | `role_pinning` | 해당 없음 |
| 도구 호출 위험 라벨 | `risk_highlight` | 해당 없음 |
| 서브에이전트, 러너 작업, e2e 캠페인, 오래 걸리는 Bash 호출의 작업 현황판 (기본 접힘) | `work_board` | 해당 없음 |
| 도구 결과 비밀값 가리기 | `secret_redaction` | 해당 없음 |
| 구현 worker 경로 | `implementation_worker` (`auto`, `claude`, `codex`, `haiku`, `sol`, `sonnet`, 또는 `opus`) | 해당 없음 |
| Claude Code worker 사고 강도 | `worker_effort` (기본 `high`) | 해당 없음 |
| Codex worker 모델과 사고 강도 | `codex_worker_model` (`auto`, `gpt-6-luna`, `gpt-6.2-sol`, `gpt-6.1-terra`, 또는 `claude-sonnet-5-5`, 기본 `auto`), `codex_worker_effort` (`high` 또는 `xhigh`, 기본 `high`) | `HEI5ENBUG_CODEX_WORKER_MODEL`, `HEI5ENBUG_CODEX_WORKER_EFFORT` |
| Codex 서비스 티어 | `codex_service_tier` (`default` 또는 `fast`, 기본 `default`) | `HEI5ENBUG_CODEX_SERVICE_TIER` |
| 검토 모델 | `review_model` (고정 모델 ID, 기본 `gpt-6.1-terra`). `claude-fable-5-2`를 선택하면 실행할 때마다 사용자 승인을 받습니다. | 해당 없음 |
| 응답 언어 가드 | `language_guard` | `HEI5ENBUG_LANGUAGE_GUARD` |
| DataGrip 쿼리 가드 | `datagrip_guard` | `HEI5ENBUG_DATAGRIP_GUARD` |
| 승인 가드 | `approval_guard` | `HEI5ENBUG_APPROVAL_GUARD` |
| 승인 범위 | `approval_scope`(`tiered` 또는 `session`, 기본값 `tiered`) | `HEI5ENBUG_APPROVAL_SCOPE` |
| 다른 저장소에 Orca 워크트리 사용 | `orca_worktree` | `HEI5ENBUG_ORCA_WORKTREE` |
| 호스트 설정 모드 | `host_settings` (`apply` 또는 `report`, 기본 `apply`) | `HEI5ENBUG_HOST_SETTINGS` |
| 에이전트 세션을 시작하는 데 필요한 최소 여유 메모리 | `session_memory_min_mb` (MB, 기본값 `2048`; `0`, `off`, `false`, `no`이면 차단 규칙을 끔; [Orca 세션 시작](guards.ko.md#orca-세션-시작) 참고) | `HEI5ENBUG_SESSION_MEMORY_MIN_MB` |
| macOS 메모리 압력에 따른 유휴 세션 점검 | `memory_resume` (`off`, `log`, `on`, 기본값 `log`. [메모리 압력에 따른 점검](../skills/orca-plugin-refresh/references/resume.ko.md#메모리-압력에-따른-점검) 참고) | `HEI5ENBUG_MEMORY_RESUME`이 저장된 Claude Code 옵션보다 우선 |
| 요청당 위임 실행 수 | `request_run_cap` (기본값 `40`; `0`, `off`, `false`, `no`이면 한도를 끔; [요청 한도와 병렬 한도](guards.ko.md#요청-한도와-병렬-한도) 참고) | `HEI5ENBUG_REQUEST_RUN_CAP` |
| 요청당 재시도 수 | `request_retry_cap` (기본값 `5`; `0`, `off`, `false`, `no`이면 한도를 끔) | `HEI5ENBUG_REQUEST_RETRY_CAP` |
| 훅 Python 인터프리터 | `python` (절대 경로, 기본값 빈 문자열) | `HEI5ENBUG_PYTHON` |
| 이 플러그인과 함께 새로고침할 플러그인 | `refresh_plugins` (쉼표로 구분한 `plugin@marketplace` ID, 기본값 빈 문자열) | `HEI5ENBUG_REFRESH_PLUGINS` |
| `~/.codex/AGENTS.md`의 서브에이전트 허용 블록 | 해당 없음 | `HEI5ENBUG_SUBAGENT_POLICY` |
| 질문 기능 플래그 | 해당 없음 | `HEI5ENBUG_CODEX_ASK_TOOL` |

`memory_resume=on`이면 스윕은 로그 전용 모드로 실행되어 후보마다 `mail_hold_unavailable`을 기록합니다. Orca에는 종료와 재개를 거치는 동안 터미널 메일을 붙잡아 두는 공식 방법이 없습니다. 스윕은 모든 세션을 계속 실행 상태로 둡니다.

Claude Code 2.1.345와 Orca 1.4.302에서 격리된 종료·재개 시험을 했고 결과는 다음과 같습니다.

| 확인 항목 | 결과 |
|---|---|
| 대화 | 세션 ID가 그대로였고, 종료 전 기록 607,475바이트가 재개 뒤에도 모두 일치했습니다. |
| 메모리 | 프로세스 트리 사용량이 96.39 MiB에서 90.69 MiB로 줄었습니다. 호스트 가용 메모리는 전후 모두 20,316 MiB였습니다. |
| 승인 | 재개 뒤 같은 쓰기가 앞서 받은 승인 가드 허가로 다시 묻지 않고 실행됐습니다. |
| 열린 작업 | 재개 뒤 같은 작업 항목이 대기, 진행 중, 완료 상태 그대로 나타났습니다. |
| 백그라운드 작업 | 실행 중인 모니터가 있고 경고 수준 압력을 흉내 냈을 때, 스윕은 `background_task`로 그 세션을 건너뛰었습니다. |
| 메일 전달 | 종료와 재개에 걸친 보류가 있어야 확인할 수 있으므로 재시작 중 전달은 검증하지 못했습니다. |

Codex 서비스 티어 `fast`는 `role_runner.py`가 시작하는 모든 Codex 실행(새 실행이나 이어 하기)과 `text_review.py review`의
검토 실행에 `-c service_tier="fast"`를 더합니다. 두 스크립트의 `--service-tier fast` 옵션은 한 번의 호출에만 적용되며, 이 옵션이나
환경 변수 `HEI5ENBUG_CODEX_SERVICE_TIER`가 저장된 설정보다 우선합니다. Claude 실행은 그대로이고, 고정된 모델과
노력 수준과 그 검증도 그대로입니다. 그 밖의 값은 허용 값을 알려 주는 사용법 오류입니다.

훅 Python 인터프리터는 Python 3.12 이상 인터프리터의 절대 경로입니다. SQL 가드의 파서를 쓰려면 그 인터프리터에 `pglast`를 설치합니다.
모든 훅은 `scripts/hook_python.sh`를 거쳐 시작하며, 이 런처가 해당 인터프리터로 스크립트를 실행합니다. Claude Code의 `python` 옵션을 먼저 보고
그다음 `HEI5ENBUG_PYTHON`을 보며, `/`로 시작하고 실제로 존재하는 실행 파일을 가리키는 경로만 인정합니다. 값이 비어 있거나
상대 경로이거나 없는 경로이거나 유효하지 않으면 `PATH`의 `python3`로 돌아가므로, 옵션을 설정하지 않으면 이전과 똑같이 동작합니다. 경로를 지정하면 pyenv shim 같은 버전 관리자 shim을
거치지 않습니다. 논리 코어 10개에 1분 평균 부하가 60~69였던 한 기기에서 `python3 -c pass`는 shim을 거치면 2.05~3.18초, 실제 인터프리터로는
0.09~0.17초 걸렸습니다. Bash 입력 하나에 대한 `required_checks_hook.py`는 1.81~3.75초 대 0.24~0.73초,
`orca_placement_hook.py`는 2.02~2.26초 대 0.56~0.81초였습니다. shim은 프로젝트마다 다른 Python을 고를 수도 있습니다.
런처는 컴파일된 바이트코드를 `$XDG_STATE_HOME/hei5enbug-agent-setup/pycache/`(기본값 `~/.local/state`)에 캐시합니다.
이 폴더는 가드 상태 폴더이므로 승인 가드는 `approvals/`, `heartbeats/`, `interpreter/`처럼 에이전트의 쓰기를 거부합니다.
절대 경로의 상태 폴더를 알 수 없으면 훅은 캐시 없이 실행됩니다.

유효한 설정 경로가 없으면 런처는 해결한 인터프리터도 캐시합니다. 프로세스를 시작하지 않고 `PATH`의 첫 `python3`를 읽고, 상태 폴더의
`interpreter/cache`가 같은 `python3`와 실행 가능한 파일을 가리키면 그 절대 경로로 실행합니다. 해결기는 캐시를 쓴 다음 현재 사용자만
들어갈 수 있는 폴더 안에 두 번째 파일 `interpreter/verified`를 씁니다. 런처는 두 파일이 모두 현재 사용자의 소유이고, 어느 쪽도
심볼릭 링크가 아니며, 캐시가 `verified`보다 새롭지 않을 때만 캐시를 믿습니다. 다른 계정이 캐시를 다시 쓰면 캐시가 더 새로워지므로
훅은 `PATH`의 `python3`로 실행됩니다. 그룹이나 다른 사용자가 쓸 수 있는 캐시는 훅이 시작할 때 지웁니다. 남는 한계는 런처의 확인과
읽기 사이 짧은 순간의 쓰기이며, 이는 현재 사용자가 소유한 파일에 쓰기 권한이 있어야 합니다. 캐시가 없거나 낡았을 때, 예를 들어 다른
`python3`가 `PATH` 앞에 오거나 파일이 지워졌을 때는 훅이 전과 같이 `PATH`의 `python3`로 실행되고, 분리된 해결기 하나가 루트 폴더에서 그
`python3`를 한 번 실행해 `sys.executable`을 출력하게 한 뒤 Python 3.12 이상일 때만 결과를 캐시에 씁니다. 모든 세션이 해결기의
프로세스 ID를 담은 잠금 파일 `interpreter/lock`을 함께 쓰므로 해결기는 많아야 하나만 돌고, 훅은 그 프로세스가 사라졌을 때만 잠금을
넘겨받습니다. 해결이 실패하면 아무것도 캐시하지 않고 `interpreter/failed`가 모든 세션에서 1분 동안 다시 시도하지
못하게 합니다. 해결은 프로젝트의 버전 파일이 아니라 사용자의 기본 `python3`를 따릅니다.

런처 환경이 일치하지 않으면 mod는 고정 GPT 요청을 공급자에 보내기 전에 거부합니다. 이 거부에는 토글이 없습니다.
세션 지침과 운영 규칙도 저장소 간 작업 규칙을 불러오는 `orca_worktree` 줄을 제외하면 토글이 없으며,
끄려면 플러그인 자체를 비활성화합니다.

## 구현 worker 설정

각 호스트는 구현 worker의 기본값을 자기 플러그인 옵션에 두며, 사용자는 언제든 바꿀 수 있습니다. Claude Code는 `/config`나
`claude plugin configure`로 설정하고, Codex는 같은 옵션을 Claude Code가 저장한 설정에서 읽으며 환경변수로 덮어쓸 수 있습니다. 변경은 다음
세션부터 적용됩니다.

| 호스트 | 옵션 | 값 | 기본값 | 효과 |
|---|---|---|---|---|
| Claude Code | `implementation_worker` | `auto`, `claude`, `haiku`, `sonnet`, `opus`, `codex`, `sol` | `auto` | `auto`는 [작업자 표](../instructions/model-routing.ko.md#난이도별-worker-모델)를 따릅니다. `claude`는 작업자가 실패하면 위임을 멈춥니다. `codex`는 GPT로 시작하고 실패하면 같은 작업 칸의 Claude 모델로 이어 갑니다. `haiku`, `sonnet`, `opus`, `sol`은 기본 모델을 고정합니다. |
| Codex와 Claude Code의 `codex` 경로 | `codex_worker_model` | `auto`, `gpt-6-luna`, `gpt-6.2-sol`, `gpt-6.1-terra`, `claude-sonnet-5-5`(Codex에서) | `auto` | `auto`는 해당 경로에서 작업자 표를 따릅니다. 모델을 지정하면 기본 모델이 고정됩니다. 고정한 GPT 모델이 실패하면 같은 작업 칸의 Claude 모델로 이어 갑니다. |

이 설정이 생기기 전에는 Codex 구현 worker가 역할 실행기로 Claude Sonnet을 실행했고 GPT worker는 그 대체일 뿐이었습니다. `gpt-6-luna` 또는
`gpt-6.2-sol`을 저장한 Codex 사용자는 그 모델이 고정 worker로 유지되며, 이제 첫 번째 경로입니다. 아무것도 저장하지 않았거나 인식되지 않는 값을 저장한
사용자는 `auto`를 받습니다. 이전의 Claude 경로를 원하는 사용자는 `claude-sonnet-5-5`로 설정합니다.

Claude Code에는 더 이상 `worker_model`과 `sonnet-worker` 쌍이 없습니다. `worker` 에이전트 하나가 메인 세션이 호출마다 넘기는 모델로 실행되며, 플러그인은 저장된
`worker_model`을 무시합니다. 설정을 저장하지 않은 사용자는 `auto`를 씁니다. Haiku를 고정하려면 `haiku`를 선택합니다. 거기에
`claude-sonnet-5-5`나 `claude-opus-5-5`를 저장했던 사용자는 `implementation_worker`를 `sonnet`이나 `opus`로 설정합니다. 저장된 `claude-fable-5-2`와
같은 설정은 없습니다.


어려운 작업의 독립 검증에 고정된 Astra와 advisor 대체 단계의 Astra는 기본적으로 모델 승인을 받지 않습니다.
그 밖의 Astra 또는 Fable 실행은 매번 승인받습니다. [모델 라우팅](../instructions/model-routing.ko.md#astra-사용)을 참고하세요.

## Codex 자동 설정

Codex에서는 세션 훅이 두 설정을 관리하며, 두 설정 모두 다음 세션부터 적용됩니다. 훅은 아래 표시 블록을
`~/.codex/AGENTS.md` 끝에 유지하고, 파일이 없으면 만듭니다.

```text
<!-- hei5enbug:subagents -->
When hei5enbug-agent-setup is active, use subagents according to its situation-based delegation rules.
<!-- /hei5enbug:subagents -->
```

또한 `codex features list`에서 `default_mode_request_user_input` 기능이 꺼져 있으면 켜므로(Codex 0.170.0은 이 기능을 개발 중으로 나열하며 Codex 문서는 다루지 않습니다), Default 모드에서도
`request_user_input`을 쓸 수 있습니다. blocking을 강제하거나 클라이언트의 자동 응답 처리를 끄는 기능은 아닙니다.
필수 결정에는 [확인 질문 규칙](../instructions/session/common.ko.md#확인-질문)을 따르고, 연결이 중단되면
[연결 복구](../instructions/connection-recovery.ko.md)를 적용합니다.
`HEI5ENBUG_SUBAGENT_POLICY=off`로 설정하면 표시 블록만 지우고 블록 밖은 절대 고치지
않습니다. `HEI5ENBUG_CODEX_ASK_TOOL=off`로 설정하면 기능을 다시 끄지만, 플러그인이 켠 경우에만 끄며 직접 켠 기능은 그대로
둡니다. 실패한 단계는 다음 세션 시작 때 다시 시도하며, 세션 지침 로드를 막지 않습니다. 실제 실행에는 호스트 규칙, 훅 신뢰와
사용 가능한 도구가 계속 적용됩니다.
[공식 Codex 서브에이전트 계약](https://learn.chatgpt.com/docs/agent-configuration/subagents)을 참고하세요.

## 가드가 모든 도구 호출을 막을 때

Claude Code에서는 승인 가드, DataGrip 쿼리 가드, 공개 경계 검사를 실행하는 Bash 디스패처가 실패하면 호출을 막습니다. 시작하지 못하거나, 제한 시간을 넘기거나,
0이나 2가 아닌 코드로 끝나거나, 잘못된 출력을 내는 훅은 그 훅이 맡은 호출마다 차단합니다. 기록에는
`failed; blocking because onFailure is "block"`(제한 시간을 넘기면 `timed out`)과 훅의 오류 출력이 함께 나옵니다.
이 줄에서 원인을 찾고 아래 해결 방법을 적용하세요.

| 보이는 내용 | 원인 | 해결 방법 |
|---|---|---|
| `could not run <hook>: python3 was not found` | 훅이 받는 PATH에 Python 3가 없음. 좁은 PATH를 가진 앱에서 세션을 시작한 경우 | Python 3를 설치하고 세션을 다시 시작하거나, Hook Python interpreter 옵션에 절대 경로를 지정 |
| `No such file or directory` 또는 `Cannot find module`과 함께 `failed` | 플러그인 폴더에 훅 스크립트가 없음. 업데이트 뒤 이전 버전을 쓰는 세션이 남아 있는 경우 | 세션을 다시 시작하거나 플러그인을 다시 설치한 뒤 재시도 |
| `timed out` | 훅이 제한 시간을 넘김. 대개 기계 부하가 높을 때 | 무거운 작업을 닫거나 부하가 내려갈 때까지 기다린 뒤 재시도 |
| Python 추적(traceback)과 함께 `failed` | 훅의 버그이거나 훅을 실행할 수 없는 인터프리터 | Hook Python interpreter 옵션을 Python 3.12 이상으로 지정하고 재시도. 추적이 계속되면 그 내용과 함께 보고 |

원인이 분명하지 않고 작업을 미룰 수 없으면, 원인을 고칠 때까지 [기능 옵션](#기능-옵션)에서 해당 가드의 기능 옵션을 끄세요.
그동안 가드는 호출을 보호하지 않으므로 나중에 다시 켜야 합니다.

Codex에서는 `onFailure`가 효과가 없습니다. 실패한 PreToolUse 훅은 보고되고 도구 호출은 계속 진행됩니다. 그곳에서는 막힘을 기대하지 말고 기록의 훅 오류를 읽으세요.
