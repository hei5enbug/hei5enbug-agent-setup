# 위임

> 영어 원본: [delegation.md](../../../../../skills/skill-issue-creator/references/delegation.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

이슈를 담당 플러그인의 저장소에 있는 세션으로 넘기는 규칙이다.
Orca나 Herdr가 실행 중이고 이 세션이 그 저장소에서 작업 중이 아니면 초안을 쓰기 전에 읽는다.
인계하면 초안 작성, 중복 검색, 등록, 검증을 다른 세션이 맡으므로 원래 세션은 자기 작업으로 돌아간다.

앱은 [어느 앱을 쓸지](../../../instructions/cross-repository.ko.md#어느-앱을-쓸지)에서 정한다. 앱이 Herdr이면 아래의 Orca
명령마다 이 파일 끝의 "Herdr에서" 표를 대신 적용한다.

## 결정

`find_tracker.py` 결과에서 `plugin_name`을 가져온다.
담당 저장소는 `orca repo list --json`에 등록된 저장소 중, 복제본에 그 플러그인 이름을 명시한
`.claude-plugin/plugin.json`이나 `.codex-plugin/plugin.json`이 있는 저장소이다.
이 세션의 작업 디렉터리가 속한 Git 루트에 그 이름을 명시한 매니페스트가 있으면 이미 담당 저장소에서 작업 중인 것이다.
이때는 이 파일의 나머지를 건너뛰고 이 세션에서 계속한다.

다음 중 하나라도 성립하면 이 세션에서 이슈를 등록하고 이유를 한 줄로 밝힌다.

- Orca에 담당 저장소의 작업 공간이 없다. 작업 공간은 복제본이나
  `orca worktree list --repo id:<repoId> --json`에 나오는 워크트리 중 하나이다.
- `ORCA_TERMINAL_HANDLE`이 설정되지 않았거나, "원래 세션"의 기록에 `transcript_path`가 없다.
- "인계" 메시지가 큐에 들어가지 않거나, 위임받을 세션을 찾거나 시작할 수 없다.

## 위임받을 세션 찾기

`<host>`는 Claude Code에서는 `claude`, Codex에서는 `codex`이다. 이 세션과 같은 호스트의 세션만 사용한다.

1. `orca terminal list --worktree id:<workspace id> --json`으로 작업 공간과 그에 속한 각 워크트리의 터미널을 나열한다.
2. 첫 번째 `<host>` 에이전트 터미널을 고른다.
3. 목록에 해당 터미널이 없으면 담당 작업 공간에서
   [터미널에서 에이전트 시작](../../../instructions/cross-repository.ko.md#터미널에서-에이전트-시작) 절차를 따른다.
   모델과 추론 강도는 [세션 위치](../../../instructions/cross-repository.ko.md#세션-위치)의 그 밖의 세션 행을 따른다.

## 원래 세션

세션 시작 훅은 대화형 Orca 터미널마다
`$ORCA_USER_DATA_PATH/hei5enbug-agent-setup/terminals/$ORCA_TERMINAL_HANDLE.json`에 기록을 남긴다.
그 기록의 `transcript_path`를 읽는다. 이 값이 원래 세션의 대화 기록 파일이다.
원래 터미널 핸들은 `$ORCA_TERMINAL_HANDLE`이다.

## 인계

[다른 세션에 메시지 보내기](../../../instructions/cross-repository.ko.md#다른-세션에-메시지-보내기) 절차에 따라 아래 내용을
메시지 하나에 담아 큐에 넣는다.

- 이슈 하나에 대해 `skill-issue-creator`를 실행하라는 지시
- 몇 줄로 정리한 빈틈, 플러그인 내부의 담당 파일 경로, 1단계에서 모은 사례의 식별자
- 원래 세션의 대화 기록 파일과, 그 안의 사용자 메시지를 모두 읽고 위임받은 세션에서 요구 사항 및 질문 규칙을 적용하라는 지시
- 원래 터미널 핸들과 "결과 회신" 절차를 따르라는 지시

인계 메시지에 터미널 소유권을 알리는 문장을 넣을 때와 위임받은 터미널이 닫힌 뒤의 정리에는
[결과 하나를 받는 인수인계](../../../instructions/cross-repository.ko.md#결과-하나를-받는-인수인계) 규칙을 적용한다.

비밀 정보는 넣지 않고, 대화 기록 파일 외의 로컬 경로도 넣지 않는다.
Orca가 메시지를 큐에 넣으면 어느 작업 공간의 세션이 이슈를 맡았고 그 세션에서 질문이 표시된다는 점을 사용자에게 한 줄로
알린 뒤 원래 작업을 계속한다.

보고는 이 터미널의 Orca 메일함으로 도착하며, 메일함은 이 터미널이 열려 있는 동안만 보고를 보관한다.
호스트가 백그라운드 명령 종료를 알리는 기능을 제공하면 다음 명령을 백그라운드에서 실행한다.
`orca orchestration check --terminal $ORCA_TERMINAL_HANDLE --wait --types status --timeout-ms 1800000 --json`.
그렇지 않거나 명령이 시간 초과되면, 최종 답변 전에 같은 검사를 `--wait` 없이 한 번 실행한다.
보고를 받으면 이슈 등록 결과와 남겨 둔 워크트리의 내역을 사용자에게 전달한다.

## 위임받은 세션

대화 기록 파일을 사용자 메시지의 원본으로 삼아 `skill-issue-creator`를 2단계부터 실행한다.
사용자에게 질문할 때는 이 세션에서 묻는다. 절차가 끝나면 "결과 회신"을 따른다.

## Herdr에서

세션 시작, 메시지, 보고는 [Herdr 세션](../../../instructions/herdr-sessions.ko.md)을 따른다.

| Orca 단계 | Herdr에서 |
|---|---|
| 담당 저장소와 그 workspace | 그 플러그인 이름을 명시한 매니페스트가 있는 복제본. `hc ls --json`에 있는 살아 있는 터미널의 `cwd`이거나 이 세션이 이미 아는 복제본이다. 어느 쪽으로도 찾지 못하면 이 세션에서 이슈를 등록한다. |
| workspace에서 `<host>`의 첫 에이전트 터미널 | `hc ls --json`에서 `agent`가 `<host>`이고 `cwd`가 그 복제본이나 그 worktree 안에 있는 첫 터미널 |
| 마커의 `transcript_path`와 원래 터미널 핸들 | `python3 <Source directory>/scripts/session_app.py`가 출력하는 `transcript_path`와 `terminal` |
| 대기열에 들어간 메시지 | 전달된 메시지. 전달되지 않으면 이 세션에서 이슈를 등록한다. |
| 메일함에서 보고를 기다리기 | 작업을 계속한다. 보고는 입력으로 도착한다. |

## 결과 회신

정리, 원래 터미널 핸들로 보고 전달, 인계 전용 터미널 닫기에는
[결과 하나를 받는 인수인계](../../../instructions/cross-repository.ko.md#결과-하나를-받는-인수인계) 규칙을 적용한다.
이슈 링크나 등록하지 않은 이유와 함께, 남겨 둔 각 워크트리의 이름과 이유를 보낸다. 초안은 넣지 않는다.
