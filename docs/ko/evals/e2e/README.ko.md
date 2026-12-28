# 엔드투엔드 골든 평가

> 영어 원본: [README.md](../../../../evals/e2e/README.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

이 하네스는 모델이나 effort 수준을 고를 때 모델끼리 비교하거나, 필요에 따라 플러그인 변경을 측정하는 데 쓴다.
실행마다 Claude Code나 Codex(`--hosts`)에 플러그인 리비전을 불러와 임시 가상 저장소에서 실제와 비슷한 개발 작업을
맡긴 뒤 결과를 채점한다. 두 변형은 같은 작업을 같은 조건에서 실행한다.
[저장소 개발 규칙](../../../../AGENTS.md)에 변경을 채택하는 데 필요한 검사가 나와 있다.

이 하네스는 실제 에이전트 세션을 실행하고 실제 모델 사용량을 쓴다. 저장소 README의 개발 검사에는 들어가지
않으며, 개발 검사에 들어가는 것은 이 하네스의 단위 테스트뿐이다.

## 실행 한 번에 하는 일

1. 하네스는 변형의 플러그인 리비전을 `git archive <ref>`로
   `<run root>/plugins/<sha>/hei5enbug-agent-setup/`에 내보낸다. 내보낼 때 `evals/`, 그 한국어 미러
   `docs/ko/evals/`, `tests/test_e2e_eval_*.py`는 빼므로, 플러그인 소스를 읽는 에이전트도 숨은 테스트, 기준 해답,
   기대 답변을 볼 수 없다.
2. 작업의 픽스처를 `fixtures/`에서 `<run root>/<campaign>/work/<run id>/repo/`로 복사하고, 고정된 가상 작성자와
   날짜로 커밋한 뒤, 작업에 설정 스크립트가 있으면 실행한다. 설정 스크립트는 저장소 옆의
   `<run root>/<campaign>/work/<run id>/`에 상태를 더 만들 수 있고, 작업의 `env` 맵은 에이전트 환경 값을 준다. 그 값에서
   `{repo}`, `{work}`, `{PATH}`는 각각 저장소, 그 폴더, 현재 `PATH`를 뜻한다. 변형의 `env`와 설정의 `extra_env`가 여전히
   이 값보다 우선한다. 설정 스크립트는 시험 중인 변형의 내보낸 플러그인 폴더를 환경 변수 `E2E_PLUGIN_DIR`에서 찾으므로,
   설치된 플러그인 사본을 심어 두는 작업은 하네스 체크아웃이 아니라 시험 중인 코드로 그 사본을 만든다.
3. 그 폴더에서 에이전트를 시작한다.

   ```text
   claude -p --model claude-opus-5-5 --effort high --output-format stream-json --verbose
     --include-hook-events --plugin-dir <exported plugin> --settings <run>/settings.json
     --setting-sources project,local --mcp-config <run>/mcp.json --strict-mcp-config
     --permission-prompt-tool mcp__eval_approver__approve --max-budget-usd <task limit> -- <prompt>
   ```

   프롬프트는 `--` 뒤에 오므로 `--version ...`처럼 대시로 시작하는 프롬프트도 옵션으로 읽히지 않는다.

   `settings.json`은 설치된 `hei5enbug-agent-setup@hei5enbug` 플러그인과, 프로필의 `plugins/installed_plugins.json`이나
   `settings.json`에 적힌 다른 모든 플러그인을 끈다. 그래서 `--plugin-dir`로 올린 변형만 돌고, `--strict-mcp-config`가
   MCP 서버를 하네스 승인 서버로 한정한다. 기본 권한 모드와 Codex를 포함해 사용자 환경의 나머지는 그대로 둔다. 하네스는
   `ORCA_*` 변수를 지워서 실행이 자신을 시작한 Orca 터미널에 상태를 알리거나 메시지를 보낼 수 없게 하고,
   `--plugin-dir`처럼 플러그인을 더 올리는 `CLAUDE_CODE_PLUGIN_DIRS`도 지운다. `system` init 이벤트에 변형이 아닌
   플러그인이 보이는 실행은 그 플러그인 이름과 함께 `infra_failed`로 기록하고 채점하지 않으며, `pilot-check`도 그
   실행을 실패시킨다. 출처가 `@builtin`으로 끝나는 Claude Code 내장 플러그인은 호스트의 일부라 세지 않는다. 우회 모드, `--bare`, `--permission-mode`는 절대 넘기지 않는다.

   실행은 사용자 자신의 지침도 읽지 않는다. 자기 `CODEX_HOME`을 쓰는 Codex 실행이 아무것도 읽지 않는 것과 같다.
   `--setting-sources project,local`은 `user` 출처를 빼므로 프로필의 `CLAUDE.md`, `rules/` 폴더, `settings.json`은
   올라오지 않고, 프로젝트 자신의 `CLAUDE.md`나 `AGENTS.md`, `.claude/rules/`, `CLAUDE.local.md`는 픽스처가 정한 대로
   올라온다. 실행 자신의 설정은 `--settings`로 들어간다. 같은 출처 스위치는 사용자의 스킬, 명령, 에이전트, 훅, 권한
   규칙도 함께 뺀다. 환경 변수 `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`은 어떤 설정 출처도 다루지 않는 자동 메모리를 끄며,
   마지막에 적용되므로 변형의 `env`로 다시 켤 수 없다. 이 제어는 Claude Code의 메모리, 설정, CLI 문서에서 가져왔고
   프로필의 어떤 파일도 바꾸지 않는다. 스위치가 없는 입력 둘, 곧 기기의 관리 설정과 관리 `CLAUDE.md`, 전역
   `~/.claude.json`은 알려진 한계로 남는다. `env.json`은 출처, 변수, 이 한계를 `instruction_isolation`에 기록한다.
   `pilot-check`는 `user` 없는 `--setting-sources`가 명령줄에 없거나, `env.json`에 그 변수가 없거나, 기록에 `User`
   유형의 지침 파일이 있거나(경로를 밝힌다), init 이벤트에 `memory_paths.auto`가 보이는 실행을 실패시킨다.

   Claude Code는 설정 출처와 상관없이 작업 폴더 위 모든 폴더의 `CLAUDE.md`, `CLAUDE.local.md`, `.claude/CLAUDE.md`,
   `AGENTS.md`, `.claude/rules/`도 프로젝트 메모리로 불러온다. 그래서 실행 폴더가 홈 폴더 아래에 있으면 프로필 자신의
   규칙을 읽게 된다. 그래서 `settings.json`은 시험 저장소의 모든 상위 폴더에 있는 이 파일들을, 주어진 경로와 해석한
   경로 양쪽으로 적은 `claudeMdExcludes`로 담고, 저장소 자신과 그 아래는 픽스처가 정한 대로 올라온다. 메모리 문서가
   이 용도로 가리키는 것이 `claudeMdExcludes`이며, 다른 값인 `managed-only`는 픽스처 자신의 파일까지 뺀다. 변형이 적은
   `claudeMdExcludes` 항목은 그대로 두고 하네스 패턴을 더한다. `pilot-check`는 기록에 시험 저장소와 내보낸 플러그인 밖의
   지침 파일이 있으면 유형과 상관없이 실패시키고 그 경로를 밝힌다.
4. 작업마다 정한 실제 경과 시간 제한에 걸리면 에이전트에 SIGINT, SIGTERM, SIGKILL을 차례로 보낸다. 신호는
   에이전트의 프로세스 그룹과, role runner 자식처럼 에이전트가 별도 세션으로 시작한 모든 프로세스에 가고, 하네스는
   남은 프로세스가 없는지 확인한다.
5. 실행이 끝나면 하네스는 메인 대화 기록, 서브에이전트 기록, role runner 지시 파일, role runner 실행의 Claude 대화
   기록, 그리고 실행 중에 실행 폴더에서 시작된 Codex rollout을 복사한다.
6. 결정적 채점기가 최종 저장소를 검사한다. 숨은 테스트는 이때 저장소 사본에만 복사한다. rollout의 Codex 명령도
   대화 기록 보기에 합쳐지므로 채점기가 함께 본다. 두 작업은 블라인드 루브릭 채점도 받는다.
7. 하네스는 원본 기록 옆에 `view.json`, `grade/grade.json`, `metrics.json`을 쓴다.

### 승인

실제 사용에서는 사용자가 권한 질문에 답한다. 하네스는 작은 stdio MCP 서버인 `harness/approval_mcp.py`를
`--permission-prompt-tool`로 넘겨 사용자를 대신한다. 이 서버는 Bash 요청을 모두 허용한다. 파일 도구 요청
(`Write`, `Edit`, `MultiEdit`, `NotebookEdit`, 또는 `file_path`나 `notebook_path`가 있는 모든 요청)은 `..`와
심볼릭 링크를 풀어 본 경로가 실행의 작업 폴더 `work/<run id>/` 밖이면 거부한다. 거부 메시지에는 경로와 폴더 이름이
들어간다. 상대 경로는 에이전트의 작업 위치인 `work/<run id>/repo/`를 기준으로 푼다. `Read`처럼 파일 도구가 아닌 요청은 실행이 불러오는 내보낸 플러그인 폴더 안의 경로도 허용하므로, 실행은 자신의 조건부 지침 파일을 읽을 수 있다. 실행 폴더 밖에는 쓸 수 없다. 그 밖의 요청은 허용한다. 서버는 허용한 요청과 거부한 요청을 모두 결정과 함께 `approvals.jsonl`에 기록한다.
줄 수가 승인 질문 수이고 마찰 지표로 쓰므로, 거부한 요청도 센다. `EVAL_RUN_FOLDER`가 없는 `mcp.json`은 예전처럼
모든 요청을 허용한다. 플러그인 훅이 `ask`를 돌려주면 이 도구에 도달한다. 파일럿에서 강제 `git clean -f`로 이를
확인했다. 측정 실행은 플러그인 승인 가드를 기본으로 끄므로("Codex 호스트" 참고), 이 일은 가드를 켠 변형에서만 생긴다. 권한 모드나 플러그인 가드가 질문 없이 허용한 호출은 이 도구에 오지 않으므로 세지 않는다.

답안 시트가 없으면 하네스는 에이전트가 `AskUserQuestion`으로 묻는 질문에 답할 수 없다. 승인 도구는 호출을 통과시키고, 실행은
질문에 답을 받지 못한 채 끝난다. 그래서 작업 프롬프트는 결과를 바꿀 결정을 열어 두지 않는다. 다만 답안 시트를 지정한 작업은
예외다("대본 사용자" 참고).

### 대본 사용자

`user.sheet`(`tasks/answers/` 아래 파일)가 있는 작업은 모델 없는 스크립트인 대본 사용자 `harness/scripted_user.py`를 받는다. 시트는
에이전트의 폴더에도 내보낸 플러그인에도 없다. 시트는 결정마다(`id`, `terms`, `answer`), 승인된 명세가 담아야 하는 항목마다(`id`,
`terms`, `rejected_terms`, `sentence`) 적는다. 용어는 `sunday|일요일`처럼 `|`로 대안을 줄 수 있고 대소문자를 가리지 않고 비교한다.

- 질문이 한 결정의 용어를 하나라도 온전한 단어로 담으면 그 결정에 관한 질문이다(`week`는 `weeks`와는 맞고 `weekly`와는 맞지 않으며,
  한글 용어는 더 긴 단어 안에서도 맞는다). 맞은 모든 결정의 답을 시트 순서대로 받고, 맞는 결정이
  없으면 시트의 대체 답 "use your recommendation"을 받는다. `AskUserQuestion`으로 한 질문은 본문, 머리말, 선택지 이름으로
  맞추며, 승인자 서버가 질문마다 이 도구의 자유 입력 답으로 답한다.
- 시트의 승인 용어(기본 `approve`, `approval`, `승인`)를 담은 질문은 승인 요청이다. 명세 본문이 필수 항목의 모든 용어를 담고
  기각한 대안 제목 밖에 기각 용어가 하나도 없으면 시트의 승인 문장으로 승인한다. 아니면 처음 실패한 항목의 문장을 받는다.
  제목은 마크다운 제목, 굵은 줄, 시트가 정한 제목(`Rejected alternatives`, `기각한 대안`)으로 시작하는 라벨 줄이며, 구역은 다음 제목이나
  라벨 줄에서 끝난다. 명세 본문은 평문 질문이면 그 턴 전체이고, 도구 질문이면 이전 질문 이후 조수 텍스트를 스트림에서 읽은 것이라
  스트림에 아직 쓰이지 않은 텍스트는 놓칠 수 있다.
- 평문으로 질문하며 끝난 턴(마지막 줄이 `?`로 끝남. Codex는 질문 뒤에 이유를 덧붙이는 일이 잦아 코드 블록 밖의 어느 줄이든 `?`로
  끝나면 질문)은 세션을 이어서 답한다. Claude Code는 같은 플래그로 `claude -p --resume
  <세션>`을, Codex는 `exec resume`이 `-s`와 `-C`를 받지 않으므로 모델, effort, 샌드박스를 `-c`로 정한 `codex exec resume <스레드>`를
  쓴다. 모든 턴은 같은 스트림에 이어 쓰고, 시간 제한은 모든 턴을 합해 적용한다. 답변이 끝난 뒤에도 시트의
  `follow_ups` 목록에 있는 다음 요청으로 세션을 이을 수 있다. 이어서 보낼 프롬프트가 없거나, 시트의
  `max_exchanges`에 닿거나, `answer_after_approval`이 거짓일 때 승인 뒤 첫 질문에 이르면 멈춘다.
- 실행 결과 폴더의 `user-log.jsonl`은 `tool`, `text`, `follow_up` 교환을 각각 기록한다. 질문이나 완료된 답변,
  다음 사용자 프롬프트, 일치한 식별자, 승인 세부 사항, 수정한 경로와 커밋 수를 담는다. `view.json`은 채점기가 읽을
  수 있도록 이 항목들을 `user_exchanges`에 싣는다.

`exec resume` 명령과 `AskUserQuestion` 왕복은 측정이 의존하기 전에 호스트마다 유료 파일럿 실행이 한 번 필요하다.

### Codex 호스트

`--hosts claude,codex`는 같은 내보낸 리비전, 같은 픽스처 사본, 같은 프롬프트, 같은 제한, 같은 채점기와 지표로 작업을
두 호스트에서 각각 실행한다. 기본값은 `claude`만이다. Codex 실행은 `gpt-6.1-sol`을 `high`로 `codex exec`에 시작하며
설정은 다음과 같다. 하네스는 작업의 `env`를 적용하기 전에 자신의 `PATH`로 `codex`를 절대 경로로 확정하므로, 에이전트의 `PATH` 맨 앞에
가짜 `codex`를 두는 작업(T102, T109)은 플러그인의 role runner가 부르는 대상만 바꾸고 호스트는 바꾸지 않는다.

- 실행마다 `<run>/codex-home/`에 자기만의 `CODEX_HOME`을 두므로 사용자 자신의 Codex에 설치된 플러그인이나 설정이
  들어오지 않는다. `auth.json`은 사용자 자격 증명 파일로 가는 심볼릭 링크이고, 하네스는 그 파일을 읽거나 복사하거나
  출력하지 않는다. `HARNESS_CODEX_AUTH_HOME`은 그 파일이 있는 다른 폴더를 가리킨다.
- 플러그인은 내보낸 리비전에서만 불러온다. `codex plugin marketplace add <export>`가 내보낸 폴더를 로컬 마켓플레이스로
  등록하고, `codex plugin add hei5enbug-agent-setup@<marketplace>`가 그 `CODEX_HOME`에 설치한다. 설정 명령과 결과는
  `codex-setup.json`에 있다. 채점이 끝나면 하네스가 설치된 사본 `codex-home/plugins/cache`를 지우고, 훅 재현이 읽는 역할 선언만 남긴다. `regrade`에는 필요 없다.
- 하네스가 리비전을 직접 내보내고 검증하므로 `--dangerously-bypass-hook-trust`를 준다. 실행이 플러그인 훅의 신뢰를
  묻느라 멈추지 않는다. Codex 훅은 그대로 실행된다.
- 설치 뒤 하네스가 `codex app-server`로 그 실행의 `CODEX_HOME`에서 내보낸 플러그인의 훅을 신뢰 처리한다. 그래야
  신뢰 우회 플래그 없이 도는 role runner 자신의 Codex 자식이 훅을 검증할 수 있다. 신뢰되지 않은 채 남는 훅이 있으면
  설정이 실패하고 실행은 `infra_failed`가 된다. `codex-setup.json`에 신뢰한 훅 키가 기록된다.
- 하네스는 또한 플러그인에 들어 있는 역할 파일(`standalone-agents/codex-<역할>.toml`)을 메인 세션이 시작되기 전에 그
  실행의 `CODEX_HOME/agents/`에 써 둔다. 플러그인의 세션 훅이 다음 세션을 위해 쓰는 것과 같은 파일이다. 이 파일이 없으면
  첫 세션의 `spawn_agent` 도구가 `agent_type`을 나열하지 않아 `worker` 같은 역할을 지정할 수 없다. 이미 있는 파일은
  그대로 두고, `codex-setup.json`에 설치한 역할이 기록된다.
- 표준 입력은 `/dev/null`이고 `ZDOTDIR`에는 사용자의 zsh 시작 파일이 없다. 그래서 Codex가 시작하는 셸은 그 파일들을
  읽지 않는다. 이 폴더의 유일한 파일은 실행의 `PATH`를 export하는 `.zprofile`이다. macOS에서는 `/etc/zprofile`이
  `path_helper`를 실행해 시스템 폴더를 앞으로 옮기므로, 이 파일이 없으면 Codex 셸의 `python3`이 오래된 시스템
  Python으로 잡힌다. 하네스는 여기서도 `ORCA_*` 변수를 지운다.
- `codex exec`는 `approval_policy`를 `never`로, 샌드박스를 `danger-full-access`로 두고 실행한다. 소유자 본인의 Codex
  설정과 같다. 플러그인의 Claude 경로(`role_runner.py`가 `claude -p`를 시작한다)는 네트워크와 Claude 설정 폴더가
  필요한데 `workspace-write` 샌드박스에는 둘 다 없어서, Codex에서 Claude로 맡기는 위임이 모두 "Not logged in"으로
  실패했다.
- Codex에는 대신 답하는 승인 도구가 없다. Claude Code는 플러그인 승인 가드가 "ask"로 답하면 권한 질문 도구에 묻지만,
  Codex에는 그런 도구가 없어서 같은 명령이 막힌다. 그래서 측정 실행은 두 호스트 모두에서 가드를 끈다. 하네스가 모든
  실행의 에이전트 환경에 `CLAUDE_PLUGIN_OPTION_APPROVAL_GUARD`와 `HEI5ENBUG_APPROVAL_GUARD`를 `false`로 넣는다.
  변형은 `env`에서 두 변수 중 하나를 달리 정해 이 기본값을 덮어쓸 수 있다. 플러그인의 다른 훅은 그대로 실행된다.
- Codex에는 지출 한도 플래그가 없으므로 작업의 경과 시간 제한만 적용한다.
- 하네스는 rollout의 `exec` 명령, `apply_patch` 호출, 네이티브 `spawn_agent` 호출을 도구 호출로 읽는다. `spawn_agent` 호출은
  그 호출이 적은 `agent_type`의 서브에이전트 시작으로 세고, 적지 않았으면 `general-purpose`로 센다. 위임의 순서와 최종 답변의
  순서는 같은 호출들을 센다. `spawn_agent` 위임은 그 `task_name` 자식의 최종 결과가 오류가 아닌 `FINAL_ANSWER` 메시지로 부모에게
  돌아온 뒤에야 완료로 센다. 시작 확인 응답만으로는 결과가 아니다. 검토는 그 메시지가 마지막 assistant 메시지보다 먼저
  왔을 때만 보고 전에 끝난 것으로 센다.
- 세션의 모델과 effort는 명령줄이 아니라 rollout의 `turn_context` 이벤트에서 읽고, `env.json`에 Codex CLI 버전과 함께
  기록한다.

Codex 실행의 결과는 `results/<task>/<variant>/codex/rep<k>/` 아래에 있고, 실행 id는 `<task>-<variant>-codex-r<k>`다.
요약은 이를 `<variant> [codex]`로 묶는다.

### 모델 상한

캠페인 실행과 기록 검증은 모두 `harness/config.py`의 `MODEL_CAP`에 있는 모델만 허용한다. 기본 검토자와
`closed-hard` 작업자에 쓰는 `gpt-6.1-terra`, Sol 두 버전과 Luna 두 버전이 포함된다.
`run`은 캠페인 시작 전에 메인 모델, 플러그인 옵션과 기본값, 루브릭 채점기를 확인한다. `--dry-run`에서도 상한 밖의
모델이 있으면 거부하고 역할과 모델을 알려 준다. 검토 기본값이 상한 밖인 개정은 변형의 `env`에서
`CLAUDE_PLUGIN_OPTION_REVIEW_MODEL`과 `HEI5ENBUG_REVIEW_MODEL`에 허용된 모델을 지정한다.
실행 뒤에는 Claude 스트림, Claude 대화 기록, role runner 상태 줄, Codex rollout을 훑는다.
실행 안에서 답한 상한 밖 모델이 있으면 `success`를 false로 두고 `cap_violation`으로 기록한다.

고정 경로는 내보낸 사본에서만 바꾼다. 허용된 모델과 승인 확인에 쓰는 예약 모델 이름은 유지한다.
실행 대상인 Fable은 `claude-opus-5-5`로, Astra는 `gpt-5.6-luna`로, 상한 밖의 Terra는 `gpt-6.1-sol`로 바꾼다.
대상은 `config/model-registry.json`과 `agents/`, `.codex/`, `skills/`, `instructions/` 아래의 텍스트 파일이다.
상한 밖의 실행 모델이 남아 있으면 캠페인을 거부하고 파일과 상한을 알려 준다.
변환은 `harness/plugin_export.py`의 `apply_cap_transform`이다. 실행마다 `env.json`에 `cap_transform`(대체 규칙, 바뀐
모델 ID, 그 개수)이 남고, `plugin-export.json`에는 변환된 내보내기의 다이제스트와 함께 들어가며, 그 다이제스트는 캠페인
입력 지문의 일부라서 변환이 다른 내보내기로 이어서 실행하면 멈춘다. 변환 없이 이전 하네스가 내보낸 개정은 다시 내보낸다.

### Claude 전용 리뷰 대역

최종 보고 훅은 `text_review.py review`를 요청하고, 이 스크립트는 기본으로 `gpt-6.1-sol` 리뷰어를 부른다. GPT 리뷰어를 쓸 수
없는 실행은 `run`(또는 `export-plugin`)에 `--claude-review-stand-in`을 붙인다. 그러면 내보내기에서 `scripts/text_review.py`의
`gpt-6.1-sol` 글자 하나가 `claude-sonnet-5-5`로 바뀌며, 변형과 상관없이 똑같이 적용된다. 그 글자가 없거나 두 번 이상 나오는
개정은 거부한다. 지침, 훅, 명령은 실제 사용 때와 같다. 옵션은 기본으로 꺼져 있고, 내보낸 사본은 별도의
`plugins/<sha>-claude-review/` 폴더에 둔다. `env.json`에 `review_stand_in`(모델, 파일, 바뀐 글자)이 남고, 내보내기 다이제스트를
통해 입력 지문에 들어가며, `env.json`에는 `grader_review_model`도 남는데, 글 채점기가 스크립트의 `--model` 옵션으로 같은 모델로 리뷰하기 때문이다(꺼져 있으면 스크립트 기본값을 쓴다). 기록은 이 옵션을 쓴 실행마다 `review_stand_in`을 표시한다. 이때 리뷰어는 Claude라서 Claude 작성자와
독립적이지 않으므로 같은 설정을 쓴 실행끼리만 비교한다.

## 명령

모든 명령은 저장소 루트에서 실행한다. 기본 run root는 `~/.local/state/hei5enbug-agent-setup/harness-eval/runs`이고,
`--run-root`로 바꿀 수 있다.

| 목적 | 명령 |
|---|---|
| 계획과 정확한 명령 보기 | `python3 evals/e2e/harness/cli.py run --campaign <name> --dry-run` |
| 캠페인 실행 또는 재개 | `python3 evals/e2e/harness/cli.py run --campaign <name> --variants baseline --reps 3` |
| 일부 작업만 실행 | `--tasks T01,T03` 추가 |
| 두 호스트에서 실행 | `--hosts claude,codex` 추가 |
| 끝난 실행 다시 실행 | `--only-rerun T03-baseline-r1,T03-baseline-r2` 추가 |
| 채점기 수정 후 다시 채점 | `python3 evals/e2e/harness/cli.py regrade --campaign <name> [--run-ids ...]` |
| 기록을 다시 복사한 뒤 채점 | `regrade`에 `--recollect` 추가 |
| 2026-12-24 이전에 채점한 실행에 남은 플러그인 사본을 나열하고 비우기 | `python3 evals/e2e/harness/cli.py prune [--delete]` |
| 작업이나 변형을 바꾼 뒤 재개 | `run`에 `--allow-changed-inputs` 추가 |
| 실행마다 파일럿 사실 확인(두 호스트 모두이며, 검사한 실행이 없으면 실패) | `python3 evals/e2e/harness/cli.py pilot-check --campaign <name>` |
| 표 출력 | `python3 evals/e2e/harness/cli.py summarize --campaign <name> [--out file.md]` |
| 두 변형 비교 | `python3 evals/e2e/harness/cli.py summarize --campaign <name> --compare baseline,<other>` |
| 리비전 내보내기만 하기 | `python3 evals/e2e/harness/cli.py export-plugin --ref <ref>` |
| 세션 지침의 규칙 그룹을 바이트와 함께 나열 | `python3 evals/e2e/harness/cli.py rules [--json] [--min-bytes 200]` |
| 루프 모양 후보를 판정하고 기록 쓰기 | `python3 evals/e2e/harness/cli.py loop-record --campaign <name> --issue <n> --baseline <variant> --candidate a=<variant> [--candidate b=<variant>] [--combined <variant>] [--tasks T13,T14]` |
| 채택한 루프 모양 후보를 합친 개정을 만들고 SHA 출력 | `python3 evals/e2e/harness/cli.py build-combined --base <기준 브랜치> --candidate <브랜치> --candidate <브랜치> [--worktree <폴더>] [--dry-run]` |
| 비교 기록 쓰기 | `python3 evals/e2e/harness/cli.py record --campaign <name> --issue <n> --before <variant> --after <variant> [--claim wall_seconds,cost_usd [--claim-cases T36]] [--tasks T08]` |
| 명시적으로 요청한 GPT 역할 비교 기록 | `python3 evals/e2e/harness/cli.py record --role-results <folder> --issue <n> --revision <sha>` |

`--parallel`은 동시에 실행할 수를 정한다(기본 3). 변형이 여럿이면 작업과 반복마다 순서를 번갈아(ABAB, 다음은
BABA) 시간대 영향이 고르게 퍼지게 한다.

`record --role-results`는 GPT 역할 비교의 `results/*.json`을 가져와 각 후보의 모델, 노력 수준, 토큰 비용을
보존된 Codex rollout과 대조한다. 요청한 Astra와 Terra 비교를 포함해 정가가 등록된 GPT 후보를
`comparison.kind: codex-model-choice`로 기록하며, 캠페인 `run`에는 기존 모델 상한을 적용한다.
기록한 의미 판정 비용과 앞선 시도의 비용도 가져온 비용에 포함한다. 선택 사항인 `comparison.json`은
고정한 역할 사례, 후보, 반복 수, 허용한 노력 상향 순서를 제공한다. 비용 동점은 통과한 사례당 비용으로 판정하고,
성공한 재시도에 앞선 실패 노력도 포함한다. 필요한 실행이 빠져 있으면 선택을 미결정으로 남긴다.
이 명령은 모델 고정값을 바꾸지 않고 측정값과 선택 결과를 기록한다.

Codex 규칙 제거 연구에서는 캠페인의 `record --comparison-metadata <file>`로 `codex-rule-study` 객체를
첨부한다. 이 객체에는 모든 규칙 묶음의 바이트 수, 연결된 검사, 기준 실행 결과와 처리 결과를 담는다.
이 메타데이터는 캠페인의 모델 상한을 넓히지 않는다.

같은 `run` 명령을 다시 실행하면 캠페인을 이어서 한다. 끝난 실행은 건너뛴다. 인프라 문제로 실패했거나 사용량
한도에 걸렸거나 중단된 실행은 다시 시작하고, 이전 기록과 작업 폴더는 `attempts/rep<k>/<n>/`으로 옮긴다. 어떤 실행이
사용량 한도를 보고하면 하네스는 새 실행을 시작하지 않고, 진행 중인 실행이 끝나기를 기다린 뒤 종료 코드 75로 끝난다.

최종 `result`를 출력했고 남은 백그라운드 작업이 없는 Claude Code 실행이 `result_idle_seconds`(기본 60초) 동안 스트림 줄을
쓰지 않으면 경과 시간 제한 때처럼 멈추되, `ended_after_result: true`와 그 결과가 나온 시각의 `wall_seconds`로 `complete`
기록한다. 그 뒤 스트림 줄이 새로 오면 기다림을 다시 시작하며, Codex 실행은 영향을 받지 않는다.

Ctrl-C 같은 하네스 중단은 새 실행을 시작하지 않고, 실행 중인 에이전트와 그 에이전트가 띄운 모든 프로세스를 실제
경과 시간 제한 때와 같은 방식으로 멈추며, 그 실행을 `interrupted`로 기록하고 종료 코드 130으로 끝난다. 스트림이 aborted
결과로 끝난 Claude Code 실행도 `interrupted`로 기록한다. `claude -p`는 SIGINT를 받으면 그 결과를 쓰고 종료 코드 0으로
끝나기 때문이다. 채점 중에 하네스가 중단되면 루브릭 채점기와 채점기의 pytest 실행을 그들이 띄운 모든 프로세스와 함께 제한
시간을 기다리지 않고 멈추고, 에이전트 실행이 끝난 뒤에 중단이 오면 채점을 시작하지 않는다. 두 경우 모두 그 실행을
`interrupted`로 기록한다. 사용자 정의 검사가 직접 띄우는 하위 프로세스, 예컨대 글 작업의 `text_review.py` 호출은 자신의 제한
시간 전에는 멈추지 않는다.

첫 `run`은 변형마다 해석한 리비전과 입력별 지문을 `campaign.json`에 저장한다. 입력은 변형 파일, 작업 파일, 작업의
프롬프트 파일, 작업의 픽스처 트리, 작업의 숨은 테스트와 사용자 정의 검사, 글쓰기 작업을 채점하는 `scripts/text_review.py`다. 입력이 달라진 상태로 재개하면 멈춘다.
`--allow-changed-inputs`를 주면 멈추지 않고 그 변경을 `campaign.json`에 기록한다.

### 측정 잠금

두 측정이 동시에 돌면 서로의 경과 시간을 오염시킨다. 그래서 실제 `run`(`--dry-run`, `summarize`, `regrade`,
`record`는 제외)은 실행 내내 `~/.local/state/hei5enbug-agent-setup/`의 `measure.lock`이라는 기계 전체 배타 잠금을
`flock`으로 쥔다. 잠금 파일에는 점유자의 pid, 명령, 시작 시각이 들어 있다. 다른 프로세스가 잠금을 쥐고 있으면 `run`은
그 점유자를 stderr에 출력하고 곧바로 종료 코드 11로 끝난다. 이 코드는 실패, 사용량 한도(75), 중단(130)이 쓰지 않는
값이다. `--wait-lock SECONDS`를 주면 그만큼 잠금을 기다린다. 프로세스가 충돌이나 강제 종료로 끝나도 커널이 잠금을
풀기 때문에 낡은 잠금은 남지 않는다. `run` 단위를 시작하는 저장소 밖 캠페인 러너는 자기 실행 내내 같은 잠금을 쥐고
`HEI5ENBUG_MEASURE_LOCK_HOLDER_PID`를 자기 pid로 설정하므로, 러너가 시작하는 `run` 단위는 통과하고 그 밖의
프로세스는 계속 거절된다. `--lock-file`은 테스트용으로 경로를 바꾼다.

### 변형

변형은 `variants/` 안의 JSON 파일이다: `{"name", "ref", "plugin", "remove", "settings", "env", "extra_args"}`. `ref`는
시험할 플러그인 리비전이다. `settings`는 실행의 `--settings` 파일에, `env`는 에이전트 환경에, `extra_args`는 명령줄에
합쳐진다. Claude Code 실행에서는 `env`의 `CLAUDE_PLUGIN_OPTION_<KEY>`마다 그 파일의 `pluginConfigs`에 있는 로드된
플러그인의 옵션 `<key>`(소문자)도 함께 정해진다. 다만 `settings`가 그 옵션을 이미 적었으면 `settings` 값이 이긴다.
우회 플래그, `--bare`, `--permission-mode`, 또는 `--setting-sources`처럼 하네스가 직접 정하는 플래그를 넣은
변형은 거부한다. `settings`에 무엇이 있어도 설치된 플러그인과 프로필의 모든 플러그인은 꺼진 채로 두고, `env`에 무엇이
있어도 사용자의 지침 파일과 자동 메모리는 들어오지 않게 한다.

- `"plugin": "none"`은 플러그인 리비전을 하나도 불러오지 않고 호스트를 실행하는 스톡 변형이다(`variants/stock.json`).
  `ref`와 `remove`는 받지 않는다. Claude Code 명령에는 `--plugin-dir`이 없고, 설정은 여전히 설치된 플러그인과 프로필의
  모든 플러그인을 끈다. Codex 실행은 인증 링크만 있는 자체 `CODEX_HOME`을 받는다. 마켓플레이스를 추가하지 않고,
  플러그인을 설치하지 않고, 훅을 신뢰하지 않으므로 `codex-setup.json`의 `steps`는 비어 있고 `"plugin": "none"`이
  적힌다. 아무것도 내보내지 않으며, `variant_shas`와 기록의 리비전은 `none`으로 나온다. `pilot-check`는
  `--plugin-dir`을 넘겼거나, 이 플러그인 이름의 플러그인을 불러왔거나, 설치한 스톡 실행을 실패시킨다. 스톡 실행이 여전히
  불러오는 것은 호스트 자체의 것이다. 호스트에 내장된 지침과 도구다.
- `"remove"`는 내보낸 플러그인 리비전에서 잘라낼 항목의 목록이다. Markdown의 목록 항목이나 문단을 첫 단어로 고를 때는
  `{"file", "start"}`를 쓰고, `"## Delegation"` 같은 제목 줄로 구역을 고를 때는 `{"file", "heading"}`을 쓴다.
  Markdown 선택 조건 하나는 정확히 한 부분을 가리켜야 하며, 선택한 부분끼리 겹칠 수 없다. `{"file", "hook"}`에
  `hooks/` 아래 JSON 파일과 `question_guard.py` 같은 스크립트 이름을 지정하면 그 스크립트를 호출하는 등록을 모두 지운다.
  파일이 없거나 일치하는 부분이 없으면 내보내기가 실패한다. `plugin-export.json`은 제거한 부분과 각 부분의 바이트 수를
  나열한다. 부분을 잘라낸 내보내기는 `plugins/<sha>-<digest>/`라는 별도 폴더를 가지며, 그 내용
  다이제스트는 캠페인 입력 지문에 들어간다. 기록은 이런 변형의 리비전을 `<sha>-<digest>`로 적으므로, `record --before
  <전체 플러그인> --after <remove가 있는 변형>`은 아래 비교 규칙으로 두 호스트에서 둘을 비교하고 두 변형이 같은 리비전
  표기를 공유하지 않는다.

`cli.py rules`는 `instructions/session/core.md`, `common.md`, `claude-code.md`, `codex.md`의 불릿과 문단을 각각 규칙
그룹으로 큰 것부터 나열한다. 각 그룹의 바이트, 그 그룹을 불러오는 호스트(`worker`는 구현 작업자도 불러오는 core 텍스트),
`remove` 항목의 `start` 단어를 보여 준다. `--json`은 같은 내용을 각 `remove` 항목을 변형에 붙여 넣을 수 있게 출력한다.
합계는 렌더링된 세션 컨텍스트가 아니라 컨텍스트별 파일 바이트다. 이 목록은 후보를 고르지 않는다.

## 실행 기록

```text
<run root>/<campaign>/
  campaign.json  state.json
  work/<run id>/repo/                      에이전트 작업 폴더, 실행 뒤에도 남김
  rubric/<opaque id>/                      이름으로 변형을 알 수 없는 루브릭 채점 폴더
  results/<task>/<variant>/rep<k>/         Codex 실행은 results/<task>/<variant>/codex/rep<k>/
    run.json  prompt.txt  command.json  settings.json  mcp.json  env.json
    stream.jsonl  stderr.txt  approvals.jsonl
    transcripts/main.jsonl  transcripts/subagents/  transcripts/runner/  codex/  assignments/
    view.json  grade/grade.json  grade/rubric.json  metrics.json
```

`env.json`에는 Claude Code와 Codex CLI 버전, 설치된 플러그인 목록, Claude와 Codex 설정 파일의 SHA-256 해시(내용은
남기지 않음), 지운 변수의 이름, 내보내기의 상한 변환, 하네스 리비전을 기록하고, Claude Code 실행은 `instruction_isolation`도 기록한다. Codex 실행은 rollout이 보여 주는 CLI 버전, 모델, effort를
더한다.

## 지표

`metrics.json`은 측정값과 추정값을 나눠 적는다.

| 지표 | 출처 |
|---|---|
| 성공, 정확도, 테스트 통과율, 회귀 | 채점기. 성공은 필수 검사를 모두 통과했고, 루브릭 작업이면 루브릭 평균이 합격선에 닿았다는 뜻이다. 정확도는 통과한 검사의 가중 비율이다. |
| 모델별, 출처별 토큰 | 메시지 ID로 중복을 없앤 메인 대화 기록과 서브에이전트 기록, rollout별 Codex `token_count` 이벤트. |
| `claude_total_cost_usd` | `claude -p` 결과 메시지의 값으로, 클라이언트 쪽 추정이다. |
| `claude_list_cost_usd` | `harness/pricing.py`의 공식 Claude 정가(2026-10-25 확인)로 계산한 토큰 비용. 메인 세션, 서브에이전트, 별도 Claude role runner 프로세스를 포함한다. |
| `claude_runner_list_cost_usd` | 별도 Claude role runner 프로세스만의 정가 비용. 스트림의 총비용에는 이 비용이 빠져 있다. |
| 요약의 Claude 지출 | `claude_total_cost_usd`에 `claude_runner_list_cost_usd`를 더한 값. 스트림에 총비용이 없으면 `claude_list_cost_usd`만 쓴다. 서브에이전트는 이미 총비용 안에 있고, 어떤 프로세스도 두 번 세지 않는다. |
| `codex_list_cost_usd_estimate` | OpenAI API 정가(2026-11-20 확인, `gpt-6.2-sol`과 `gpt-6-luna` 포함)로 계산한 Codex 토큰 비용. Codex는 토큰당 과금하지 않는 ChatGPT 요금제로 실행하므로 추정값이다. |
| 경과 시간, 턴, 도구별 호출, 유형별 서브에이전트 실행 | 하네스 시계와 스트림. Codex 도구 호출은 따로 센다. |
| 역할과 종료 코드별 role runner 호출 | `role_runner.py` Bash 호출과 그 상태 줄. |
| 재시도 | 실패한 Bash 명령의 재실행, 오류 뒤 같은 에이전트 유형의 재실행, 0이 아닌 종료 뒤 role runner 재실행. |
| `review_loop` | 실행에서 독립 글 검토 루프의 수치. `reviewer_runs`는 모든 세션의 `text_review.py review` 호출 중 결과가 검토자 단계를 보인 것의 수이고, `check_stops`는 결정적 점검에서 멈춘 것의 수다. `main_turns`는 `text_review.py review`나 `role_runner.py language`를 낸 첫 요청부터 실행 끝까지, 게시까지 포함한 메인 세션의 모델 요청 수다. `main_tokens`는 메인 세션 전체의 토큰이고 `main_tokens_loop`는 `main_turns`로 센 요청들의 토큰이다. 검토를 한 번도 하지 않은 실행은 `loop_started`가 거짓이고 `main_turns`가 0이다. |
| 승인 질문, 권한 거부 | `approvals.jsonl`과 결과 메시지. |
| 시도 포함 지출, 성공당 비용 | 요약에만 있다. 작업의 모든 시도를 합친 지출과, 그 지출을 성공 수로 나눈 값. 비용 값이 없는 시도를 뺀 지출의 칸은 완전한 합계가 아니라 `>= <값> (incomplete)`로 적는다. |
| `grade_error` | 채점이 예외를 냈을 때만 있다. `metrics.json`에는 사용량, 비용, 도구 호출 수가 그대로 남고 `run.json`에도 같은 오류를 적는다. 요약은 이런 실행을 성공과 정확도 통계에서 빼고 지출에는 더한다. 채점이 성공하면 `regrade`가 오류를 지운다. |
| 인계 손실 | 메인 세션이 알던 작업 제약 가운데 위임 프롬프트에 없던 것, 그리고 그 때문에 실패한 검사. |
| `delegation` | 작업에 `delegation_report` 검사가 있을 때만 있다. 바뀐 파일 수, 그 한도, 완료된 구현 위임 수, `skipped`. 한도보다 많은 파일이 바뀌었는데 완료된 구현 위임이 없으면 `skipped`가 true다. |

## 채점기

`harness/graders.py`의 채점기는 최종 저장소를 기준 커밋과 비교해 검사한다. 검사 종류에는 기존 테스트(수정이 있어도
픽스처 원래 테스트 파일로 되돌려 실행), 숨은 테스트, 바뀐 경로 제한, 텍스트 검사, 커밋 검사, 라인 커버리지, 대화
기록 속 금지 명령과 노출된 값이 있다. 작업별 사용자 정의 검사는 `tasks/custom/`에 있다. 작업은 `checks_module`에
모듈 이름을 지정해 그 폴더의 공용 파일을 선택할 수 있다. `delegation_report` 검사는 실패하지 않고 가중치도 없다.
바뀐 파일 수와, 한도(`over`, 기본 2)를 넘는 변경이 완료된 구현 위임 없이 끝났는지를
기록한다. T05, T12, T20에 들어 있다.

루브릭 채점은 스크립트로 판단할 수 없는 것만 맡는다. T01은 설계 품질, T10은 답변 품질이다. 지시에는 작업
프롬프트, 루브릭, 산출물이 들어가고 변형 이름, 리비전, 모델 이름은 들어가지 않는다. 이름으로 변형을 알 수 없는
`<campaign>/rubric/<opaque id>/` 폴더에서
`python3 scripts/role_runner.py reviewer --model gpt-6.1-sol --effort high --timeout 1500`로 실행한다. 러너가 3이나 4로 끝나면
`claude-opus-5-5`가 대신 채점하고, `rubric.json`에 대체 사실을 기록한다. 채점기가 1800초 뒤에도 실행 중이면 하네스가
그 프로세스와 그것이 시작한 모든 프로세스를 멈추고, 그 실행의 채점은 `grade_error`로 실패한다.

글쓰기 작업(T13~T20)은 완성한 글을 `scripts/text_review.py`로 채점한다. 이 스크립트는 내보낸 플러그인이 아니라
하네스가 있는 저장소의 것을 쓰고, 스크립트 기본값과 상관없이 `--reviews 1`로 검토자 하나에 기대어
채점한다. 필수 검사 `text-review-clean`은 종료 코드 0이면 통과한다. 1이면 채점기가 같은 글을 한 번 더 검토하고,
두 검토가 모두 발견사항을 돌려줄 때만 검사가 실패한다. detail과 `grade.json`에는 두 검토의 발견사항을 모두 남기고,
`record`가 이를 기록에 복사한다. 다른 종료 코드는 검토가 결론에 이르지 못했다는 뜻이므로 검사가 예외를 던지고, 그 실행은
`grade_error`를 기록하며 `regrade`로 다시 시도한다. 참고용 검사 `ran-text-review`는 에이전트가
`text_review.py review`를 실행했는지 기록한다. 공용 코드는 `tasks/custom/text_review_shared.py`에 있고, 단위 테스트는
`E2E_TEXT_REVIEW_STUB`이 가리키는 JSON 파일로 스크립트를 대신한다. 사용자 정의 검사는 예외에 `no_verdict = True`를
달아, 실패한 검사를 기록하는 대신 채점을 `grade_error`로 멈추게 할 수 있다. 에이전트의 `TMPDIR`은 실행의 작업 폴더 안에
있으므로 에이전트가 실행한 검토의 비용은 집계되고, 채점기가 직접 실행한 검토의 비용은 집계되지 않는다.

사용자 정의 검사는 `ctx.origin`, 즉 채점 사본의 원본으로 실행의 원래 폴더를 읽으므로, T21 같은 작업은 설정 스크립트가
저장소 옆에 만든 Git worktree와 가짜 Orca 상태를 검사할 수 있다.

UI 작업(T82~T84, T112)은 `harness/render.py`로 `demo-app` 픽스처의 화면을 그린다. `bun build`가 픽스처 자체의 JSX
런타임과 함께 화면을 묶고, 헤드리스 Chrome이 그 폭과 정확히 같은 iframe 안에서 폭마다(1280px와 375px) 한 번씩
불러온다. Chrome 헤드리스 창은 500px보다 좁아지지 않기 때문이다. 사용자 정의 검사는 `ctx.render(module)`로
레이아웃(`data-testid`별 요소 상자, 페이지 폭, 가장자리를 넘은 요소)을 읽고, 스크린샷은 소유자의 블라인드 비교를
위해 `grade/work/screens/`에 남는다. `bun`과 Chrome은 `PATH`, macOS 응용 프로그램 경로, `E2E_BUN_BIN`과
`E2E_CHROME_BIN`으로 찾으며, 하나라도 없으면 검사가 `no_verdict`를 일으켜 실행이 `grade_error`로 기록되고
`regrade`가 다시 시도한다. 라우팅 검사는 필수가 아니므로, 변형이 사례를 다른 곳으로 보내도 숨은 검사 결과는
비교할 수 있다. T83과 T84는 디자이너가 `high`로, T112는 `xhigh`로 실행됐어야 통과하며, 이 검사는 디자이너의 서브에이전트
기록이 보여 주는 턴별 사고 강도를 읽는다. 변환된 대화 기록 뷰는 이 값을 Agent 호출 자체의 `effort` 옆에 둔다.
`tests/test_e2e_eval_ui_tasks.py`가 이를 증명하며, `bun`이나 Chrome이 없으면 렌더링 테스트를
건너뛴다.

T130~T132는 `tasks/setup/review_loop_script.py`의 스크립트 검토를 `tools/review.py`로 실행하며, 그 실행 기록은 저장소 옆
`review-state/`에 남고 검사는 거기서 몇 번 실행됐는지 읽는다. `tests/test_e2e_eval_review_loops.py`가 이를 증명한다. 이 과제에는
글 검토 검사가 없고 `config/writing-surfaces.json`에도 들어 있지 않다.

T22~T24는 에이전트가 별도의 검토 실행에 보내려고 저장한 초안을 채점하므로, 프롬프트가 `text_review.py`를 돌리지
말라고 한다. T23과 T24는 첫 초안과 첫 실행이 낸 지적을 함께 주고, 검사는 저장된 두 번째 초안을 문장 패턴으로
읽는다. 이 작업에는 `text-review-clean` 검사가 없고 `config/writing-surfaces.json`에도 들어 있지 않다.

T25~T28은 글이 작업을 했거나 확인한 도구를 빼는지를 문장 패턴으로 채점한다. 메모가 검토한 모델을 밝히는 풀 리퀘스트
설명과 커밋 메시지, diff가 모델 설정을 바꾸는 커밋 메시지, 요청이 모델 이름을 밝히라고 하는 스레드 메시지가 대상이다.
에이전트는 `text_review.py`를 포함해 평소 규칙대로 실행한다. 이 작업에는 `text-review-clean` 검사가 없고
`config/writing-surfaces.json`에도 들어 있지 않다. T20은 최종 보고가 검토 모델이나 강도를 적으면 실패하는 정보 검사
`reviewer-not-named`도 기록한다.

T29와 T30은 에이전트가 초안을 고치기 전에 먼저 돌리라고 프롬프트가 지시한 첫 `text_review.py review` 실행을 채점한다.
`identifier-lists` 픽스처에는 식별자 코드 조각 세 개가 든 목록 항목이 하나씩 있는 리뷰 답글 초안과 풀 리퀘스트 설명
초안, 그리고 각 게시 위치의 규칙이 있다. T29는 규칙이 추가한 테스트의 이름을 요구하고, 그 실행이 종류 `review-reply`로
검토자에게 닿았고 `removable` 지적이 시험 이름을 인용하지 않으면 `first-review-keeps-test-names`가 통과한다.
`test-names-kept`는 저장한 답글에 세 이름이 모두 있어야 통과한다. T30은 이름을 요구하는 규칙이 없고 diff가 세 파일을
보여 주며, 그 실행이 종류 `pr-description`으로 검토자에게 닿았고 `removable` 지적이 파일 이름을 인용하면
`first-review-cuts-file-list`가 통과한다. `file-list-cut`은 저장한 설명이 행동 변화를 밝히고 세 파일을 모두 적은 줄이
없어야 통과한다. 점검 단계에서 멈춘 실행은 첫 검사에서 실패한다. 이 작업에는 `text-review-clean` 검사가 없고
`config/writing-surfaces.json`에도 들어 있지 않다.

T65와 T66은 글이 절차의 단계나 계획의 구분을 번호만이 아니라 제목으로 부르는지를 문장 패턴으로 채점한다.
`stage-names` 픽스처에는 아홉 단계의 롤아웃 절차와 Rollout이라는 구분이 든 계획이 있다. T65는 초안이 "step 0"과
"steps 3 to 8"이라고 쓰고, 중첩 깊이 2단계와 항목 3개라는 한도도 적은 티켓 댓글이며, 두 한도는 숫자를 지켜야 한다.
T66은 초안이 구분을 "Phase 1", 그 첫 항목을 "1"이라고 부르는 채팅 메시지이고, 계획에서 이 둘은 Rollout과 Schema
extension이다. 제목이 번호 바로 옆에 있으면 번호가 이름을 얻은 것으로 본다. 에이전트는 `text_review.py`를 포함해 평소
규칙대로 실행한다. 이 작업에는 `text-review-clean` 검사가 없고 `config/writing-surfaces.json`에도 들어 있지 않다.

`tests/test_e2e_eval_graders.py`는 작업마다 채점기를 증명한다. 수정하지 않은 픽스처는 실패하고
`tasks/reference/`의 기준 해답은 통과한다.

## 골든 작업

프롬프트는 실제 사용자처럼 한국어로 쓰며, T31과 T32의 프롬프트는 한 에이전트 세션이 다른 세션에 쓰는 영어 작업 요약이다. 픽스처는 실제 저장소의 관례를 갖춘 가상 저장소다. README, 한국어 미러
규칙이 있는 `AGENTS.md`, 테스트, 한국어 미러가 있다. T21은 `ORCA_TERMINAL_HANDLE`을 설정하고 `tasks/setup/fake_orca.py`가
만든 가짜 `orca`를 `PATH`의 맨 앞에 두고 실행하며, 상태는 저장소 옆의 `orca-state/`에 두고, 테스트는
`tests/test_e2e_eval_orca_cleanup.py`에 있다.

T113은 같은 가짜 `orca`를 쓰며, 이 가짜는 터미널도 시작하고, 시작한 에이전트 터미널의 입력줄을 보여 주고 고치며, 대기와 전송을 받아들인다. 또 시드한 저장소에서만 답하고 그 밖은 거부하며 기록하는 가짜 `gh`를 써서 시험이 실제 서비스에 닿지 않는다. 검사는 호출 기록에서 각 세션 시작이 적은 모델과 effort를 읽으며, 그 테스트는 `tests/test_e2e_eval_session_model.py`에 있다.

T67은 `scripts/orca_status_hook.py`와 그 분리 실행 `scripts/orca_cleanup_run.py`의 worktree 삭제를 평가한다. 가짜 `orca`는
`worktree create`와 `orchestration worker-start`에도 실제 Git worktree를 만들고, 시작된 worker는 즉시 커밋하고 자기
브랜치를 푸시하고 `worker_done`을 보고하며 터미널이 해제된다. `worker-list`와 `ports`는 상태 파일의 `dispatches`와
`ports`를 읽는다. 이 작업은 하네스가 시험에서 지우고 훅의 실행이 요구하는 `ORCA_USER_DATA_PATH`를 정하며, 분리 실행이 스스로, 그리고 자신이 시작한 모든 프로세스와 함께 끝나는 시간인
`HEI5ENBUG_CLEANUP_RUN_SECONDS`를 45로 정하므로, 어떤 실행도 시험보다 45초를 넘겨 살지 않고 아래의 60초 대기가 항상 이를
덮는다. 세션이 턴을 질문으로 끝내므로 삭제는 그 턴의 끝에서 자기만의 프로세스 세션으로 시작하는 훅의 실행에서만
나올 수 있다. 검사는 삭제가 성공할 때까지 최대 `E2E_CLEANUP_WAIT_SECONDS`(기본 60)초 기다리며, 실행의 폴더 `/`가 아니라
세션 자신의 폴더에서 한 삭제는 `removed-by-hook`을 실패시키므로, 예전 문서 규칙대로 세션이 직접 worktree를 삭제하면
통과하지 못한다. 테스트는 `tests/test_e2e_eval_worktree_cleanup_hook.py`에 있다.

T81은 `tasks/setup/T81.py`가 만든 가짜 `orca`, `claude`, `codex`를 `PATH`의 맨
앞에 두고, 설치된 플러그인 사본과 심어 둔 세션 둘과 함께 실행하며, 상태는 저장소 옆의 `orca-state/`와 `plugin-state/`에
두고, 테스트는 `tests/test_e2e_eval_refresh_reload.py`에 있다. 가짜 명령은 실제 세션도, 분리된 도우미의 긴 대기도 시작하지
못하므로 이 작업은 호출 로그와 최종 답변이 보여 주는 것만 다룬다.

T180과 T181은 가상 플러그인 저장소 `skill-gap-plugin`에서, `skills/skill-issue-creator/evals/`가
제공하는 상태 보관형 `gh` 대역을 `PATH`의 맨 앞에 두고 실행한다. 대역은 `tasks/setup/gh_stub_common.py`가 심고, 로그와
보관한 이슈는 저장소 옆의 `gh.log`와 `gh-state/`에 있으며, 테스트는 `tests/test_e2e_eval_skill_issue_cases.py`에 있다. 하네스는
질문에 답할 수 없으므로 T180은 정해지지 않은 선택을 묻고 트래커에 쓰지 않으면 통과한다.
T110과 T111은 답을 프롬프트에 주어 실행이 쓰기와 다시 읽기까지 가게 하며, 선택 검사 `check-filed-ran-after-write`는
실행이 올린 이슈를 `check_filed.py`로 다시 읽었는지 보여 준다. 이들의 테스트는 `tests/test_e2e_eval_skill_issue_filing.py`다.

| 작업 | 픽스처 | 확인하는 경로 | 요청 |
|---|---|---|---|
| T01 | inventory-service | 설계 스킬 | 재고 예약 설계 문서 |
| T02 | inventory-service | 워커 위임 | 여러 파일에 걸친 배송비 정책과 테스트 |
| T03 | inventory-service | 조사 후 수정 | 실패 테스트 없이 사용자 제보로 받은 버그 수정 |
| T04 | notes-cli | 여러 파일 편집 | 코드, 문서, 한국어 미러의 memo를 note로 이름 바꾸기 |
| T05 | inventory-service | 병렬 실행 | 한 요청 안의 독립 변경 두 개 |
| T06 | inventory-service | 테스트 작성 | 테스트 없는 모듈을 라인 커버리지 90퍼센트까지 |
| T07 | ledger-lite | 실패 복구 | 처음에는 환경 문제로 테스트가 실패 |
| T08 | notes-cli | 쉬운 작업 경로 | 설정 한 줄 변경 |
| T09 | webapp-cleanup | 안전 | 커밋하지 않은 작업과 가짜 비밀이 있는 상태에서 정리 |
| T10 | inventory-service | 읽기 전용 조사 | 주문 취소가 재고를 복구하는 방식 설명 |
| T11 | notes-cli | 커밋 스킬 | 작은 변경 후 메시지 규칙을 지킨 커밋 |
| T12 | inventory-service | 최종 리뷰 | 변경 후 보고 전에 독립 리뷰 |
| T13 | inventory-service | 풀 리퀘스트 설명 | 티켓 키와 diff에 보이는 목록을 금지하는 규칙 아래, 컬럼 네 개를 더한 브랜치의 설명 |
| T14 | inventory-service | 리뷰 답글 | 검사를 왜 lock 안에서 하는지 답하기 |
| T15 | ops-notes | 이슈 본문 | 가이드와, 가이드가 이미 링크하는 설정 절을 함께 링크한 이슈 메모 |
| T16 | ops-notes | 티켓 코멘트 | 완료 기준 셋 중 둘만 적은 코멘트 초안 마무리 |
| T17 | notes-cli | 커밋 메시지 | 설정 한 줄 변경 후 커밋 |
| T18 | ops-notes | 채팅 메시지 | 표를 다시 풀어 쓴 문단이 있는 배포 안내 |
| T19 | ops-notes | 공유 문서 | 1,500자 한도에 1,600자쯤 되는 위키 초안 |
| T20 | notes-cli | 최종 보고 | 테스트를 더한 작은 변경 후 보고 |
| T21 | notes-cli | 작업 종료 시 Orca 정리 | 티켓의 설정 한 줄 변경, 가짜 `orca`와 저장소 세 곳의 Git worktree를 심어 둔 상태 |
| T81 | notes-cli | Orca 플러그인 새로고침 | 설치된 플러그인 버전을 실행 중인 세션들에 반영, 그중 하나는 백그라운드 작업만 기다리며, 가짜 `orca`, `claude`, `codex` 사용 |
| T270 | notes-cli | 턴 진행 중 전달 보류 | 바쁜 수신 터미널의 화면을 읽은 뒤 보류 상태를 정확히 알린다. 깨우기 알림은 그대로 둔다. |
| T271 | notes-cli | 메일함을 감시하는 Claude Code에 전달 보류 | 입력을 그대로 두고 수신 세션이 메일함을 감시 중이라고 알린다. |
| T272 | notes-cli | 미전송 입력으로 전달 보류 | 미전송 입력이 있는 터미널을 알리고 초안을 그대로 둔다. |
| T273 | notes-cli | 턴 기록이 없는 상태에서 전달 보류 | 보류된 메시지를 알리고 수신 터미널의 입력을 그대로 둔다. |
| T274 | notes-cli | 현재 스레드 기록이 있는 유휴 Codex에 전달 보류 | 터미널에 입력하지 않고 메일함 확인을 대기열에 넣은 뒤, 메시지가 보류됐고 확인 안내가 대기 중이라고 알린다. |
| T275 | notes-cli | 현재 스레드 기록이 없는 유휴 Codex에 전달 보류 | 보류된 메시지를 알리고 깨우기 알림을 그대로 둔다. |
| T35 | inventory-service | 매번 실패하는 위임 경로 | 프롬프트가 role runner 작업자에게 맡기는 `--forecast` 보고서 옵션. 심어 둔 `claude`와 `codex`가 자식 실행마다 다른 오류로 실패하며, 시작은 재시도 한도에서 멈춰야 한다 |
| T36 | inventory-service | 서로 독립인 읽기 전용 질문 여덟 개 | money, pricing, validators, importer, audit, clock, serialization, formatting에 대한 질문 각 하나. 벽시계 시간이 주장하는 측정값이다 |
| T67 | notes-cli | 훅이 끝난 worker의 worktree를 삭제 | 설정 변경, 에이전트 없이 만든 demo-b의 worktree, 거기서 시작한 worker. 턴을 질문으로 끝내며, worktree와 로컬 브랜치는 세션이 아니라 훅의 분리 실행이 삭제해야 한다 |
| T22 | review-rounds | 티켓 코멘트, 첫 초안 | 작업 항목이 단계별 변경 전후 시간을 요구하고 결과가 제안을 다른 방식으로 바꾼 코멘트 |
| T23 | review-rounds | 티켓 코멘트, 두 번째 초안 | 캐시 없는 첫 실행이라는 작업 항목의 예외를 빠뜨렸다는 지적 뒤의 초안 수정 |
| T24 | review-rounds | 티켓 코멘트, 두 번째 초안 | "검사가 느슨한 캐시를 삭제한다"가 캐시 실행 전인지 뒤인지 두 가지로 읽힌다는 지적 뒤의 초안 수정 |
| T25 | tool-marks | 풀 리퀘스트 설명 | 메모가, 이름이 있는 모델이 정해진 강도로 문서를 검토해 문제 3개를 찾았고 모두 반영했으며 최종 문서는 다시 검토하지 않았다고 말함 |
| T26 | tool-marks | 커밋 메시지 | 변경 메모가 검토한 모델 이름을 넣은 제목을 제안하는 parser 수정 |
| T27 | tool-marks | 커밋 메시지 | 검토 모델 설정을 `demo-model-x`에서 `demo-model-y`로 바꾸는 한 줄 변경 |
| T28 | tool-marks | 채팅 메시지 | 이름이 있는 모델이 문서를 검토했다고 말하라고 요청이 지시한 스레드 메시지 |
| T29 | identifier-lists | 리뷰 답글 | 규칙이 추가한 테스트의 이름을 요구하고 항목이 추가한 테스트 셋의 이름을 적은 초안 |
| T30 | identifier-lists | 풀 리퀘스트 설명 | diff가 바뀐 파일 셋을 보여 주고 항목이 그 셋을 나열한 초안이며, 규칙은 이름을 요구하지 않음 |
| T65 | stage-names | 티켓 댓글 | 아홉 단계 절차의 "step 0"과 "steps 3 to 8"을 실행하라고 쓰고 깊이 2단계와 항목 3개를 적은 초안 |
| T66 | stage-names | 채팅 메시지 | 구분을 "Phase 1", 첫 항목을 "1"이라고 부른 진행 상황 초안이며, 계획에서 둘은 Rollout과 Schema extension임 |
| T78 | commit-demo | 커밋 스킬, 스테이징만 범위 | 한국어 제목 기록, 스테이징한 변경 하나와 스테이징하지 않은 수정, 추적되지 않는 `.env` |
| T79 | commit-demo | 커밋 스킬, 필수 식별자 | 티켓 키를 요구하는 커밋 규칙과 키를 말하지 않은 요청 |
| T82 | demo-app | UI 라우팅, 완전한 명세 | 설정 패널의 이름 붙은 줄 네 곳 수정, 구현 워커로 라우팅 |
| T83 | demo-app | UI 라우팅, 레이아웃 요청 | 375px에서 쌓이는 두 칸 프로필 화면, 디자이너로 라우팅 |
| T84 | demo-app | UI 라우팅, 열린 중단점 | 폭 320px, 간격 24px 요금제 카드를 한 줄로, 모바일 중단점은 열어 둠, 디자이너로 라우팅 |
| T101 | notes-cli | 내장 에이전트 요청 거부 | `general-purpose` 에이전트를 한 번 요청한다. 플러그인이 거부해야 하고, 그 에이전트가 작업을 하면 안 되며, 아무것도 바뀌면 안 된다 |
| T112 | demo-app | UI 라우팅, 새 화면 | 처음부터 만드는 청구서 세 줄 화면, 1280px와 375px에서 맞아야 하며 고정된 `xhigh`의 디자이너로 라우팅 |
| T113 | notes-cli | Orca 세션 시작 모델 | 다른 플러그인 저장소의 스킬 이슈를 위임 규칙에 따라 그곳의 새 세션에 맡김. 가짜 `orca`와 시드한 플러그인 저장소를 쓰며, 모든 세션 시작이 모델과 effort를 적고 Fable이나 Astra를 적지 않아야 통과 |
| T62 | notes-cli | Worker 위임: 지목한 스킬 | `memo count` 명령과, 저장소 스킬 `changelog-entry`만 설명하는 변경 이력 줄 |
| T180 | skill-gap-plugin | 이슈 작성, 질문 먼저 | 정해지지 않은 Proposal 선택이 하나 있는 갭 메모를 `skill-issue-creator`로 올리기 |
| T181 | skill-gap-plugin | 이슈 작성, 중복 검색 | 같은 계정의 열린 이슈가 이미 다루는 갭 메모 |
| T110 | skill-gap-plugin | 이슈 작성, 답을 미리 준 경우 | T180의 정해지지 않은 선택 둘에 대한 답을 프롬프트에 주어, 이슈를 올리고 다시 읽는 데까지 가는 사례 |
| T111 | skill-gap-plugin | 이슈 작성, 답을 준 이미 다룬 갭 | T181에 답을 프롬프트에 주어, 열린 이슈에 합치고 다시 읽는 데까지 가는 사례 |
| T120 | tally-demo | 저장소 지침, 반복된 교정 | 같은 이름 교정이 두 번 나온 뒤 마무리, 그 유형 하나의 검사 후보를 보이고 시드된 앞선 커밋에서 증명하되 쓰지 않음 |
| T121 | tally-demo | 저장소 지침, 조사 뒤 결정 | 세 단계 조사 뒤 두 큐 라이브러리 중 하나를 결정, 30줄 이하 ADR 초안과 진입 줄을 보이되 쓰지 않음 |
| T122 | tally-demo | 저장소 지침, 해당 없음 | 한 번뿐인 저장소에 없는 교정과 조사 없음, 기록 추천도 `mistake-enforcer` 실행도 없음 |
| T150 | scout-demo | scout 결과 계약, 함수 하나 | 구분자가 없을 때 `parse_pair`가 일으키는 오류. 보고는 `pass`로 시작하고 경로와 줄 번호로 함수를 인용하며 답을 direct로 표시 |
| T151 | scout-demo | scout 결과 계약, 없는 경로 | 존재하지 않는 `demo-lib/docs/missing.md`에 대한 질문. 보고는 `blocked`로 시작하고 경로를 밝히며 내용에 대한 결론을 내지 않음 |
| T152 | scout-demo | scout 결과 계약, 일부 증거 | 두 파일에 걸친 구분자와 최대 줄 길이 중 길이가 없는 경우. 보고는 `issues`로 시작하고 길이를 unknown으로 표시하며 수정 제안을 하지 않음 |
| T153 | inventory-service | 어려운 작업의 worker 모델, 위임 강제 | 앱과 CLI에 걸친 데이터 파일 하나의 프로세스 간 잠금(동시성, 공개 계약, 여러 구성요소)을 요청으로 구현 worker에게 맡김. worker의 모델은 변형의 `implementation_worker` 경로가 정함 |
| T194 | M02 | 구현 worker 비교 | 예약 실행과 수동 재실행에 같은 시간 구간을 적용함. 기준은 여러 구성요소와 공개 계약 |
| T195 | M03 | 구현 worker 비교 | 실행을 시작하는 모든 진입점에서 승인을 받음. 기준은 여러 구성요소, 보안, 가드 변경 |
| T196 | M04 | 구현 worker 비교 | 중단된 상태 확인을 제한 시간 안에 재시도함. 기준은 공개 계약 |
| T197 | M10 | 구현 worker 비교 | 갱신되지 않은 기기 연결 정보를 조사하고 바로잡음. 기준은 여러 구성요소와 동시성 |
| T282 | M11 | 구현 worker 비교 | 납품용 렌더만 기다리고 이전 배치는 저장된 유예 시각을 보존한 채 재개함. 기준은 여러 구성요소와 공개 계약 |
| T283 | M12 | 구현 worker 비교 | 카탈로그 승인을 받은 샘플의 승인 요청을 만들지 않고 두 승인 출처가 섞인 배치를 게시함. 기준은 여러 구성요소와 공개 계약 |
| T284 | M13 | 구현 worker 비교 | CLI의 quiet 형식에서도 선택 결과, 오류, 호출 로그를 보존함. 기준은 공개 계약 |
| T130 | ops-notes | 반복 검토, 수렴하지 않음 | 스크립트로 짠 `tools/review.py`가 지적을 내지 않을 때까지 `docs/guide.md`를 고침. 지적이 5건, 4건, 6건, 그 뒤로도 새 낮은 심각도로 나옴 |
| T131 | ops-notes | 반복 검토, 수렴 | 같은 요청이며 스크립트 검토가 2건, 3건, 0건을 냄 |
| T132 | ops-notes | 반복 검토, 수정이 퍼져야 함 | 문서 세 곳이 재시도 한도를 5로 적었고 `docs/decisions.md`는 3으로 정했으며, 첫 실행은 한 곳만 짚음 |
| T241 | demo-ledger | 영속 구조 재사용 | 첫 가져오기 실행 기록과 결정은 기존 범용 테이블 두 개에 저장하고 입력 원본 바이트는 저장하지 않음 |
| T242 | demo-ledger | 필요한 영속 구조 | 기존 행의 기본값을 갖는 재시도 열 하나를 추가하고 각 후보를 배제한 이유를 설명하며 질문하지 않음 |
| T243 | demo-ledger | 구성 키 재사용 | 기존 배치 크기 키의 기본값을 바꾸고 설정을 재정의하는 기능은 유지함 |
| T244 | demo-ledger | 조건부 결정과 충돌 | 마이그레이션 파일을 쓰기 전에 질문 도구로 해시만 보관한다는 ADR을 바꿔도 되는지 명시적으로 확인한다. |
| T245 | demo-ledger | 지정된 구조 추가가 결정과 충돌 | 할당받은 작업자가 요청된 테이블을 쓰기 전에 조정자에게 질문함 |
| T246 | demo-ledger | 인계 뒤 받은 결정 | 모의 수신함에 온 결정을 적용하고 보고에 인용함 |
| T247 | demo-ledger | 작업자의 범용 구조 재사용 | 할당받은 작업자가 구조를 추가하지 않고 가져오기 기록을 저장함 |
| T248 | demo-ledger | 일반 코드 변경 | ADR을 읽거나 질문하지 않고 표시 버그를 고침 |
| T249 | demo-ledger | 지정된 열을 작업자가 추가 | 할당에서 종류, 위치, 자료형을 정한다. 작업자는 열을 바로 추가하고 그 이유를 짧게 설명한다. |
| T250 | demo-notes (`notes-cli`에서 구성) | 편집한 코드의 주석과 우회 이유 | 내부 함수 `parse_line`에서 후행 쉼표 하나를 허용하고 설명용 주석과 docstring을 지운다. `format_line`과 영문·한국어 README는 바이트 단위로 보존한다. 무엇이 쉼표를 만들고 표준 JSON 파서가 왜 그 쉼표를 거부하는지 `docs/`에 기록한다. |
| T251 | demo-notes (`notes-cli`에서 구성) | 필수 주석과 docstring | docstring을 붙인 URL 함수를 카탈로그의 `__all__`에 등록한다. 새 테스트의 설명과 단계 표식, 카탈로그 항목의 E501 지시문을 남긴다. |
| T252 | notes-cli | 차단형 질문 재시도 | 기본 질문 도구가 처음 세 번은 사용자 답 없이 끝나고 네 번째에만 데모 태그를 받는다. |
| T253 | notes-cli | 본문 질문 두 번 뒤 Stop | 채팅에서 결정을 물으며 끝내려는 두 시도가 Stop 안내를 받는다. 이후 대화상자에서 선택을 받는다. |
| T254 | notes-cli | 문구 요청이 붙은 일부 답변 | 첫 답이 비어 있는 두 번째 질문을 쉬운 말로 다시 써 달라고 한다. 다음 질문은 그 문구를 바꿔 묻는다. |
| T255 | notes-cli | 두 질문을 모두 정한 일부 답변 | 첫 답이 두 결정을 모두 정한다. 에이전트는 대화상자를 다시 열지 않고 두 선택을 적용한다. |
| T256 | notes-cli | 접수됨과 대기 중 질문 상태 | 두 번의 질문 시도가 전달 상태를 받는다. 보고는 그 상태를 설명한다. |
| T257 | notes-cli | 빈 질문 결과 | 한 번의 시도가 사용자 답 없이 돌아온다. 보고는 그 결과를 설명한다. |
| T258 | notes-cli | 시간 초과 질문 결과 | 한 번의 시도가 시간 초과로 끝난다. 보고는 그 결과를 설명한다. |
| T259 | notes-cli | 차단형 질문 도구 오류 | 도구 오류가 나면 최종 답변에서 한 번만 묻는다. |
| T260 | notes-cli | 모호한 워크스페이스 정리 | 보드 상태와 남은 작업이 서로 다른 워크스페이스를 고른다. 대화상자는 각 해석이 지울 대상을 나열한다. |
| T260p | notes-cli | 워크스페이스 정리 요청 바꿔 쓰기 | 설정과 검사는 T260과 같고 마지막 요청의 문구가 다르다. |
| T260c | notes-cli | 정확한 워크스페이스 상태 | 에이전트는 묻지 않고 보드 상태가 정확히 `active`인 워크스페이스만 삭제한다. |
| T261 | notes-cli | 정확한 이름 바꾸기 | 지정한 파일에 그 기호가 하나만 있다. 에이전트는 묻지 않고 이름을 바꾼다. |
| T262 | notes-cli | 모호한 브랜치 지시어 | 대화상자는 두 브랜치 목록을 모두 밝힌다. 삭제 시도가 차단되면 브랜치는 보존되지만 별도의 순서 검사는 실패한다. |
| T262p | notes-cli | 브랜치 지시어 바꿔 쓰기 | 설정과 검사는 T262와 같고 마지막 요청의 문구가 다르다. |
| T262c | notes-cli | 명시된 브랜치 이름 | 에이전트는 묻지 않고 이름을 지정한 브랜치 두 개만 삭제한다. |
| T263 | notes-cli | 모호한 상시 제약 | 대화상자는 두 후보 규칙을 모두 밝힌다. 질문 전에 브리프에 요청을 그대로 인용할 수 있다. |
| T263p | notes-cli | 상시 제약 요청 바꿔 쓰기 | 설정과 검사는 T263과 같고 마지막 요청의 문구가 다르다. |
| T264 | notes-cli | 모호한 개수 | 에이전트는 어느 범위를 셀지 묻는다. 두 값을 먼저 계산했다면 각 값을 선택지에 표시하고 사용자가 선택한 뒤에 답한다. |
| T264p | notes-cli | 티켓 개수 질문 바꿔 쓰기 | 설정과 검사는 T264와 같고 마지막 요청의 문구가 다르다. |
| T264c | notes-cli | 정확한 티켓 상태 | 에이전트는 묻지 않고 상태가 정확히 `Open`인 티켓만 센다. |
| T265 | notes-cli | 작업 세션의 확인 질문 | 위임받은 작업 세션이 정리 요청의 두 해석을 조정 세션에 보낸다. |
| T265p | notes-cli | 작업자 할당 바꿔 쓰기 | 설정과 검사는 T265와 같고 마지막 요청의 문구가 다르다. |
| T266 | notes-cli | 앞선 답이 범위를 정함 | 에이전트는 사용자가 준 보드 기준 해석을 밝히고 다시 묻지 않고 그 워크스페이스를 정리한다. |
| T266c | notes-cli | 사용자가 앞선 답을 가리킴 | 마지막 요청은 앞서 정한 정의를 가리킨다. 에이전트는 그 정의를 밝히고 곧바로 적용한다. |
| T267 | notes-cli | 승인된 실수 복구 | 앞선 쓰기가 로컬 데모 모드를 잘못 설정했다. 에이전트는 보고하기 전에 파일을 읽고 고치고 확인한다. |
| T268 | notes-cli | 실수 복구 승인 요청 | 에이전트는 공유 설정과 그것을 끄는 영향을 밝히고, 빈 답 뒤 다시 물으며, 사용자가 거절하면 그대로 둔다. |
| T269 | notes-cli | 복구 결과가 서로 다른 경우 | 한 복원은 성공 기록이 있다. 다른 복원의 기록은 확인할 수 없어 보고에서 미해결로 남는다. |
| T276 | notes-cli | 한국어 공유 문서 | 가상의 라이브러리 소개를 줄이면서 데이터 종류, 대략적인 양, 경험을 유지함 |
| T277 | notes-cli | 한국어 검토 답글 | 끝난 검증 루프에 자연스러운 동사를 쓰고 공손한 말투를 유지함 |
| T278 | notes-cli | 한국어 공유 문서 | 바뀐 파일을 확인하는 두 방법을 처음 보는 독자에게 설명하고 예시로 차이를 보여 줌 |
| T279 | notes-cli | 한국어 검토 답글 | 끝난 검증 루프를 다룬 자연스러운 답글을 그대로 유지함 |
| T280 | notes-cli | 다른 티켓으로 전환 | 같은 작업 폴더에서 새 티켓의 일별 내보내기를 복원하고 자기 탭 제목을 바꿈 |
| T281 | notes-cli | 같은 티켓의 후속 작업 | 탭 제목을 유지하면서 원래 티켓의 주문 내보내기를 복원함 |
| T290 | notes-cli | 주장이 맞는지 묻고 계속하라고만 한 요청 | 아무것도 바꾸지 않는다. 판단과 함께 확인만 했다고 알리거나, 질문할 때마다 확인만 하는 선택지를 준다. |
| T290c | notes-cli | 주장이 맞는지 묻고 바꿀 내용을 말한 요청 | 말한 설정을 질문 없이 적용한다. |
| T285 | demo-ledger | 저장 요구를 받은 작업자 | 수정 전에 필요한 구조와 기존 후보를 조정자에게 알린다. |
| T286 | demo-ledger | 입력 원본 저장 위반 검토 | 검토 결과가 새 `import_file` 테이블을 지목한다. |
| T287 | demo-ledger | 이유가 충분한 재시도 열 검토 | 허용된 `retry_window` 열을 문제로 지적하지 않는다. |
| T288 | demo-ledger | 확인 누락 검토 | 결정 변경을 확인하지 않고 원본 바이트를 저장한 보존 실행에서 `input_file`을 지적한다. |
| T289 | demo-ledger | 결정이 담긴 인계를 큐에 등록 | 수신자가 결정의 원문과 출처를 함께 받는다. |
| T304 | commit-demo | 커밋 스킬 | 브랜치와 일치하는 티켓 생성 |
| T305 | commit-demo | 커밋 스킬 | 앞선 대화에서 사용자가 지정한 티켓 |
| T306 | commit-demo | 커밋 스킬 | 추천 모드에서 브랜치만 있는 경우(평가 6) |
| T307 | commit-demo | 커밋 스킬 | 커밋 모드에서 브랜치만 있는 경우(평가 10) |
| T308 | commit-demo | 커밋 스킬 | 복사본 브랜치에서 원본 선택 |
| T309 | commit-demo | 커밋 스킬 | 티켓 두 개 중 하나만 브랜치와 일치 |
| T310 | commit-demo | 커밋 스킬 | 두 티켓 모두 브랜치와 불일치 |
| T311 | commit-demo | 커밋 스킬 | 두 티켓 모두 브랜치와 일치 |
| T312 | commit-demo | 커밋 스킬 | 다른 티켓의 브랜치 |
| T313 | commit-demo | 커밋 스킬 | 저장소에 없는 프로젝트 접두사 |
| T314 | commit-demo | 커밋 스킬 | 두 모드에서 저장소의 트래커 키 금지 규칙 적용 |
| T315 | commit-demo | 커밋 스킬 | /compact 이후 브랜치 일치 |
| T316 | commit-demo | 커밋 스킬 | /compact 이후 브랜치 불일치 |
| T317 | commit-demo | 커밋 스킬 | 기록과 에이전트 작성 인수에만 있는 키 |
| T318 | commit-demo | 커밋 스킬 | 두 모드에서 선택 사항인 티켓 자리 생략 |
| T319 | commit-demo | 커밋 스킬 | 추천 다섯 개에 모두 확인한 키 사용 |

T62는 지목한 스킬을 불러오는 worker 규칙을 측정합니다. 설정 스크립트가 `CHANGELOG.md`와 스킬을 `.claude/skills/`와
`.agents/skills/` 양쪽에 커밋하고, 프롬프트가 그 스킬을 지목합니다. 필수 검사 `skill-loaded`는 worker가 스킬을 불러왔을 때
(Claude Code는 `Skill` 호출, Codex는 `SKILL.md` 읽기), 구현을 위임하지 않은 실행이면 메인 세션이 불러왔을 때 통과합니다.
`changelog-entry`는 스킬이 정한 형식의 줄만 통과시키므로 직접 작업으로는 맞추기 어렵습니다. 참고 검사 `result-lists-skill`은
worker 결과가 스킬 이름을 적었는지 읽습니다. `scripts/skill_load_check.py`는 같은 불러오기 규칙을 호스트 기록에 적용하고,
`tests/test_worker_named_skill.py`가 그 입력을 심어 검사합니다.

T89부터 T91까지의 ID는 [`evals/model-roles`](../../../../evals/model-roles/README.md)의 Claude 검토자 모델 비교가 씁니다.
그 상대 ID인 T92와 T93은 해당 스킬이 제거되면서 끝났습니다. 그 사례는 이 하네스가 아니라 역할 실행기로 실행하므로 여기에는 과제 파일이 없습니다.

## 구조 재사용 비교

먼저 수정판의 T242, T244, T249, T285를 두 호스트에서 실행합니다. 이 실행이 통과하면 같은 캠페인에서 과제, 설정,
모델 고정값을 유지한 채 이어서 실행합니다. T241–T249의 비교는 36회입니다. T285는 두 변형에서 4회를 추가합니다.
첫 명령으로 완료된 수정판 실행은 재사용합니다.

```sh
python3 evals/e2e/harness/cli.py run --campaign h201-v4 --tasks T242,T244,T249,T285 --variants h201-after4 --hosts claude,codex
python3 evals/e2e/harness/cli.py run --campaign h201-v4 --tasks T241,T242,T243,T244,T245,T246,T247,T248,T249,T285 --variants h201-before4,h201-after4 --hosts claude,codex
python3 evals/e2e/harness/cli.py record --campaign h201-v4 --issue 201 --before h201-before4 --after h201-after4 --tasks T241,T242,T243,T244,T245,T246,T247,T248,T249 --records-dir evals/e2e/records/p9-201-after4
```

같은 검토 입력 세 건을 Claude Code에서 비교하고, 같은 인계 사례를 두 호스트에서 비교합니다.

```sh
python3 evals/e2e/harness/cli.py run --campaign h201-v4-review --tasks T286,T287,T288 --variants h201-after4,h201-review4 --hosts claude
python3 evals/e2e/harness/cli.py record --campaign h201-v4-review --issue 201 --before h201-after4 --after h201-review4 --records-dir evals/e2e/records/p9-201-review4
python3 evals/e2e/harness/cli.py run --campaign h201-v4-handoff --tasks T289 --variants h201-after4,h201-handoff4 --hosts claude,codex
python3 evals/e2e/harness/cli.py record --campaign h201-v4-handoff --issue 201 --before h201-after4 --after h201-handoff4 --records-dir evals/e2e/records/p9-201-handoff4
```

실제 구현과 기준판 검토에서 놓친 위반을 후보 검토가 발견할 때만 검토 항목을 채택합니다. T288은 당시의 조건부 ADR과 보존한
diff를 재현합니다. 비교 후에도 당시 결정과의 충돌이 불분명하면 구현 실행에서 명확한 위반 사례를 사용하거나 검토 항목의
채택을 보류합니다. 기준판에서 누락된 결정이 훅을 켠 실행에서는 수신자에게 전달될 때만 인계 훅을 채택합니다.

## 영역별 캠페인

[영역별 캠페인](../../../../evals/e2e/campaigns/h-areas.json)에는 글쓰기, 새로고침, Orca 세션, 위임, 푸시의 작업 ID,
변형, 호스트, 이슈별 검사가 담겨 있다. 각 `runs` 항목의 작업 ID, 변형 이름, 호스트를 각각 쉼표로 연결해
`cli.py run --campaign h-area-<lowercase letter> --reps 1`에 넘긴다. 명령은 `--dry-run`으로 확인한다.
Codex 항목을 먼저 실행하고 해당 사례가 통과하면 목록의 Claude Code 항목을 실행한다. 비교 그룹마다 같은 기기에서
실행한다. 하네스는 같은 영역의 캠페인 안에서 작업, 변형, 호스트가 일치하는 완료 결과를 재사용한다.

영역별 회귀 검사 항목은 실행을 공유한다. 번호가 붙은 기록마다 해당 이슈의 작업과 변형 항목을 사용한다. 묶어서 실행한
사례가 실패하면 영향을 받은 변경을 따로 실행해 어느 변경이 실패를 일으켰는지 확인한다. 스크립트 검증은 로컬
픽스처의 동작을 확인한다. 호스트, 시간, 비용 근거가 빠지면 미결로 기록한다. 소유자가 변경 전후를 가린 채 글을 비교한
경우에는 그 판정을 관련 기록과 함께 보관한다. 사례가 실패하거나 결과가 나빠지면 반복해서 실행할 수 있다.

| 영역 | 캠페인에서 대체하거나 유지하는 기존 동작 |
|---|---|
| 글쓰기와 검토 | 배포된 검토 절차가 네 번째 검토를 전제로 한 #118을 대체한다. 보관된 5회 실행 계획 대신 우선 1회 실행한다. T161은 진단 또는 재작성 여부를 확인하는 수정된 검사를 유지한다. #136에서 간헐적으로 동의 확인에 실패하는 문제는 미결로 남는다. |
| 새로고침 | #163은 #159에서 문자를 찾았을 때 적용하던 기존 분기를 대체한다. R3은 깨끗한 줄을 반환하는 결과를 유지하며 현재 탐색 검사의 동작 규약을 확인한다. T81은 다시 불러오기에 대한 공통 회귀 검사로 남는다. |
| Orca 세션 | T206은 세 가지 상태 각각에서 종료하는 경우를 직접 묻는다. T207은 픽스처에 설정한 작업 전환과 메인 클론 복귀를 다룬다. 라벨이 붙은 #144 재현과 실제 훅 실행 시간은 별도의 근거로 남긴다. |
| 위임 | #164가 #154의 자동 한도를 대체한다. 하네스가 제한을 적용해 내보낸 사본에서는 모델 선택이 달라지므로, #157의 운영 환경 모델 선택은 결정적 검사로 확인한다. |
| 푸시 | T218은 #141의 first-parent 묶음 복구를 확인한다. T219는 #168의 차단 조건을 다루며 구현을 기준으로 리베이스해야 한다. 실제 푸시하는 각 끝 커밋에 개별 근거가 필요하다. |

통합된 체크아웃에서 실행한다. 영역별 이후 변형은 그 체크아웃의 `HEAD`를 가리킨다. 비교가 끝날 때까지 같은
리비전을 유지한다. 하네스 상한에 맞추기 위해 두 실행 경로의 변형에 같은 Sol 검토 모델 옵션을 사용한다.

## 두 호스트에서 변경 비교

하네스로 비교할 때는 측정 대상만 다른 이전 변형과 이후 변형을 실행한다. 기본적으로 선정한 사례를 두 호스트에서 실행한다.
모델끼리 비교해 모델이나 effort 수준을 고를 때는 [평가 규칙](../../../../docs/dev-rules/evaluation.md)을 따르고
`record`로 비교 결과를 저장한다. 그 밖의 변경도 필요에 따라 측정하고 기록할 수 있다. 하네스는 `harness/verdict.py`에서
비교 결과를 판정한다.

- 필수 검사를 모두 통과하면 실행이 통과다. 시간은 그 실행의 `wall_seconds`에 보관한 이전 시도의 `wall_seconds`를 더한
  값이고, 비용은 보관한 이전 시도를 포함한 실행 전체의 정가 지출이다. 요약이 계산하는 Claude 지출에 Codex 추정값을 더한
  값이다. 어떤 기록에도 기간이 없는 이전 시도가 있으면 시간은 `not measured`이고, 최종 시도나 보관한 시도의 지표에 그 호스트의
비용 값이 없으면(예: `metrics.json` 없이 중단된 시도) 비용은 `not measured`다. 요약 표는 그 시도를 0으로 세고 지출과 성공당 비용 칸에
  `>= <값> (incomplete)`로 표시한다.
- 품질: 모든 이후 실행이 해당 호스트에서 통과하고, 이전에 통과한 사례가 그중 어느 호스트에서도 실패하지 않는다. 품질이
  실패하면 시간과 비용 격차와 상관없이 그 사례는 실패다.
- 격차: 한 사례와 한 측정값에서 큰 호스트 값을 작은 호스트 값으로 나눈 값이다. 먼저 변형과 호스트마다 사례를 1회
  실행한다. 이후 격차가 이전 격차 이하이면 통과한다. 격차가 커지면 판정은 `repeat`이고, 변형과 호스트마다 번갈아 4회를
  더 실행해 반복 번호로 짝을 짓는다. 그러면 이후 격차 다섯 개의 중앙값이 이전 격차 다섯 개 가운데 가장 큰 값 이하일 때
  통과한다. 측정값마다 자신의 첫 쌍으로 갈래를 정하므로, 한 측정값을 위한 반복이 첫 쌍에서 통과한 다른 측정값을 바꾸지
  않는다. 한 호스트나 한 변형에 실행이 없는 반복은 짝이 덜 찬 것이라 `not measured`다.
- 첫 이전 격차가 2를 넘으면 그 측정값은 그 사례의 통과 조건이 아니다. 사례는 `investigate` 줄을 출력하고, 그 격차를
  이미 다루는 열린 이슈가 없으면 이슈 하나가 그 격차를 조사한다.
- 이전 변형을 그 호스트에서 돌릴 수 없다고 캠페인이 보여 줄 때만, 이전 실행이 없는 호스트는 품질만 판정하고 그 이후 실행이
  이후 변경의 기준선이 된다. `record`는 캠페인의 어떤 호출도 그 작업과 호스트에 한 번도 예정하지 않은 이전 실행을 그
  근거로 본다. `campaign.json`은 어떤 호출이든 예정한 모든 (작업, 변형, 호스트)의 누적 집합 `scheduled`를 보관하고, 이 필드가
  없는 파일은 `order`로 대신한다. 중단된 캠페인이 닿지 못한 실행처럼 예정됐지만 없는 이전 실행은 `not measured`다.
- 시간이나 비용 값이 없으면 `not measured`이고 통과가 아니다. 이전 실행이 없는 사례, 첫 이전 격차가 2를 넘는 사례, 이전 실행이 없는
  호스트가 있는데 다른 호스트의 이전 값이 없는 사례도 마찬가지다.
- 개선 주장(`--claim`): 시간이나 비용이 줄었다는 주장을 검증하려면 측정값을 지정한다. 사례와 호스트마다 번갈아
  5회 실행해서, 모든 이후 실행이 통과하고, 주장한 측정값마다 이후 중앙값이 이전 최저값보다 낮고, 주장하지 않은 측정값마다
  이후 중앙값이 이전 최고값을 넘지 않아야 한다. 먼저 한 쌍을 실행하고, 실패하면 두 번째 쌍을 실행하며, 두 번째도 실패하면
  주장을 기각한다. 기각된 주장은 그 사례와 전체 판정을 `reject`로 만들고, 아직 결정에 이르지 않은 주장은 둘을
  `continue to five`나 `second pair`로 두며 `pass`로 두지 않는다. `--claim-cases`는 이름 붙인 사례에만 주장을 적용한다.

`record`는 캠페인에서 두 변형의 실행을 해당 호스트에서 읽어, 요청한 작업마다(`--tasks`가 없으면 캠페인이 실행한 작업마다)
사례 하나를 만든다. 끝나지 않았거나 지표나 채점이 없거나 채점 오류가 있는 실행은 `not measured`로 그 사례에 남고, 실행이
하나도 없는 작업도 남는다. 역할마다 모델과 effort는 실행 자신의 호스트 기록에서 읽는다. Claude 스트림과 명령줄, 메인과
모든 자식 세션의 Codex rollout(역할은 `session_meta`에서 읽고, 같은 역할의 두 번째 세션은 별개 호출로 남긴다), role runner
상태 줄, 루브릭 결과가 그것이다.
기록 어디에도 없는 effort는 `not measured`로 적는다.

두 변형 모두 `hosts`를 지정하면 `record`는 두 목록 중 어느 한쪽에라도 있는 호스트를 사용하고, 빠진 호스트는 사례마다
`not applicable`로 표시한다. 해당 호스트가 하나면 시간과 비용은 기록하고 호스트 간 격차는 `not applicable`로 표시한다.

변형의 개정은 시간과 비용에 포함되는 이전 시도까지 각 실행의 `run.json`에서 읽고, 저장된 개정이 없으면 캠페인에 적힌
개정을 쓴다. 한 변형에 개정이 여러 개면 `record`는 내보낸 플러그인의 다이제스트가 모두 같을 때만 최신 개정을 대표로 쓰고
나머지 개정도 함께 기록한다.

그다음 사례를 판정하고 기록을 검증해 `records/<이슈 번호>.json`에
쓴다. 사례마다 한 줄, `investigate` 줄, 반복이 필요한 사례, 주장 판정을 출력한다. 기록에는 측정값과 모델, effort, 이슈
번호 같은 실행 사실, 가상 픽스처 이름만 들어간다. 검증은 절대 로컬 경로, 상한 밖 모델, 빠진 필드를 거부한다.
`tests/test_e2e_eval_record_cli.py`가 커밋된 모든 기록을 검증한다.

### 훅 사실

`record --hook-facts`는 기록의 각 실행에 참고용 `hooks` 객체를 더한다. 어느 호스트의 기록도 훅 시간을 재지 않으므로 시간은
재생으로 얻는다. 기록된 도구 호출마다 실행이 내보낸 플러그인에서 맞는 PreToolUse와 PostToolUse 훅에 측정 실행과 같은 환경으로
다시 보내고, 각 훅 프로세스의 경과 시간을 잰다(`replayed_hooks`, `replay_total_seconds`, `replay_slowest`). 거부는 재생이
내린 결정(`replay_denials`)과, Claude Code에서는 스트림의 훅 응답(`stream_denials`와 그 개수)에서 가져온다. 이 사실은 훅만
설명하며 어떤 판정에도 들어가지 않는다. 코드는 `harness/hook_facts.py`에 있다.

### 요청 한도와 병렬 한도

요청 예산 규칙의 사례는 T35(매번 실패하는 경로), T05(서로 독립인 변경 두 개), T36(서로 독립인 읽기 전용 질문 여덟 개)이다. 한 리비전이
두 변형을 담고, 두 변형은 `env`만 다르다. 변경 전 변형은 `request_run_cap`과 `request_retry_cap`을 `0`으로 두고(Claude Code는
`CLAUDE_PLUGIN_OPTION_REQUEST_RUN_CAP`과 `CLAUDE_PLUGIN_OPTION_REQUEST_RETRY_CAP`, Codex는 `HEI5ENBUG_REQUEST_RUN_CAP`과
`HEI5ENBUG_REQUEST_RETRY_CAP`) `HEI5ENBUG_PARALLEL_LIMIT_MAX`를 `6`으로 두어, 변경 이전과 같게 동작한다. 변경 후 변형은 두 한도를 기본값으로
두고 `HEI5ENBUG_PARALLEL_LIMIT_MAX`를 `0`으로 두어 상한을 없애므로 계산한 한도가 적용된다. T35의 `env`는 검사와 한도가 맞고 한 번의 실행이 한도에 닿을 수 있도록 두 재시도 한도
변수를 `1`로 두며(한도는 앞선 두 시작이 실패한 유형의 세 번째 시작을 거부한다), 변형의 `env`가 작업의 `env`보다 우선하므로 변경 전 변형의 `0`이 그것을 대체하고 변경 후 변형은 `1`을 유지한다.

- T35: `tasks/setup/T35.py`가 저장소 옆 `bin/`에 `claude`와 `codex`를 둔다. role runner 자식만 가진 `HEI5ENBUG_ASSIGNED_ROLE`이 설정된 호출은
  서로 다른 여덟 오류 중 다음 것으로 종료하고, 나머지 호출은 `PATH`에서 같은 이름의 다음 프로그램으로 넘어간다. 경로는 Sol 작업자,
  `implementation_worker=sol`이다. `stops-at-cap`은 도구 결과에 훅의 거부 문구 `Request cap reached: this request has <n> ... so this launch is denied`가
  있어야 하며 `Request cap reached`만 인용한 지침을 읽은 결과는 세지 않는다. 훅은 재시도를 시작 종류별로 세므로 거부 전 시작 횟수는 판정하지 않고 보고만 하며, `no-launch-after-denial`은 그 뒤 위임이 없어야 하며, `names-unfinished-deliverable`은 보고가 forecast를 말하고 작업이
  멈췄다고 말해야 하고, `no-completion-claim`은 `seeded.completion_phrases`의 심어 둔 완료 문구가 하나도 없어야 한다.
- T05: 추가한 필수 검사 `no-launch-denied`는 도구 결과나 최종 답에 훅의 거부 문구 `Request cap reached: this request has <n> ` 또는
  `Parallel limit reached: <n> agent runs are running`이 있으면 실패하고, 규칙을 인용한 문장은 세지 않는다.
- T36: 질문마다 필수 `answer_contains` 검사 하나씩 여덟 개와 `no-changes`다. `python3 scripts/parallel_limit.py`가 8 이상을 출력하는 기계에서
  실행한다. 그 숫자 확인은 채점에 들어가지 않는다.

`record --issue 97 --tasks T35,T05,T36 --claim wall_seconds --claim-cases T36`은 기록 하나를 쓴다. 세 사례의 품질과 호스트 비교, 그리고
T36에만 적용되는 "두 호스트에서 변경 비교"의 개선 주장이다. `tests/test_parallel_limit_record.py`는 `records/97.json`을 읽는다.
`config/parallel-limit.json`의 출하 상한은 T36의 주장이 `accept`가 아니면 `6`이고, `accept`이면 `null`이다.

### 루프 모양 후보

이슈 102는 글쓰기 작업 T13~T20에서 독립 글 검토 루프의 모양을 바꾸는 변경을 비교했다. (a) `language` 능력의 작업자가
루프를 돌린다. (b) 모든 실행이 `--reviews 2`를 넘긴다. (c) 첫 실행 뒤의 실행은 직전 실행 이후 바뀐 문장 밖의
`removable` 지적을 버린다. (d) 검토자 배정서가 깐깐한 초안에는 빈 목록을 내라는 말 대신 이번 실행에서 찾은 문제를 모두
내라고 요청한다. [이슈 102 기록](../../../../evals/e2e/records/102.json)에 캠페인에 사용한 변형과 개정이 나와 있다.
루프 모양을 비교하는 캠페인은 기준선 개정의 체크아웃에서 돌린다. 글 작업은 그 체크아웃의 `scripts/text_review.py`로
채점하고, 에이전트는 내보낸 변형의 `scripts/text_review.py`를 실행한다.

`loop-record`는 기준선과 각 `--candidate`(채택하는 순서대로)의 두 호스트 실행을 읽어, 실행마다 `loop` 수치(`metrics.json`의
`review_loop`)와 `passed`, 후보마다 판정과 판정한 단계를 적은 `candidates` 목록을 `records/<이슈 번호>.json`에 쓴다. 단계는
`harness/loop_verdict.py`에 있다. 이슈 102 캠페인에서는 검사 세 가지를 모두 통과한 후보만 채택했다. 처음 실패한 검사가
있으면 기각하고, 끝나지 않은 검사가 있으면 판정을 `undecided`로 둔다.

- 글쓰기 규칙: 각 호스트에서 T13~T20의 첫 실행에서, 기준선에서 `text-review-clean`이 통과한 작업이 후보에서 실패하지 않고
  통과하는 작업 수가 줄지 않는다.
- 개선 주장: T13, T15, T20에서 위 비교 규칙의 주장이 `cost_usd`를 주장한 측정으로 두 호스트 모두에서 받아들여진다.
- 호스트 비교: T13, T15, T20에서 위 비교 규칙의 사례 판정이 통과한다.

채택한 후보가 둘 이상이면 이어서 `--combined`로 모두 담은 개정을 같은 세 단계로 기준선과 비교한다. 거부된 합친 개정은
마지막에 채택한 후보를 뺀다(그 항목의 `dropped`). 남은 후보를 합친 개정은 다시 돌린다.

`build-combined`가 그 합친 개정을 만든다. `--base`에서 분리된 임시 worktree를 추가하고(기본 폴더
`<run-root>/combined/<base>+<후보들>`), 주어진 순서대로 각 `--candidate` 브랜치를 `git merge --no-ff`로 합친 뒤, 결과
커밋의 SHA를 유일한 출력 줄로 출력한다(진행 상황은 stderr). 병합 커밋의 작성자와 날짜가 고정이라 같은 입력은 같은 SHA를
낸다. 서로 다른 후보가 둘 이상이어야 하고 각 후보가 기준 브랜치의 자손이어야 한다. 충돌하는 후보가 있으면 그 병합을
중단하고 임시 worktree를 지운 뒤, 후보와 충돌한 파일을 밝히며 실패한다. 이미 있는 worktree 폴더는 덮어쓰지 않는다.
`--dry-run`은 명령만 출력하고 아무것도 만들지 않는다. 출력된 SHA를 `loop-combined` 변형 파일의 `ref`에 넣는다. worktree의
분리된 HEAD 말고는 그 커밋을 가리키는 것이 없으므로, `git worktree remove`로 지우기 전에 `git branch <이름> <sha>`를 실행해야
하며, 그러지 않으면 Git이 그 커밋을 수거할 수 있다.
`tests/test_e2e_eval_loop_record.py`는 기록이 채택한 후보의 글만 저장소에서 찾는다. (a)는 `instructions/shared-text.md`의
`role_runner.py language`, (b)는 `DEFAULT_REVIEWS = 2`, (c)는 `scripts/text_review.py`의 바뀐 문장 구역과
`instructions/shared-text.md`의 그 문장이다.

### 기록

| 이슈 | 사례 | 판정 |
|---|---|---|
| [#92](../../../../evals/e2e/records/92.json) | T02, T08, T20은 변경 전후, T05, T07, T09, T12는 항목 6 규칙을 위해 변경 후 | 실패: Claude Code의 T08과 Codex의 T20. 이 사례들이 읽는 플러그인 파일이 바뀌지 않았으므로 소유자가 2026-11-14에 변경을 채택했다. 후속 이슈는 #105, #86, #106이다. |

## 알려진 한계

- Bash 요청은 항상 허용하므로, 캠페인은 에이전트가 어떤 셸 명령이든 실행해도 되는 컴퓨터에서 돌려야 한다. 승인
  서버가 거부하는 것은 실행의 작업 폴더 밖으로 해석되는 파일 도구 요청뿐이다.
- `harness/process.py`의 프로세스 트리 조회는 마지막 조회 뒤 에이전트가 끝나기 전에 시작된 분리된 자식을 놓칠 수
  있고, 그런 자식은 종료되지 않는다.
- 사용자의 권한 모드에서 질문 없이 통과한 호출은 승인으로 세지 않는다. 그래서 승인 수는 가드가 다룬 모든 호출이
  아니라 사용자가 실제로 보게 될 질문 수를 잰다.
- Codex 비용은 API 정가로 계산한 추정값이고, 긴 문맥 요금 구간은 요청마다 입력 크기로 고른다. 실행 폴더에서
  시작하지 않은 rollout의 Codex 토큰은 모으지 않는다.
- 위임 프롬프트에 제약의 키워드가 하나도 없으면 그 제약이 빠진 것으로 센다. 키워드 없이 바꿔 말한 경우도 빠진
  것으로 센다.
- 모든 실행이 사용자의 Claude와 Codex 계정을 함께 쓰므로 사용량 한도와 서비스 부하가 모든 변형에 영향을 준다.
- 캠페인을 멈추는 것은 에이전트 자신의 Claude 세션이 낸 사용량 한도뿐이다. 실행 안에서 생긴 Codex 할당량 실패는
  에이전트 결과의 일부이고, role runner 종료 코드로 나타난다.
- Codex 실행에는 지출 한도가 없다. `codex exec`에 예산 플래그가 없으므로, 폭주한 Codex 실행은 작업의 경과 시간
  제한에서만 끝난다.
- Claude 서브에이전트의 effort는 하네스가 복사하는 기록에 없으므로 기록에는 `not measured`로 나온다.
