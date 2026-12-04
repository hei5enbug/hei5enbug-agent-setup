# 남은 셸 터미널

> 영어 원본: [leftover-shells.md](../../../../../skills/orca-session-cleanup/references/leftover-shells.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

이 스킬은 Orca가 고아로 표시한 셸을 포함해 남은 셸을 처리한다. 고아 에이전트 터미널은 `orca-plugin-refresh`가 처리한다.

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

핸들, PTY, incarnation이 그대로이고, 전체 화면에 입력 없는 프롬프트가 보이고, 프로세스 매핑으로 연결된 프로세스가 셸 하나뿐임이
확인된 로컬 셸을 닫는다. 현재 터미널과 에이전트를 실행하는 터미널은 제외한다. 건너뛴 경우 실패한 확인 항목과 함께 각 결과를
보고한다. 사용자가 목록의 행을 승인한 뒤에만 명령을 실행한다.
