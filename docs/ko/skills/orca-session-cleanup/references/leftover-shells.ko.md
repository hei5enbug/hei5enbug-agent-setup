# 남은 셸 터미널

> 영어 원본: [leftover-shells.md](../../../../../skills/orca-session-cleanup/references/leftover-shells.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

이 스킬은 Orca가 고아로 표시한 셸을 포함해 남은 셸을 처리한다. 고아 에이전트 터미널은 `orca-plugin-refresh`가 처리한다.

## 지정한 세션 종료 및 정리

- 의도가 불분명하면 세션을 종료할지 유지할지 먼저 묻는다. 절전이나 재개 요청에는 기존 절차를 따르고 탭을 유지한다.
  일반적인 정리 요청만으로 세션을 종료하지 않는다.
- 세션 하나를 종료하고 정리해 달라는 명시적 요청은 워크스페이스를 유지하더라도 해당 에이전트와 창이 하나인 탭까지 포함한다.
  다른 세션이나 현재 터미널을 건드리거나 worktree나 브랜치를 삭제하지 않는다. 읽기 전용 개요를 사용한다.
  `orca worktree ps --agent-wait --json`에서 지정한 세션의 `providerSession.id`와 창을 확인하고
  `orca terminal list --json`에서 핸들, PTY와 incarnation을 기록한다.
- 작업이 끝났고 대기 중인 에이전트 프롬프트가 비어 있어야 한다. 질문, 대화 상자, 미완료 작업, 모니터, 백그라운드 작업,
  하위 에이전트, 입력 중인 내용이 있거나 대상이 바뀌었거나 확인할 수 없으면 세션을 유지하고 이유를 밝힌다.
- 대체 세션이 필요하면 정상적으로 시작해 인계를 받았는지 먼저 확인한다. 둘 다 확인해야 진행한다.
  인계를 확인한 경우에만 아래 대괄호 안의 두 인수를 함께 지정한다.

```text
python3 scripts/session_overview.py --session-tab <session_id> <handle> <pty_id> <incarnation_id> --intent end-and-clean-up [--replacement <new_session_id> --handoff-complete]
```

명령은 세션과 대상을 다시 확인하고 정상 종료 명령을 한 번만 보낸 뒤 같은 창에 대기 중인 셸이 있는지 확인하고 닫는다.
에이전트 종료와 탭 닫기 결과를 구분해 보고한다. 셸에 종료 명령을 다시 보내지 않는다.

## 셸 목록을 보여 주고 한 번 묻기

`shells_without_agent` 행을 셸 표로 보여 준다. 터미널 핸들, worktree와 주 클론 여부, 작업 디렉터리, 유휴 시간(분),
화면 마지막 줄을 적는다. 셸을 만든 세션의 기록과 종료 여부, worktree 생성 이후 사용 여부, 고아 여부, 같은 worktree의 다른
에이전트 여부도 표시한다. `null`은 알 수 없다고 표시한다.

worktree에 `clean up`을 제안할 때는 해당 셸을 그 worktree 행에만 보여 주고 같은 조치에 포함한다. 질문하기 전에 worktree가
`clean up` 검사를 통과하지 못하면 그 행에 들어 있던 `shells`를 셸 표에 보여 준다.
worktree 정리를 승인받으면 승인된 ID를 사용해 아래 명령으로 해당 행의 `shells`를 닫는다.
셸 닫기가 실패하거나 건너뛰면 worktree를 남겨 둔다.

다른 조치와 같은 승인 질문에 셸 닫기를 포함한다. 닫으면 화면 출력이 사라진다고 밝힌다. 핸들, PTY ID, incarnation ID를 읽은
셸마다 개별 조치를 제안하되 이미 worktree 조치에 들어간 셸은 제외한다. 현재 터미널은 건너뛴다. `preselected`가 true인 행만
미리 선택한다. 주 클론의 셸과 다른 에이전트가 실행 중인 worktree의 셸은 사용자가 개별 선택해야 한다.

## 승인된 셸 닫기

승인된 행의 핸들과 두 ID로 아래 명령을 실행한다. 승인된 셸마다 `--close-shell`을 반복한다.

```text
python3 scripts/session_overview.py --close-shell <handle> <pty_id> <incarnation_id>
```

승인한 항목에만 `--close-shell`을 쓴다. 두 명령 모두 다음 조건을 확인한다.

- 로컬 터미널의 핸들, PTY, incarnation이 그대로이고 탭에 창이 하나만 있어야 한다. 현재 터미널과 에이전트가 남은 터미널은 제외한다.
- 현재 화면(`source=screen`, `limited=false`)을 읽을 수 있고 마지막 프롬프트와 입력란이 비어 있어야 한다.
  이전 출력 기록이 잘렸어도 현재 화면은 유효하다. 셸을 한 번도 쓰지 않았다고 판단하려면 여전히 잘리지 않은 전체 기록이 필요하다.
- 해당 PTY와 프로세스의 대응 관계가 명확해야 한다. 대화형 셸만 있거나 같은 TTY에 macOS `login` 부모 프로세스만 함께 있어야 한다.
  인수와 부모 자식 관계를 확인한다. 명령을 실행 중이거나 다른 프로세스 또는 작업이 있으면 닫지 않는다.
- 실패한 검사를 각각 보고한다. 새로 읽은 전체 터미널 목록에서 사라진 경우에만 `closed`로 보고한다.
  목록을 읽지 못하거나 목록이 불완전하거나 탭이 남아 있으면 닫힘 여부는 `unverified`로 보고한다.
