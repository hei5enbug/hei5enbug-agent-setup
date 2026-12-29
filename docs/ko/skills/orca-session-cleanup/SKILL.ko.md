# Orca 세션 정리

> 영어 원본: [SKILL.md](../../../../skills/orca-session-cleanup/SKILL.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

Orca와 Herdr의 에이전트 세션을 상태별로 정리해 보여 준다. 정리 요청이 있으면 검증한 Git과 Orca worktree, 정리 가능한 worktree 기록,
병합된 로컬 브랜치를 묻지 않고 삭제한다. 지정한 세션을 종료하고 정리해 달라고 명시하면 에이전트를 종료하고 탭을 닫는다.
그 밖의 세션 종료, 멈춘 세션에 지시 보내기, 독립 셸 닫기, 탭 이름 변경은 먼저 묻는다.
"세션 정리해줘", "남은 터미널 정리해줘", "Orca 보드에 남은 워크스페이스 정리해줘", "Herdr 세션 정리해줘", "clean up my Herdr
sessions", "free memory used by my agent sessions"에 사용한다. 플러그인 업데이트와 세션 다시 불러오기는 `orca-plugin-refresh`, 디스크 정리는 `local-data-cleanup`을 사용한다.

Python 3.12 이상과, `orca` CLI로 접근할 수 있는 실행 중인 Orca나 `hc`를 쓸 수 있는 실행 중인 Herdr가 필요하다.
`ORCA_CLI_COMMAND`로 Orca 실행 파일을 바꿀 수 있다. `git`은 정리 검사에만 필요하다.

이 영어 `SKILL.md`만 실행 원본으로 사용한다.

에이전트 세션, worktree, 로컬 브랜치, 남은 터미널을 한눈에 보여 준다. 요청 범위 안에서 검증을 통과한 정리는 실행하고,
확실하지 않은 정리와 다른 제안 조치는 그다음 한 번에 묻는다.

## 경계

- 현재 세션(`is_current`)에는 worktree 코멘트나 읽지 않음 표시까지 포함해 절대 조치하지 않고, 다른 세션의
  프롬프트에 사용자 대신 답하지 않는다.
- 프로세스를 강제로 종료하지 않는다. 입력이 없고 대기 중인 프롬프트에서 에이전트의 종료 명령을 쓴다.
  worktree를 정리할 때는 에이전트가 종료되고 그 worktree에 실행 중인 작업이 없어야 터미널을 닫는다.
- 현황판 상태를 바꾸지 않는다. `sleep`에 필요한 코멘트, `retitle`이 설정하는 탭 제목, `set name`이 설정하는 표시 이름만 쓴다.
- 한 번의 승인은 사용자가 선택한 조치만 허용한다. 침묵은 승인이 아니다. 원격 브랜치는 절대 지우지 않는다.

## 작업 순서

### 1. 한 번 읽기

```text
python3 scripts/session_overview.py
python3 scripts/session_overview.py --cleanup-safe [--repo <repository path>] [--target <worktree path or branch>]
```

이 파일을 기준으로 한 상대 경로로 명령 하나를 실행한다. 첫 번째 명령은 읽기 전용이다. 사용자가 worktree나 로컬 브랜치
정리를 요청하면 `--cleanup-safe`를 쓴다. 요청받은 저장소마다 `--repo`를 반복한다. 등록된 로컬 저장소 전체를 대상으로 하는
요청이면 생략한다. 더 좁은 요청이면 절대 worktree 경로나 브랜치마다 `--target`을 하나씩 넘긴다. 브랜치 대상에는 `--repo`가
필요하다. 결과를 먼저 보여 달라는 요청이나 터미널 또는 세션으로 범위를 좁힌 요청을 따른다.

개요에는 세션, 에이전트가 없는 worktree, 셸, 주 클론 이름, 호스트 메모리, 경고가 들어 있다. Git에만 있는 worktree, 폴더가
사라진 worktree 기록, 체크아웃되지 않은 로컬 브랜치는 각각 `git_worktrees[]`, `prunable_worktrees[]`, `local_branches[]`에
나열한다. `--cleanup-safe`는 항목마다 결과와 검사를 담은 `cleanup[]`을 덧붙인다.
종료 코드 2는 앱도, 지정한 저장소도 읽을 수 없었다는 뜻이다. 한 줄짜리 이유를 보고하고 멈춘다. 행에 영향을 주는
경고를 모두 보여 준다. 메모리나 터미널 핸들이 `null`이면 그 값을 모른다는 뜻이며, 절대 0이 아니다.

`app`이 `herdr`인 행, `herdr_finished`, `herdr_sleeping`, 또는 `apps`에서 `read: false`인 앱을 다루기 전에
[Herdr 세션](references/herdr.ko.md)을 읽는다.
지정한 세션의 종료나 남은 셸을 처리하기 전에 [남은 셸 터미널](references/leftover-shells.ko.md)을 읽는다.
커밋하지 않았거나 병합되지 않은 변경 때문에 남긴 worktree를 보고하거나 제거를 제안하기 전에
[남겨 둔 변경](references/retained-changes.ko.md)을 읽는다.

### 2. 분류

각 세션의 `last_assistant_message`, `state`, `board_status`, `comment`, `prompt`, `minutes_in_state`로
판단한다. 마지막 메시지의 끝에는 그 세션이 요청하는 내용이 있다.

| 분류 | 의미 |
|---|---|
| `needs you` | 사용자에게 질문, 결정, 승인을 요청한다. |
| `working` | `state`가 `working`이다. |
| `stalled` | 턴이 끝났지만 작업은 끝나지 않았고, 사용자에게 요청한 것도 없다. |
| `finished` | 작업을 마쳤고 남은 것이 없다. |
| current | `is_current`다. 보여 주되 절대 조치하지 않는다. |

`done`인 세션도 명확하게 끝났다는 내용이 없으면 `finished`가 아니라 `stalled`다. 메시지만으로 판단할 수 없으면
추측하지 말고 해당 행에 그렇게 적는다.

### 3. 세션마다 조치 하나 권고

| 조치 | 사용 조건 |
|---|---|
| `answer` | `needs you`다. 사용자만 답한다. 질문을 한 줄로 보여 준다. |
| `continue` | `stalled`다. 지시 하나를 보낸다. 그 세션 자신의 마지막 메시지에서 다음 단계가 도출될 때만 지시를 작성하고, 아니면 사용자에게 지시를 묻는다. |
| `sleep` | 검토, 일정, 사용자처럼 오래 걸리는 무언가를 기다리며, 호스트 메모리가 부족하거나 오래 기다렸다. 에이전트 CLI를 종료하고 터미널은 유지한다. 종료하면 작업을 잃을 세션에는 사용하지 않는다. 세션 밖에서 이를 실행할 프로세스나 스케줄러를 찾은 경우가 아니면, 화면에 감시 작업, 백그라운드 작업이나 터미널, 실행 중인 서브에이전트가 보이거나 마지막 메시지에서 나중에 스스로 계속하겠다고 한 세션에는 사용하지 않는다. |
| `end and clean up` | 완료된 세션 하나를 종료하고 정리해 달라는 명시적 요청에만 적용한다. 필요한 인계를 확인하고 에이전트를 종료한 뒤 검증한 탭만 닫고 목록에서 사라졌는지 확인한다. 메인 클론을 포함해 워크스페이스와 브랜치를 유지한다. 승인 질문을 생략하고 참조 문서의 절차를 따른다. 절전이나 재개가 목적이면 탭을 유지한다. 의도가 불분명하면 먼저 묻는다. |
| `clean up` | `finished`이고, 주 worktree가 아니며 자식이 없는 worktree다(`is_main_worktree`가 false, `child_count`가 0). 에이전트가 없는 worktree와 Git에만 있는 항목은 `cleanup[]`을 쓴다. |
| `retitle` | 사용자가 탭 이름을 붙여 달라고 했거나, 행의 작업이 `display_name`, `comment`, `prompt`로 분명한데 탭에는 경로 조각, 브랜치, 프로그램 이름만 보인다. 세션이 하는 일을 보고 판단해 탭 이름을 `<ticket key> <short summary>`나 짧은 작업 이름으로 바꾼다. Orca는 탭 제목을 보고하지 않으므로 사용자가 직접 입력한 제목과 기본값을 구별할 수 없다. 제안하는 제목을 보여 주면서 개별 선택 항목으로만 제안하고 미리 선택하지 않는다. |
| `keep` | 모든 `working` 세션과 현재 세션을 포함한 나머지 전부다. |

`host_available_mb`가 다른 에이전트 세션을 시작하는 플러그인의 기본 기준값인 2048 MB보다 작으면 호스트 메모리가
부족하다고 본다. 값을 모르면 그렇게 밝히고 부족하다고 하지 않는다. 터미널 핸들을 모르는 세션에는 `answer`나
`keep`만 권고할 수 있다.

### 4. 표 하나를 보여 주고 한 번 묻기

사용자의 언어로 `needs you`를 먼저 정렬한 표 하나를 보여 준다. 세션, 저장소 또는 표시 이름, 분류, 기다리는 대상이나
마지막으로 한 일을 한 줄로, 현재 상태 경과 시간(분), 메모리, 권고 조치(`retitle`이면 제안하는 제목)를 적는다. 호스트
메모리와 경고를 덧붙인다. 정리 행마다 항목과 결과를 적는다. `removed`는 완료된 것이다. `keep`은 묻지 않고 그대로 둔다.
`ask`는 실패했거나 읽지 못한 검사와 함께 제안한다. `content`와 `pushed`가 있으면 따로 보고한다. 이미 제거한 worktree의 셸은
제안 조치에서 뺀다. 표 아래에는 `renamed_main_worktrees` 행마다 표시 이름, 경로, 모드를 보여 주고
권고 조치 `set name <recommended_name>`을 적는다. 주 클론의 이름은 그 안의 모든 세션이 공유하므로 다른 이름은 그 세션
모두에게 오해를 준다.

그다음 제안하는 조치를 나열한 질문 하나를 한다. `sleep`, `continue`(보낼 정확한 지시 포함), 완료된 세션의 `clean up`을
담는다. 확실하지 않은 정리, `retitle`, `set name`은 미리 선택하지 않고 개별 선택 항목으로 제안한다. 이 항목들은 답을
기다린 뒤에 실행한다. 승인이 필요한 조치가 없으면 묻지 않는다.

### 5. 승인된 조치 실행

- `continue`는 지시를 큐에 넣는다. 보내기 전에
  [다른 세션에 메시지 보내기](../../instructions/cross-repository.ko.md#다른-세션에-메시지-보내기)를 읽는다.
- `sleep`은 해당 `agent_type`의 종료 명령을 입력하기 직전에 `orca terminal read --terminal <handle> --screen`을 실행한다.
  유휴 프롬프트가 보이고 대화상자와 입력 중인 글이 없을 때만 `orca terminal send`로 보낸다.
  화면에 셸 프롬프트가 보일 때까지 기다린 뒤 출력된 재개 명령을
  읽는다. 예를 들면 `claude --resume <id>`나 `codex resume <id>`다. 그다음 다음 명령을 실행하고 현황판 상태는
  그대로 둔다.
  `orca worktree set --worktree "id:<worktree_id>" --comment
  "<one-line sleep note with the resume command> · <previous comment>" --json`.
  재개 명령이 보이지 않으면 그렇게 밝히고 코멘트에 세션의 `conversation_name`을 남긴다.
- `retitle`: `orca terminal rename --terminal <handle> --title "<title>" --json`. 터미널에 아무것도 입력하지 않으므로
  화면 확인이 필요 없다.
- `set name`: `orca worktree set --worktree "id:<worktree_id>" --display-name "<recommended_name>" --json`. 그다음
  `orca worktree list --json`으로 그 worktree를 다시 읽고, 해당 항목이 그 `displayName`을 보일 때만 설정됐다고
  보고한다(빈 이름이면 `displayNameMode: automatic`). 아니면 항목이 보이는 값을 보고한다. 그 질문에서 사용자가 승인하지
  않았다면 절대 실행하지 않는다.
- 확실하지 않은 정리: 승인된 각 행의 `selector`에 있는 네 값으로 아래 명령을 실행한다. 여러 항목을 승인받았으면 플래그를
  반복한다. 새로 실패한 안전 검사가 있으면 그 항목은 남긴다. 다시 만들 수 없는 무시된 파일은 승인을 받은 경우에만 현재
  worktree로 복사하고 원본을 지운 뒤 다시 검사한다. 명령이 반환한 결과를 보고한다.

  ```text
  python3 scripts/session_overview.py --cleanup-approved <kind> <repo> <target> <head>
  ```

- 완료된 에이전트의 `clean up`: 4단계의 질문 전에 검사를 실행하고, 승인된 에이전트가 종료된 뒤 다시 실행한다.

  ```text
  python3 scripts/cleanup_checks.py --worktree-id <worktree_id>
  python3 scripts/cleanup_checks.py --worktree-id <worktree_id> --after-exit
  ```

  `fail`이나 `unreadable`이 하나라도 있으면 세션을 남기고 어떤 검사 때문인지 말한다. `pushed: not_applicable`은 허용한다.
  `ignored`는 직접 판단한다. 다시 만들 수 있는 캐시만 통과한다. 화면을 읽어 유휴 프롬프트이고 질문, 감시 작업, 백그라운드
  작업, 실행 중인 서브에이전트가 없는지 확인한다. 승인 뒤 `sleep`처럼 에이전트를 종료하고 셸 프롬프트를 확인한다. 두
  실행이 모두 통과하면 터미널을 닫고 `orca worktree rm --worktree "id:<worktree_id>" --delete-branch --json`을 실행한다.

종료 명령:

| 에이전트 | 명령 |
|---|---|
| Claude Code | `/exit` (별칭 `/quit`) |
| Codex | `/quit` (`/exit`도 같음) |

### 6. 보고

조치마다 결과를 보고한다. 호스트의 사용 가능한 메모리를 전후로 보고하되, 이후 값은
`orca diagnostics memory --json`만 다시 실행해 구한다. 사용자만 처리할 수 있는 남은 항목도 나열한다.

나중에 요청을 받아 잠재운 세션을 깨울 때는 그 터미널의 화면을 읽고, 빈 셸 프롬프트가 보일 때만 기록해 둔
재개 명령을 보낸다.
