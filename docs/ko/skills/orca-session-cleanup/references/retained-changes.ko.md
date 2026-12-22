# 남겨 둔 변경

> 영어 원본: [retained-changes.md](../../../../../skills/orca-session-cleanup/references/retained-changes.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

정리 요청이, 커밋하지 않은 변경이나 fetch한 기준에 없는 커밋 때문에만 검사가 남겨 둔 worktree를 포함할 때 이 문서를 읽는다.
남겨 둔 worktree는 사용 중인 worktree가 아니다. 남긴 이유가 된 검사를 보고한다.

## 진단

현재 worktree, 메인 클론, 자식 worktree가 있는 worktree, 에이전트 세션·실행 중인 프로세스·리스너·셸에 입력한 글이 남은
worktree, 사용자를 위해 보관한 터미널이 있는 worktree, 필요한 검사를 읽을 수 없는 worktree는 건너뛰고 남겨 둔 것으로
보고한다. 나머지 항목마다 `SKILL.md` 기준 상대 경로로 다음을 실행한다.

```text
python3 scripts/worktree_backup.py diagnose --path <worktree path> --base <fetched base ref>
```

정리 검사가 쓴 fetch한 기준(예: `origin/main`)을 쓴다. 이 명령은 읽기만 한다. 항목마다 판정을 보고한다. `represented`는
스테이징한 변경, 스테이징하지 않은 변경, 추적하지 않는 파일, 커밋이 모두 이미 기준에 있다는 뜻이다. `unique`는 이곳에만
있는 작업이 있다는 뜻이다. `unreadable`은 필요한 읽기가 실패했다는 뜻이며, 그 항목은 선택지 없이 남긴다.

## 한 번 묻기

4단계 질문에 `represented`와 `unique` 항목을 백업한 뒤 제거하는 선택지 하나를 더한다. 각 항목과 판정, 백업 폴더
`<state>/hei5enbug-agent-setup/worktree-backups/<repository folder>/`(`<state>`는 `XDG_STATE_HOME` 또는
`~/.local/state`), 그리고 백업은 사용자가 지울 때까지 남는다는 점을 밝힌다. 사용자가 그 선택지를 고를 때까지 모든 파일과
커밋을 그대로 둔다.

## 백업, 검증, 제거

승인된 항목마다 차례로 다음을 한다.

1. `python3 scripts/worktree_backup.py backup --path <worktree path> --dest <backup folder>`를 실행하고 `backup`을 읽는다.
2. `python3 scripts/worktree_backup.py verify --path <worktree path> --backup <that folder>`를 실행한다.
   `{"ok": true}`가 아니면 worktree를 남기고 실패 항목을 보고한다.
3. 끝난 작업 검사처럼 에이전트 세션, 프로세스, 리스너, 셸에 입력한 글이 남지 않았는지 다시 확인한다.
4. `verify`를 한 번 더 실행한 뒤 제거한다. Orca workspace는 `orca worktree rm --worktree "id:<worktree_id>" --force --json`,
   Git 전용 worktree는 `git worktree remove --force <worktree path>`로 지운다. 로컬 브랜치는 남기고, 원격 브랜치는 절대
   지우지 않는다.

제거한 항목은 백업 폴더와 함께, 남긴 항목은 이유와 함께 보고한다.
