# Orca worktree 상태

> 영어 원본: [orca-worktree-status.md](../../../instructions/orca-worktree-status.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

`ORCA_TERMINAL_HANDLE`로 식별되는 Orca 터미널에서 실행 중인 세션은 작업의 첫 파일 변경 전에, 그리고 그 작업의 최종 보고 전에
다시 이 문서를 읽는다. 세션의 Orca worktree와 탭에 작업 이름을 유지하고, 세션이 남긴 완료된 자식 worktree를 삭제한다.
Herdr 터미널에서는 이 파일에서 쓸 부분을 알려 주는 [Herdr 세션](herdr-sessions.ko.md#탭-이름과-정리)의 "탭 이름과 정리"를 따른다.

어떤 훅이나 세션도 스스로 보드 상태, worktree 설명, 읽지 않음 플래그를 쓰지 않는다. 이는 사용자가 정하거나,
`orca-session-cleanup`의 재개 메모처럼 요청에서 그 쓰기를 승인한다. 유일한 예외는
"작업이 끝날 때의 정리"의 `completed`다. Orca는 세션이 질문하면 스스로 사용자에게 알린다.

`orca worktree current --json`으로 worktree를 찾고
`orca worktree set --worktree id:<worktree id> --display-name <name> --json`으로 이름을 정한다. 이 플래그는 Orca
메타데이터만 바꾸며, 파일, Git 상태, 실행 중인 터미널은 바꾸지 않는다. 다른 세션의 작업을 위해 만든 worktree는 갱신하지
않는다.

## 이름

훅은 첫 프롬프트, worktree를 만든 직후, 그리고 `git checkout`, `git switch`, `git commit`, `git branch`를 실행한 턴이
끝날 때 `--display-name "<repository folder> · <suffix>"`를 설정한다. 첫 파일 변경 때 아직 이름을 정해야 한다면 직접
설정한다. 작업이 다른 티켓이나 브랜치로 옮겨 갈 때도 이름을 바꾼다.

- 모든 worktree의 이름은 `orca repo list --json`에 나온 저장소 폴더 이름을 기준으로 정한다. 폴더 이름이 해당 클론의
  `upstream` 저장소 이름 뒤에 점 하나와 점이 없는 한 글자 이상의 문자열이 붙은 형태일 때만 그 저장소 이름을 쓴다.
  원격 저장소는 `upstream`만 조회한다. URL 경로에서 비어 있지 않은 마지막 구간을 찾아 디코딩하고 끝의 `.git`을 한 번
  뗀다. scp 형식에서는 콜론 뒤가 경로다. URL이 없거나 읽을 수 없거나 잘못된 형식이면 폴더 이름을 그대로 쓴다.
- 다음 프롬프트에서 이전 폴더 이름 부분만 한 번 바꾸고 기존 티켓 키는 유지한다. 기본 이름인지 판단할 때는 실제
  worktree 폴더 이름과 비교한다.
- `<suffix>`는 작업의 티켓 키다. 티켓이 없으면 현재 브랜치를 쓴다. 여러 세션이 공유하는 주 클론에서 티켓 키는 한 세션의 작업만
  가리키므로 항상 현재 브랜치를 쓴다.
- 자동 이름, 이 형식의 이름, 이 세션이 마지막으로 설정한 이름, 또는 worktree 폴더나 브랜치 전체나 마지막 구간과 같은 고정
  이름만 바꾼다. 기본 이름을 비교할 때는 대소문자를 구분하지 않고 브랜치의 슬래시는 하이픈으로 본다. 그 밖의 고정 이름과
  Git 브랜치가 없거나 다른 에이전트 세션의 터미널이 있는 작업 공간의 이름은 유지한다.

## 탭 제목

첫 파일 변경 때와 작업이 다른 티켓이나 브랜치로 옮겨 갈 때 세션 자신의 탭 제목을
`orca terminal rename --terminal "$ORCA_TERMINAL_HANDLE" --title "<ticket key> <short summary>" --json`으로
설정한다. 티켓이 없으면 짧은 작업 이름을 쓴다. 주 클론에서는 탭 제목이 작업을 알려 주는 유일한 곳이다. 플러그인 훅이 매
프롬프트마다 세션이 마지막으로 설정한 제목을 보여 준다. 프롬프트가 제목에 없는 작업을 요청하면 시작하기 전에 탭 제목을
바꾸고, 사용자가 직접 정했다고 말한 제목은 유지한다.

훅이 이름을 쓰지 못해 명령을 알려 주면 그 명령을 실행한다. Stop에서 명령을 요청받으면 실행한 뒤 답을 반복하지 않고 턴을
끝낸다. Stop 훅은 도구를 처음 실행한 턴이 끝난 뒤 탭 제목을 한 번 요청한다. 티켓 키가 붙은 이름은 세션이 다른 티켓으로
옮겨 갈 때까지 유지한다.

## 작업이 끝날 때의 정리

Orca 상태 훅은 작업 도중에도 끝난 작업을 확인한다. 목표를 받고 시작한 자식이 시작한 세션에 완료를 보고했으면, 자식의 Orca
터미널에서 `python3 <plugin-root>/scripts/orca_session_exit.py --goal-finished`를 실행하고 턴을 끝낸다. 도우미는 에이전트가
종료됐는지 확인한 뒤, 시작한 세션이 기록한 worktree에 대해 정리를 요청한다. push나 merge처럼 단계를 끝내는 명령이 성공하면
훅은 턴이 끝나기를 기다리지 않고 바로 자신이 기록한 Git 전용 항목을 확인한다. 턴이 끝날 때는 세션의 저장소나 티켓 그룹에서
유휴 상태인 워크스페이스도 확인한다. 바뀌지 않은 항목의 fetch한 기준 분석은 최대 30분 동안 다시 쓰고, 남겨 둔 항목은 최대
30분에 한 번 다시 확인하며, 남긴 이유가 된 검사를 보고한다.

최종 보고 전에는 훅이 남긴 항목을 확인한다. 세션 저장소의 자식 worktree 각각과, 작업 티켓 그룹의 worktree 각각을 어느 세션이
시작했든 포함한다. 그룹은 티켓의 이슈 링크를 참조로 갖거나 정확한 키를 표시 이름이나 브랜치에 담은 모든 worktree다.
[Orca worktree 그룹](orca-groups.ko.md)의 "구성"에 있는 두 조회, 즉 참조 조회와 정확한 키 검색을 모두 실행하고, 참조 조회가
무언가를 찾았더라도 두 결과의 worktree를 모두 확인한다. 티켓이 없는 작업은 저장소의 자식 worktree를
확인한다. [결과 하나를 받는 인수인계](cross-repository.ko.md#결과-하나를-받는-인수인계)를 보낸 쪽은 대리 세션의 터미널이
닫히면 대리 세션을 시작한 자식 worktree도 확인한다. 주 클론, 현재 worktree, 자식 worktree가 있는 worktree, 원격 브랜치는 절대 삭제하지 않는다.

[이 세션이 기록한 셸](cross-repository.ko.md#이-세션이-만든-셸-터미널)의 작업이 끝났으면 주 클론의 셸도
`close-terminal`로 한 번 더 닫아 본다. 소유권이나 셸의 유휴 상태를 확인하지 못했거나 사용자를 위해 남긴 터미널은 열어 둔다.
상태 훅도 턴이 끝날 때 기록한 셸을 확인한다.

서브에이전트가 맡은 그룹 구성원의 worktree를 삭제하거나 `completed`로 표시하기 전에 조정자의 상태 표에서 구성원이
완료됐는지 확인한다.

worktree나 로컬 브랜치는 다음 검사를 모두 통과하면 완료된 것이다. 필수 검사를 읽지 못하면 그 항목은 남긴다.

1. 원격을 한 번 가져온(fetch) 뒤, 가져온 PR 대상 브랜치를 기준으로 쓰고, PR을 읽을 수 없으면 가져온 원격 기본 브랜치를 쓴다.
   원격 `origin`과 `upstream`의 URL이 서로 다른 저장소를 가리키는 클론(포크 클론)에서는 원격이 `upstream`이고, PR은 `upstream`
   저장소에서 포크 소유자의 브랜치로 연 PR이며, `origin`으로 되돌아가지 않는다. `upstream`을 가져오거나 읽을 수 없으면 검사를
   읽지 못한 것이므로 그 항목은 남긴다.
   동등한 커밋과 squash 병합까지 포함해 기준 브랜치가 그 항목의 작업을 모두 담고 있는지 확인한다. 읽을 수 있는 PR은 닫혔거나
   병합된 상태여야 한다. 업스트림이 있으면 업스트림이 브랜치의 끝 커밋을 담고 있는지 확인한다. 업스트림이 없어도 내용 검사는
   그대로 적용된다. Orca worktree에는
   `python3 <plugin-root>/skills/orca-session-cleanup/scripts/cleanup_checks.py --worktree-id <id> --no-agent`를 기준 브랜치
   지정 없이 실행하고 내용, 푸시, PR 판정을 확인한다.
2. worktree는 `git status --porcelain`이 비어 있고 `git status --porcelain --ignored`가 `__pycache__`, `.pytest_cache`,
   `node_modules` 같이 다시 만들 수 있는 캐시나 빌드 산출물만 나열하는지 확인한다.
3. Orca 워크스페이스는 에이전트 세션이 남아 있지 않고 모든 Dispatch가 성공했는지 확인한다. 남은 셸 탭은 각각 실행 중인
   프로세스나 입력한 글이 없는 빈 유휴 프롬프트를 보일 때만 닫는다. 사용자를 위해 표시한 셸은 남긴다. 탭을 닫은 뒤
   `orca ports --worktree id:<worktree id> --json`에 리스너가 없는지 확인한다.
4. 모든 worktree에 대해 작업 디렉터리가 그 안에 있는 프로세스가 없는지, 예를 들어 `lsof -d cwd -Fpn`으로 확인한다.
   터미널에서 분리된 프로세스는 탭을 닫은 뒤에도 작업 디렉터리를 붙잡고 있을 수 있다.
5. 완료된 Orca 워크스페이스는 `orca worktree rm --worktree id:<id> --json`으로, 완료된 Git 전용 worktree는
   `git worktree remove <path>`로 삭제한다. 어떤 worktree도 그 로컬 브랜치를 체크아웃하지 않았는지 확인한다. 검증한 뒤
   바뀐 브랜치는 남도록 `git update-ref -d refs/heads/<branch> <verified-commit>`으로 그 ref를 삭제한다. 삭제한 뒤에는
   해당하는 로컬 `branch.<branch>` Git 설정을 지운다.

프로세스가 남아 있으면 worktree와 브랜치를 그대로 두고 보고에 그 프로세스를 적는다. 완료되지 않았거나 검사에 실패한 worktree는
질문 없이 그대로 두고, 푸시하지 않은 커밋이나 실패한 검사 같은 이유와 함께 보고에 나열한다.

세션이 작업한 주 클론은 작업이 끝났을 때, 즉 커밋하고 푸시했으며 커밋하지 않은 변경이 없을 때 기본 상태로 되돌린다.
`git switch main`을 한 다음 `git merge --ff-only @{upstream}`을 실행하고, 이어서
`orca worktree set --worktree id:<worktree id> --display-name "<repository folder> · main" --json`을 실행한다. 세션이
정한 이름은 다시 정하기 전까지 이전 브랜치를 계속 보이기 때문이다. 다른 에이전트 세션이 그 클론에서 실행 중이지 않을 때만 이렇게
한다. 즉 `orca terminal list --worktree id:<worktree id> --json`이 `$ORCA_TERMINAL_HANDLE` 외에 에이전트를 실행하는 터미널을
나열하지 않고, `lsof -d cwd -Fpn`이 그 안에 다른 에이전트 프로세스를 보이지 않을 때다. 그렇지 않으면 브랜치를 그대로
두고 최종 보고에 그 사실을 적는다. 작업을 위해 만든 worktree는 위 단계로 삭제한다.

그다음 그 범위에서 세션이 유지하는 workspace 중 어떤 종류의 터미널도 없고, 즉 Claude Code나 Codex 세션도 셸도 없고,
커밋하지 않았거나 푸시하지 않은 변경이 없는 것, 예를 들어 주 클론이나 티켓의 폴더마다
`orca worktree set --worktree id:<workspace id> --workspace-status completed --json`으로 `completed`를 설정한다. Orca는
상태 ID를 검증하지 않고 저장한다. 같은 저장소의 worktree가 이미 `todo`, `in-progress`, `in-review`, `completed`가 아닌
ID를 사용하면 보드를 사용자 정의한 것이므로 그 상태는 바꾸지 않는다. 플러그인 훅은 커밋하지 않았거나 푸시하지 않은 작업이
있는 worktree를 `completed`로 바꾸는 것을 거부한다. 보고에는 세션이 확인한 worktree를 모두 적는다. 삭제한 것은 각각, 유지한 것은 각각 그 이유와 함께 적는다.

### 열린 채로 둔 항목의 정리 안내

이번 정리에서 소유권만 입증하지 못해 남겨 둔 유휴 셸이나, 터미널의 닫기 검사만 통과하지 못해 남겨 둔 worktree가 있으면
아래 보고 명령을 실행한다. 이번 정리에서 만난 핸들과 worktree ID만 넘긴다. 필요한 경우 옵션을 반복한다. worktree 브랜치가
작업 완료 검사를 통과했는지 확인한다. 커밋하지 않았거나 푸시하지 않은 작업이 있는 worktree, 입력 중인 글이 있거나 프로세스가
실행 중인 셸은 제외한다.

```text
python3 <plugin-root>/skills/orca-session-cleanup/scripts/session_overview.py --recommend-cleanup \
  [--kept-shell <handle>] [--kept-worktree <worktree_id>]
```

안내가 반환되면 사용자의 언어로 보고 마지막에 한 줄을 넣는다. 명령은 worktree와 그 터미널을 한 항목으로 센다. 항목이 없으면 출력하지
않는다. 사용자가 요청할 때까지 스킬 실행을 기다린다.
