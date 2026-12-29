# 다른 저장소 작업

> 영어 원본: [cross-repository.md](../../../instructions/cross-repository.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

현재 세션의 작업 디렉터리가 속한 작업 저장소가 아닌 다른 Git 저장소의 파일을 변경하기 전, 에이전트
세션을 시작하기 전, 다른 에이전트 세션에 메시지를 보내기 전에 이 문서를 읽는다.
다른 저장소를 읽기만 할 때는 이 절차가 필요 없다.

대상 저장소에서 이 작업의 브랜치를 사용하는 worktree에서 변경한다. 기본 브랜치의 주 클론처럼 다른 브랜치를
사용하는 체크아웃에는 다른 작업이 있을 수 있으므로 그곳에서 변경하지 않는다.
변경을 맡은 주체는 대상 저장소의 지침, 훅, 브랜치 규칙을 따른다.

## 어느 앱을 쓸지

다른 앱이 열려 있어도 이 세션이 실행되는 앱에서 세션을 시작하고, 메시지를 보내고, 일을 넘긴다. 사용자가 앱을 정하면 그
앱을 쓴다.

| 환경 | 앱 |
|---|---|
| `ORCA_TERMINAL_HANDLE`만 있음 | Orca |
| `HC_TERMINAL_ID`만 있음 | Herdr |
| 둘 다 있거나 둘 다 없음 | `python3 <Source directory>/scripts/session_app.py`가 출력하는 `app`. `null`이면 둘 다 실행 중이 아니므로 "Orca와 Herdr가 없을 때"를 따른다. |

앱이 Herdr이면 [Herdr 세션](herdr-sessions.ko.md)을 읽고, 아래의 모든 `orca` 명령 대신 그 문서의 명령을 쓴다.

## Orca worktree

앱이 Orca이면 Orca CLI를 사용한다. 이 파일에 없는 플래그가 필요하면
`orca skills get orca-cli`를 한 번 실행한다. Orca에서 저장소를 둘 이상 변경하는 작업을 시작하거나 그런 작업에
참여하기 전에 [Orca worktree 그룹](orca-groups.ko.md)을 읽는다.

### 세션 위치

여러 저장소를 변경하는 티켓은 [그룹 구성](orca-groups.ko.md#그룹-구성)에서 각 구성원의 작업을 누가 맡을지 정한다.
아래 규칙은 그 작업에 Orca 세션이 필요한 경우에 적용한다.

이 저장소든 다른 저장소든, 새 에이전트 세션은 모두 Orca가 해당 저장소의 workspace로 이미 나열한 곳 아래에서
시작한다. 그런 workspace가 있으면 독립적인 최상위 worktree를 만들지 않는다. 저장소의 workspace는
`orca worktree list --repo id:<repoId> --json`에서 경로가 해당 저장소의 클론인 항목이다.
새 worktree의 부모는 모두 자기 저장소의 workspace인 `id:<repoId>::<clone path>`이며, 현재 worktree가 그 workspace일
때만 `active`를 쓴다. 다만 사용자가 티켓의 worktree를 묶을 Orca 폴더 workspace를 정했다면 그 폴더가 부모이며,
`orca worktree create`나 `orca worktree set`에 `--parent-worktree folder:<id>`를 쓴다. 저장소를 둘 이상 변경하는
작업에서도 다른 저장소의 worktree 아래에 worktree를 두지 않는다. 그 worktree들은
[Orca worktree 그룹](orca-groups.ko.md)대로 티켓으로 묶는다. 플러그인 훅은 그런 부모를 거부한다.

- 파일을 전혀 수정하지 않는 세션은 작업 저장소에서는 현재 worktree에서, 다른 저장소에서는 대상의 workspace에서
  실행한다. "터미널에서 에이전트 시작"대로 시작하거나, 작업 저장소에서는 Orca orchestration의
  `worker-start --worktree current --model <id> --effort <level>`를 쓴다.
- 파일을 수정하는 세션은 아래 2~6단계로 하위 worktree를 만든다. 작업 저장소에서 Orca orchestration을 쓰면
  `worker-start --worktree new-child --name <branch> --base-branch <base> --model <id> --effort <level>`를 사용하고
  4단계를 적용한다. `new-top-level`은 사용하지 않는다.
- 만들기 전에 그 작업의 기존 worktree와 빈 셸을 다시 쓴다. 다른 작업의 실행 중인 세션을 쓰거나 따로 유지해야 할 브랜치를
  포기하지는 않는다. 플러그인 훅은 기존 worktree의 이름을 되풀이하는 생성과 이 세션의 빈 셸 옆에 여는 새 셸 탭을 거부한다.
- Orca workspace는 에이전트 세션이 들어갈 worktree에만 만든다. Orca 터미널의 세션이 이 머신에서 브랜치 worktree를
  필요로 하고, 그곳에서 이 세션, 내장 서브에이전트, Orca 터미널을 열지 않는 자식 실행과 스크립트만 작업한다면
  `git -C <clone> worktree add <path> -b <branch> <base>`로 만든다. 경로는 존재하지 않아야 하고 기존 체크아웃 밖에 있어야
  하며, 저장소 여럿을 변경하는 작업의 각 구성원도 같다. 이 명령은 리터럴 값만 써서 단독으로 실행한다. 훅은 그렇게
  만든 worktree만 기록하므로 정리가 그것을 찾는다. 플러그인 훅은 다른 형태, 이미 있는 경로, `EnterWorktree` 같은
  호스트 자체 worktree 도구를 거부한다.
- 에이전트 세션이 그곳에서 실행되거나, 사용자가 workspace를 요청하거나, worktree가 다른 호스트에 있어
  [원격 컴퓨팅](remote-compute.ko.md)이 셸을 열려면 workspace가 필요할 때는
  `orca worktree create ... --agent <host> --model <id> --effort <level> --parent-worktree active --json`으로
  workspace를 만든다. 리터럴 값과 `--json`만 써서 단독으로 실행한다. 에이전트가 나중 단계에서 그곳에서 시작되면 에이전트
  옵션 대신 접두어 `HEI5ENBUG_WORKSPACE_FOR=session`을, 사용자가 workspace를 요청했으면
  `HEI5ENBUG_WORKSPACE_FOR=user`를 쓴다. 플러그인 훅은 이 머신용 생성에 이 중 어느 것도 없으면 거부하고 같은 일을 하는
  `git worktree add`를 알려 준다.
- 세션 시작은 `--agent`를 붙인 `orca worktree create`, `orca agent launch`, `orca orchestration worker-start`, 그리고
  `claude`나 `codex`를 실행하는 `orca terminal create`나 `orca terminal send`다. 모두 새 세션의 역할에 따라 모델과
  effort를 적으며, 사용자의 최신 프롬프트가 그것을 정했다면 그것이 우선한다.

  | 새 세션의 역할 | Claude Code | Codex |
  |---|---|---|
  | 구현 worker: 맡은 한정된 변경을 하고 보고하는 세션 | `claude-sonnet-5-6`, `high` | `codex_worker_model`과 `codex_worker_effort` 설정. `auto`이면 [난이도별 worker 모델](model-routing.ko.md#worker-model-by-difficulty)이 정하는 모델 |
  | 그 밖의 세션: 일을 넘겨받거나 조정하고, 이슈를 등록하고, 검토하거나, 역할이 불분명한 세션 | `claude-opus-5-6`, `high` | 레지스트리의 `gpt-sol` 핀, `high` |

  Fable 또는 Astra로 새 세션을 시작하려면 사용자의 명시적 요청이나 확인된 승인이 필요하다.
  세 Orca 명령과 `claude` 명령에는 `--model <id> --effort <level>`로 이 쌍을 전달한다.
  `codex` 명령에는 `-m <id> -c model_reasoning_effort="<level>"`를 쓴다. 플러그인 훅은 모델을 지정하지 않거나
  이러한 요청 없이 예약 모델을 지정한 시작을 차단한다. 플러그인 역할에는 [Astra 사용](model-routing.ko.md#astra-use)을 적용한다.
- 플러그인이 메모리 부족으로 세션 시작을 거부하면 [원격 연산](remote-compute.ko.md)을 따른다. 적합한 환경에
  여유가 없으면 막힌 작업만 알리고 독립적인 작업을 계속한다. 메모리를 반복 조회하지 않는다.
- Orca가 해당 저장소의 workspace를 나열하지 않으면 부모를 지정해 worktree를 만든 뒤
  `orca worktree set --worktree id:<worktree id> --no-parent --json`을 실행한다.
  플러그인 훅이 최상위 worktree 생성을 거부한다.

1. `orca repo list --json`에서 대상을 찾는다. 기존 로컬 클론은 `orca repo add --path <path>`로 등록한다.
   로컬 클론이 없으면 사용자에게 어디에 클론할지 묻는다.
2. 무언가를 만들기 전에 대상에 적용되는 첫 번째 출처를 기준으로 브랜치 이름과 기준 브랜치를 정한다.
   이미 읽은 스킬 또는 플러그인 규칙, 대상의 `AGENTS.md` 또는 `CLAUDE.md` 순서로 확인하고, 없으면 저장소의
   기본 기준 브랜치에서 작업 이름을 딴 짧은 브랜치를 사용한다. 먼저 원격에서 기준 브랜치를 fetch한다.
3. `<host>`는 Claude Code에서는 `claude`, Codex에서는 `codex`이고, `<id>`와 `<level>`은 "세션 위치"의 표에서
   가져온다. 인수인계는 일을 넘겨받게 하는 것이므로 그 밖의 세션 행을 쓴다. `<host command>`는
   `<host> --model <id> --effort <level>`이고, Codex에서는 `codex -m <id> -c model_reasoning_effort="<level>"`이다.
   `<clone>`은 `orca repo list`에 있는 대상의
   경로이고, 대상의 workspace는 `orca worktree list --repo id:<repoId> --json`에서 그 경로를 가진 항목이다.
   `git -C <clone> worktree list --porcelain`에서 선택한 브랜치의 worktree를 찾은 뒤, 아래에서 처음 맞는 경우를 따른다.
   - 그 worktree가 Orca 목록에 자기 항목을 가지고 있다: `orca terminal list --worktree id:<worktree id> --json`으로
     확인한다. 그곳에 에이전트 터미널이 열려 있으면 사용자에게 그 터미널로 작업 요약을 보낼지 묻는다. 없으면
     "터미널에서 에이전트 시작"대로 에이전트를 시작하고 5단계로 진행한다.
   - 그 worktree가 자기 항목이 없다. "세션 위치"에서 만든 Git 전용 worktree도 여기에 해당한다. workspace 안에 있는
     worktree이고, Orca는 workspace의 터미널 중 어느 것이 그 안에서 실행 중인지 구분하지 못한다. 두 번째 worktree를
     만들지 않는다. 사용자에게 workspace의 터미널 제목을 보여 주고, 그중 하나로 작업 요약을
     보낼지, 아니면 그곳에서 "터미널에서 에이전트 시작"대로 에이전트를 시작할지 묻는다. 시작 명령은
     `cd '<worktree path>' && <host command>`를 쓰고, 터미널을 만들면 `--title <branch>`를 붙인다.
   - 해당 브랜치의 worktree가 없다: "세션 위치"에서 정한 부모를 사용해
     `orca worktree create --repo id:<repoId> --name <branch> --base-branch <base>
     --agent <host> --model <id> --effort <level> --parent-worktree <parent> --json`을 실행한다.
     `--prompt`는 전달하지 않는다.
4. `orca worktree create` 뒤에는 Orca가 설정된 접두사를 붙이고 `/`를 대체해 새 브랜치 이름을 직접 정한다. 결과의
   `branch`가 정한 이름과 다르고 정한 이름의 브랜치가 아직 없으면 `git -C <worktree path> branch -m <branch>`를
   실행한다. 이미 로컬이나 `origin`에 있으면 `git -C <worktree path> switch <branch>`를 실행한 뒤,
   `git -C <worktree path> branch -D <Orca branch>`로 Orca가 만든 미사용 브랜치를 삭제한다.
   `orca worktree show`는 이전 이름을 표시할 수 있으므로 `orca worktree list`에서 이름을 확인한다.
5. 사용했거나 만든 터미널의 핸들을 사용한다. `orca worktree create` 뒤에는
   `orca terminal list --worktree id:<worktree id> --json`으로 에이전트 터미널을 찾는다.
6. "다른 세션에 메시지 보내기" 절차에 따라 `--type handoff`로 작업 요약을 큐에 넣는다. 요약에는 목표, 파일 경로를 포함해 지금까지 찾은 근거,
   브랜치와 기준 브랜치, 수용 검사를 명시한다. 사용자나 조정자가 이미 내린 결정 중 작업 범위를 정하는 결정은 각각의 원문과
   출처를 결정란에 적는다. 해당 결정이 없으면 `Decisions: none`으로 적는다. 인계 뒤에 내린 결정을 보낼 때는 결정임을
   표시한다. 수신자는 작업이 끝날 때까지 이 결정을 인계 내용의 일부로 다루고, 결과에 영향을 준 결정은 보고에 원문 전체를
   인용한다. 결과 하나를 받는 작업 요약은 "결과 하나를 받는 인수인계"도 따른다. Orca가 요약을 큐에 넣으면 작업 완료를
   기다리지 않고 계속한다.

### 터미널에서 에이전트 시작

- 터미널 목록에서 해당 셸이 작업을 실행할 호스트와 worktree에 있는지 확인한다. 한 번도 쓰지 않은 터미널에서는 셸만 실행 중이다.
  출력 조회 결과는 `truncated: false`여야 하며, `limited: true`나 이전 명령이 없어야 한다.
  `orca terminal read --terminal <handle> --screen --json`에는 입력 줄이 빈 셸 프롬프트만 보여야 한다.
  화면은 마지막에 읽는다. 확인에 실패하거나 결과가 불확실한 항목이 하나라도 있으면 그 터미널은 건드리지 않는다.
- 기존 workspace나 worktree에 한 번도 쓰지 않은 셸이 있으면 `orca terminal send --terminal <handle> --text "<host command>" --enter --json`으로
  에이전트를 시작하고, 5단계에서 그 핸들을 쓴다. 그렇지 않으면
  `orca terminal create --worktree id:<id> --command "<host command>" --json`을 쓴다.
- Orca 상태 훅은 세션의 첫 프롬프트에서 한 번도 쓰지 않은 형제 셸을 닫는다.

### Orca 터미널 밖에서 작업할 worktree의 첫 터미널

- 내장 서브에이전트, 자식 실행, 스크립트만 쓰는 worktree에는 workspace도 첫 터미널도 없다. "세션 위치"대로
  `git worktree add`로 만든다. 이 절은 사용자를 위해 `--agent` 없이 만든 workspace에 적용한다.
- 단독 `HEI5ENBUG_WORKSPACE_FOR=user orca worktree create ... --json`을 `--agent` 없이 실행해 만든다. 성공하면 자식
  실행이나 스크립트를 시작하기 전에 `python3 <Source directory>/scripts/orca_status_hook.py close-first '<worktree id>'`를
  실행한다. 생성 결과에서 ID를 가져온다. 이 세션이 새로 만들면서 연 첫 터미널을 기록했는지, 호스트와 PTY가 여전히
  일치하는지, worktree에 터미널이 하나뿐인지 확인한다. 이 도우미는 worktree를 가진 호스트 기준으로 Orca의 터미널
  목록을 읽으므로, Orca가 목록에서 뺀 페어링 서버가 있어도 멈추지 않는다. 위의 한 번도 쓰지 않은 셸 검사에 따라 전체
  출력을 확인하고 화면은 마지막에 읽는다.
- 재시도가 진행 중인 생성 요청에 합류했거나 이전 결과를 받았으면 첫 터미널을 열어 둔다. 소유권과 단독 사용 여부를 확인할
  수 없거나 셸을 쓰지 않았다는 확인이 안 될 때도 열어 둔다. 도우미는 멈춘 검사를 한 줄로 출력한다. 나중에 작업에
  터미널이 필요해지면 그때 만든다.

### 이 세션이 만든 셸 터미널

- 상태 훅이 새로 만든 터미널을 기록할 수 있도록 `orca terminal create ... --json`만 단독으로 실행하거나, "세션 위치"가
  정한 형태로 workspace를 만든다. 이 기록으로 소유권을 확인한다.
- 명령이 끝나면 출력을 읽고 즉시 `python3 <Source directory>/scripts/orca_status_hook.py close-terminal '<handle>'`을
  실행한다. 사용자에게 묻지 않는다. 기록한 PTY가 여전히 일치하고 화면의 입력 줄이 비어 있으며 셸만 실행 중일 때 닫는다.
- 사용자에게 터미널을 보라고 안내하기 전에
  `python3 <Source directory>/scripts/orca_status_hook.py keep-terminal '<handle>'`을 실행해 정리할 때도 열어 둔다.
  보호 상태를 기록할 수 없으면 터미널에 손대지 말고 답변으로 결과를 전달한다.
- 최종 보고 전에 주 클론의 셸을 포함해 기록이 남은 터미널에
  [작업이 끝날 때의 정리](orca-worktree-status.ko.md#작업이-끝날-때의-정리)를 적용한다. 검사를 통과하지 못한 셸은 열어 둔다.

### 결과 하나를 받는 인수인계

- 결과 하나를 받는 작업 요약은 보낸 쪽 터미널을 보고받을 곳으로 적는다. 보낸 쪽이 인수인계를 위해 대리 세션의
  터미널을 만들었거나 한 번도 쓰지 않은 셸에서 에이전트를 시작했으면, 작업 요약 끝에
  "This terminal belongs to the handoff; close it after your report."를 붙인다. 이미 에이전트를 실행한 터미널로
  보내는 작업 요약에는 이 문장을 넣지 않는다.
- 대리 세션은 보고하기 전에 자기 저장소에 [Orca worktree 상태](orca-worktree-status.ko.md)의 "작업이 끝날 때의 정리"를
  실행하고, [세션 정리](session-cleanup.ko.md)의 "세션을 끝내도 되는지 답하기"를 따른다. 결과와 유지한 worktree마다의
  이름과 이유를 `orca orchestration send --to <sender handle> --from "$ORCA_TERMINAL_HANDLE" --subject "Result" --body-file -
  --type status --json`으로 보낸다. 보고 내용은 표준 입력으로 전달한다.
- 작업 요약에 인수인계 소유권 문장이 있고 보고가 보낸 쪽에 닿으면, 대리 세션은
  `python3 <plugin-root>/scripts/orca_session_exit.py --handoff-owned`를 한 번 실행하고 턴을 마친다.
  별도 프로세스가 에이전트 종료 후 셸 프롬프트를 확인한 뒤 터미널을 닫는다.
  작업 요약에 소유권 문장이 없거나, 보고를 전달할 수 없거나, 남은 항목이 종료를 막거나, 질문이나 승인 프롬프트가
  열려 있거나, 백그라운드 작업이 아직 돌면 세션을 계속 실행한다. 가능하면 이유를 보낸 쪽에 알린다.
  종료를 예약하거나 확인하지 못하면 [세션 정리](session-cleanup.ko.md)의 수동 종료 안내를 따른다.
- 대리 세션의 터미널이 닫히면 보낸 쪽은 대리 세션의 자식 worktree에 "작업이 끝날 때의 정리"를 적용한다. Orca 상태 훅도
  "인수인계 후"에 따라 보낸 쪽이 만든 자식을 확인한다.

## 다른 세션에 메시지 보내기

- 다른 에이전트에게 보낼 메시지는 모두 `orca orchestration send --to <handle> --subject "<subject>" --body-file - --json`으로 보내고,
  메시지 본문은 표준 입력으로 전달한다. 페어링된 서버로 보낼 때는 `--on <server>`를 추가한다.
  받는 세션이 프롬프트에 답하고 있거나 입력창에 보내지 않은 글이 있으면 Orca가 전달을 보류할 수 있다.
  받는 세션은 알림을 받으면 `orca orchestration check --terminal "$ORCA_TERMINAL_HANDLE" --json`으로 자기 메시지를 읽는다.
- 전달이 보류되면 훅이 제공한 상태와 관찰 결과를 사용한다. 제목과 수신 대상, 훅이나 화면에서 확인한 내용을 알린다.
  Orca가 메시지를 대기열에 넣었고 전달이 보류 중이라고 설명한다. 본문도 보여 줄 때는 `Message:`
  (한국어로는 `메시지:`)를 붙인다. 전달 완료나 도착 조건은 언급하지 않는다. 대기열의 메시지와 터미널 입력을 그대로 둔다.
  훅이 관찰 결과를 제공하지 않으면 `orca terminal read --terminal <handle> --screen --json`으로 화면을 읽는다.
  페어링된 서버를 조회할 때는 발송 명령의 `--on`에 적은 서버를 `--environment <server>`로 지정한다.
  처음 일치하는 행의 동작을 따른다.

  | 받는 터미널의 상태 | 보낸 쪽에서 할 일 |
  |---|---|
  | 해당 터미널에 대한 Orca 깨우기 알림 원문과 다른 미전송 입력이 있음 | 입력을 그대로 두고 어느 터미널에 미전송 입력이 있는지 알린다. |
  | Claude Code가 자기 Orca 메일함을 감시 중임 | 수신 세션의 훅이 깨우도록 둔다. |
  | 페어링된 서버의 수신 세션에서 턴 상태를 더 확인해야 함 | 아래 페어링된 서버 확인 절차를 따른다. |
  | 대화상자가 열렸거나 초안, 화면, 턴 기록을 읽을 수 없거나 판단하기 어려움 | 터미널은 사용자가 처리하게 둔다. 보류 중인 메시지와 터미널, 확인한 상태를 알린다. |
  | 턴이 진행 중임 | 터미널에 입력하지 않는다. 다음 확인 때도 답장을 기다리고 있으면 화면을 다시 읽고 이 표를 적용한다. |
  | 로컬 Codex가 유휴 상태이고 입력창이 비어 있으며 `draft`가 Orca 깨우기 알림 원문과 일치하고 현재 스레드 기록이 있음 | 보류 메일 훅이 `codex queue`로 메일함 확인 안내를 대기시킨다. 터미널 입력은 그대로 둔다. |
  | 나머지 경우 | 터미널을 그대로 두고 전달이 보류 중이라고 알린다. |

  페어링된 서버에서 수신 세션의 메일함 감시 훅이 동작 중이면 그 훅에 맡긴다. 턴 상태를 더 확인해야 하면
  `orca terminal create --environment <server> --worktree <selector> --json`으로 모델을 실행하지 않는 셸을 연다.
  그 서버의 플러그인 경로를 사용해 셸에서 `python3 <plugin-root>/scripts/orca_held_mail.py inspect <handle>`을 실행한다.
  스크립트는 이 컴퓨터에서와 같은 방식으로 서버의 로컬 터미널 표식과 턴 기록을 읽는다.
  출력을 읽고 직접 만든 셸을 닫는다. 기존 세션은 그대로 둔다.
  스크립트로 필요한 상태를 판정하지 못하면 그 서버에 `claude-haiku-5-5` 또는 `gpt-6-luna` 읽기 전용 세션을 별도로 열고,
  확인이 끝나면 닫는다.
- `orca terminal send`는 셸에 입력하거나 `/exit`, `/reload-plugins` 같은 호스트 명령을 보낼 때만 쓴다. 먼저 대상 화면을 읽는다.
  예상한 프롬프트가 보이고 대화상자가 닫혀 있으며 입력창이 비어 있거나 호스트의 제안만 있을 때 입력한다. 로컬 Claude Code
  터미널의 입력창 글은 `python3 <Source directory>/scripts/orca_send_guard.py classify --terminal '<handle>'`이
  `suggestion`을 출력할 때만 호스트의 제안이다. `text`나 `unknown`이면 입력을 건드리지 않고 보고한다. 제안은 동의나
  완료의 증거가 아니다.
- 답은 마지막 메시지와 상태 줄로 판단하고, 늦게 갱신될 수 있는 작업 목록으로 판단하지 않는다.

## Orca와 Herdr가 없을 때

Orca와 Herdr를 모두 사용할 수 없으면 일반 Git worktree를 사용할지 한 번 묻는다. 승인받으면 2단계와 같은 방식으로
브랜치를 정하고, 기존 모든 체크아웃 밖의 경로를 고른다. 새 브랜치이면
`git -C <target> worktree add -b <branch> <path> <base>`를 실행하고, 로컬이나 `origin`에 이미 있는 브랜치이면
`git -C <target> worktree add <path> <branch>`를 실행한다. 대상의 `AGENTS.md` 또는 `CLAUDE.md`를 읽고
이 세션에서 그곳의 파일을 변경한다. 승인받지 못하면 다른 저장소의 변경을 중단하고 보고한다.

## 새 worktree의 내용

새 worktree에는 `.env`나 로컬 설정 같은 무시된 파일도, 설치된 의존성도 없다. 보호 값을 복사하지 않는다.
그 파일이 필요한 세션이 사용자에게 보고한다.

## 인수인계 후

- 현재 요청에 대해 작업 저장소에서 할 일이 남지 않으면, [세션 정리](session-cleanup.ko.md)가 정한 대로 세션에 남은
  항목을 확인하고, 남은 것이 없을 때만 대상 worktree의 세션에서 계속하고 이 세션은 종료하라고 사용자에게 한 줄로
  권한다. 남은 것이 있으면 권하지 않고 그 항목을 처리하거나 그것에 관해 묻는다.
- 사용자가 [세션 정리](session-cleanup.ko.md)에 따라 종료를 선택했거나 "결과 하나를 받는 인수인계"에 해당할 때만
  자신의 에이전트를 종료한다. 이 세션이 시작한 하위 세션은 아래 정리나 "완료된 구성원 정리"에서 허용할 때만 끝낸다.
- 할 일이 남았으면 계속 진행하고, 위임받은 세션의 보고가 필요할 때 큐에서 읽는다.
- 작업이 끝나면 이 저장소와 작업 티켓의 완료된 자식 worktree를, 어느 세션이 시작했든,
  [Orca worktree 상태](orca-worktree-status.ko.md)의 "작업이 끝날 때의 정리"대로 삭제한다. 아래 두 항목은 그 전에
  이 세션이 시작한 자식 worktree에만 적용된다.
- 그룹 구성원에게는 [Orca worktree 그룹](orca-groups.ko.md)의 정리 절차가 아래의 병합된 작업 항목을 대신한다.
  그 뒤의 사용되지 않는 worktree 항목은 구성원에게도 적용된다.
- 이 세션이 시작한 하위 세션의 작업이 기준 브랜치에 병합되면 그 터미널을 닫고, 이 세션이 그 worktree를
  만든 경우에는 그 하위 worktree에 "작업이 끝날 때의 정리"를 적용하며, 답변에 각각의 이름을 명시한다.
  workspace 클론, 현재 worktree, 기준 브랜치, 원격 브랜치는 절대 닫거나 삭제하지 않는다. 먼저 터미널이 열린 질문,
  승인 프롬프트, 입력한 글, 남은 백그라운드 작업 없이 유휴 상태인지, worktree에 커밋하지 않은 변경이 없는지, 다른 해시로 적용된 커밋을 포함해 브랜치의 모든 커밋 내용이
  기준 브랜치에 들어 있는지, `git status --porcelain --ignored`에 `__pycache__`, `.pytest_cache`, `node_modules`처럼
  다시 만들 수 있는 캐시만 나열되는지 확인한다. 검사에 실패하면 대신 한 번 제안하고 무시된 파일을 나열한다.
  사용자가 승인한 것만 삭제하며, 그 밖의 경우에는 사용자가 요청할 때만 worktree나 브랜치를 삭제한다.
- Orca 상태 훅의 삭제 검사와 남은 확인 항목은 [작업이 끝날 때의 정리](orca-worktree-status.ko.md#작업이-끝날-때의-정리)를
  따른다. 최종 보고에는 훅이 삭제하거나 유지한 worktree를 각각 작업을 담은 기준 브랜치나 커밋, 또는 유지한 검사와 함께 명시한다.
