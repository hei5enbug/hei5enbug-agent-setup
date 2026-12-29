# Herdr 세션

> 영어 원본: [herdr.md](../../../../../skills/orca-session-cleanup/references/herdr.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

`app`이 `herdr`인 행을 분류하거나 조치하기 전에, 또는 `herdr_finished`나 `herdr_sleeping`의 항목을 제안하기 전에 읽는다.
[스킬](../SKILL.ko.md)의 작업 순서, 표 하나, 질문 하나는 그대로다.

- **읽기.** 개요는 이미 실행 중인 Herdr 코어를 읽고 코어를 켜지 않는다. 표에 행마다 앱 이름을 적는 열을 더한다. `apps`에
  `read: false`인 앱이 있으면 표 위에 그 앱과 `reason`을 적고 다른 앱으로 계속한다. `running: false`는 말하지 않아도 된다.
  Orca를 읽지 못했을 때 worktree 행은 지정한 저장소나 Herdr 세션의 저장소에서만 나온다. `not_in_orca` 검사를 읽지 못한
  행은 `ask`다. Orca가 그 worktree를 관리할 수 있다고 알린다.
- **분류.** 행의 `class`가 있으면 그대로 쓴다. `null`이면 2단계 규칙에 따라 `last_assistant_message`로 판단한다.
  `message_source: screen`은 그 글이 메시지가 아니라 화면의 끝부분이라는 뜻이다.
- **조치.** 행의 `actions`에 있는 조치만 3단계의 조건에 따라 제안한다. 빈 목록은 현재 세션이거나 일하는 세션의 도우미라는
  뜻이다. `helper_of`가 있는 행은 그 터미널의 행 바로 아래에 보여 준다. `answer`이면 질문을 보여 주고 아무것도 보내지 않는다.
- **끝난 터미널.** 개수를 적은 행 하나로 보여 준다. 하나라도 있으면 질문에 항목 하나를 더한다. 모두 지운다는 것과 그 출력도
  함께 지워진다는 것을 적는다. 이 승인 없이는 하나도 지우지 않는다.

승인된 조치는 각각의 명령으로 실행한다. `<created_ms>`는 행의 값이며, 같은 주소를 가진 다른 터미널을 건드리지 않게 한다. 한
조치에 터미널이 여럿이면 플래그를 반복한다.

| 조치 | 명령 |
|---|---|
| `continue` | [Herdr 세션](../../../instructions/herdr-sessions.ko.md#메시지-보내기)의 "메시지 보내기"를 읽고 그 스크립트로 승인된 글을 보낸다. |
| `sleep` | `python3 scripts/herdr_sessions.py --sleep <terminal> <created_ms>`가 에이전트를 끝내고 대화 ID를 터미널의 `sleep` 라벨에 저장한다. |
| `end and clean up` | `python3 scripts/herdr_sessions.py --end <terminal> <created_ms>`가 에이전트를 끝내고 터미널을 닫는다. worktree와 브랜치는 남는다. |
| `clean up` | 위와 같이 `--end`를 실행한다. `ended`가 나오면 `session_overview.py --cleanup-safe --repo <repo_path> --target <path>`를 실행한다. 모든 검사를 통과할 때만 worktree를 지운다. 이어서 브랜치를 대상으로 한 번 더 실행한다. |
| `retitle` | `herdr-app do tab.rename --id <tab_id> --name "<title>"` |
| 끝난 터미널 | `herdr_finished.terminals`의 각 터미널에 `python3 scripts/herdr_sessions.py --remove-finished <address> <created_ms>` |

스크립트는 조치하기 전에 터미널을 다시 읽는다. `kept`는 아무것도 하지 않았다는 뜻이고, `unverified`는 결과를 확인하지 못했다는
뜻이다. 둘 다 `reason`과 함께 보고하고, 셸에 종료 명령을 다시 보내지 않는다.

요청을 받아 잠든 세션을 깨울 때는 `herdr_sleeping`의 `resume_command`와 그 명령을 실행할 터미널을 사용자에게 알려 준다. 직접
보내지 않는다. 에이전트의 터미널에서 보낸 글은 명령이 아니라 태그가 붙은 메시지로 도착한다.
