# 위임

> 영어 원본: [delegation.md](../../../../../skills/skill-issue-creator/references/delegation.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

이슈를 담당 플러그인의 저장소에 있는 세션으로 넘기는 규칙이다.
`orca status --json`이 접근 가능한 런타임을 보고하고 이 세션이 그 저장소에서 작업 중이 아니면 초안을 쓰기 전에 읽는다.
인계하면 초안 작성, 중복 검색, 등록, 검증을 다른 세션이 맡으므로 원래 세션은 자기 작업으로 돌아간다.

## scout에게 초안 맡기기

초안을 작성할 세션에서 이 방식을 시범 적용한다. 담당 저장소의 세션으로 인계하는 경우에는 인계를 마치고, 2단계의
요구 사항을 확정한 뒤 시작한다. 먼저 메인 세션에서 5단계 검색을 수행한다. 확정된 빈틈에서 키워드 묶음을 골라
`scripts/search_issues.py`를 실행한다. 일치할 가능성이 있는 이슈는 그 빈틈을 다루거나 그와 충돌하는지 판단하는 데
필요한 본문을 읽는다. 4~6단계에 명시된 담당 원본과 관련 참조를 scout에게 줄 근거로 모은다. 원본 대조와 초안 작성은
scout가 맡는다.

확정된 자료를 다음 필드가 담긴 JSON 객체 하나로 보낸다.

- `gap`과 `owning_paths`에는 1단계에서 정리한 빈틈과 담당 파일 경로를 넣는다.
- `requirements`에는 각 요구 사항과 그 근거가 된 사용자 메시지를 넣는다.
- `tracker`에는 `find_tracker.py`의 결과를 넣는다.
- `identifiers`에는 1단계에서 모은 사례의 식별자를 넣는다.
- `search_result`에는 모든 검색어와 결과를 포함해 `search_issues.py`가 출력한 전체 JSON 객체를 넣는다.
- `sources`에는 관련 담당 원문, 내용 규칙, 그 밖의 초안 작성 규칙, 트래커에서 다시 읽어 확인한 내용을 넣고
  각 출처의 파일 경로나 이슈 링크를 적는다.

호스트의 scout 경로와 검증 절차를 사용한다. [Claude Code](../../../instructions/claude-agents.ko.md#역할-실행기)에서는
이 자료를 scout 할당에 넣고, 실행기가 요구하는 파일마다 저장소 밖에 임시 파일을 쓴다.
[Codex](../../../instructions/codex-agents.ko.md#조사)에서는 대화를 fork하지 않고 이 자료를 scout 할당으로 보낸다.
자료에 비밀 정보를 넣지 않는다. 인증이 필요한 트래커 접근은 메인 세션에서만 한다. scout에는 도구를 호출하지 않고
전달받은 자료만으로 작업하라고 지시한다.

scout에게 규칙을 대조하고 검색 결과를 읽은 뒤 초안 작성 규칙을 적용하라고 한다. scout 역할의 보고 형식에 다음 필드를
담은 JSON 객체를 반환하게 한다. `draft`는 제목, 태그, 본문이며, 작업을 진행할 수 없으면 `null`이다. `matches`에는
일치한 이슈마다 번호, 링크, 유형을 넣고 유형에는 `duplicate`, `conflicting`, `closed`, `related`를 쓴다.
`undecided_choices`에는 아직 결정하지 않은 제안의 선택지를 모두 넣는다. 갱신 미리 보기에는 중복된 열린 이슈의
수정 초안을 넣을 수 있다. 제공한 근거가 부족하면 scout는 메인 세션이 확인할 내용을 밝힌다.

메인 세션은 쓰기 전에 5단계에 따라 중복, 충돌, 닫힌 이슈를 처리하고 6단계에 따라 미결 선택지를 묻는다. 사용자의
답을 초안에 반영하고 각 요구 사항에 대응하는 문구를 확인한다. 7~9단계의 승인 확인, 검증, 공개 정보 유출 검사,
트래커 쓰기, 등록 내용 다시 읽기, 사용자 미리 보기도 메인 세션이 수행한다. scout 결과가 없거나 검증할 수 없으면
메인 세션에서 원본 대조와 초안 작성을 마친다. 기존 검색 결과가 아직 유효하면 재사용한다.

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
- "인계"의 전송이 수락되지 않거나, 위임받을 세션이 하나도 유휴 상태가 되지 않는다.

## 위임받을 세션 찾기

`<host>`는 Claude Code에서는 `claude`, Codex에서는 `codex`이다. 이 세션과 같은 호스트의 세션만 사용한다.

1. `orca terminal list --worktree id:<workspace id> --json`으로 작업 공간과 그에 속한 각 워크트리의 터미널을 나열한다.
2. 다음을 모두 만족하는 첫 번째 `<host>` 터미널을 고른다.
   - `orca terminal wait --terminal <handle> --for tui-idle --timeout-ms 5000 --json`이 `wait.satisfied`를 보고한다.
   - `orca terminal read --terminal <handle> --screen`에 열린 질문이나 승인 프롬프트가 없다.
   - 입력 줄이 비어 있다. `--text x`를 보내고 줄에 `x`만 보이면 `--text $'\x7f'`로 지운다.
     그렇지 않으면 `x`를 지우고 그 터미널에는 아무것도 보내지 않은 채 다음 터미널로 넘어간다.
3. 통과한 터미널이 없으면 담당 작업 공간에서
   [터미널에서 에이전트 시작](../../../instructions/cross-repository.ko.md#터미널에서-에이전트-시작) 절차를 따른다.
   모델과 추론 강도는 [세션 위치](../../../instructions/cross-repository.ko.md#세션-위치)의 그 밖의 세션 행을 따른다. 이어서
   `orca terminal wait --terminal <handle> --for tui-idle --timeout-ms 60000 --json`을 실행한다.
   한 번 더 길게 기다린 뒤에도 `wait.satisfied`가 false이면 이 세션에서 등록한다.

다른 세션의 프롬프트에 답하지 않는다.
전송 및 읽기 플래그에는 [메시지 규칙](../../../instructions/cross-repository.ko.md)을 적용한다.

## 원래 세션

세션 시작 훅은 대화형 Orca 터미널마다
`$ORCA_USER_DATA_PATH/hei5enbug-agent-setup/terminals/$ORCA_TERMINAL_HANDLE.json`에 기록을 남긴다.
그 기록의 `transcript_path`를 읽는다. 이 값이 원래 세션의 대화 기록 파일이다.
원래 터미널 핸들은 `$ORCA_TERMINAL_HANDLE`이다.

## 인계

`orca terminal send --terminal <handle> --text "<handoff>" --enter --json`으로 메시지 하나를 보낸다.
다음 내용을 담는다.

- 이슈 하나에 대해 `skill-issue-creator`를 실행하라는 지시
- 몇 줄로 정리한 빈틈, 플러그인 내부의 담당 파일 경로, 1단계에서 모은 사례의 식별자
- 원래 세션의 대화 기록 파일과, 그 안의 사용자 메시지를 모두 읽고 위임받은 세션에서 요구 사항 및 질문 규칙을 적용하라는 지시
- 원래 터미널 핸들과 "결과 회신" 절차를 따르라는 지시

인계 메시지에 터미널 소유권을 알리는 문장을 넣을 때와 위임받은 터미널이 닫힌 뒤의 정리에는
[결과 하나를 받는 인수인계](../../../instructions/cross-repository.ko.md#결과-하나를-받는-인수인계) 규칙을 적용한다.

비밀 정보는 넣지 않고, 대화 기록 파일 외의 로컬 경로도 넣지 않는다.
전송이 `accepted: true`를 보고하면 인계가 끝난 것이다. 작업이 끝날 때까지 기다리지 않는다.
어느 작업 공간의 세션이 이슈를 맡았고 그 세션에서 질문이 표시된다는 점을 사용자에게 한 줄로 알린 뒤 원래 작업을 계속한다.

보고는 이 터미널의 Orca 메일함으로 도착하며, 메일함은 이 터미널이 열려 있는 동안만 보고를 보관한다.
호스트가 백그라운드 명령 종료를 알리는 기능을 제공하면 다음 명령을 백그라운드에서 실행한다.
`orca orchestration check --terminal $ORCA_TERMINAL_HANDLE --wait --types status --timeout-ms 1800000 --json`.
그렇지 않거나 명령이 시간 초과되면, 최종 답변 전에 같은 검사를 `--wait` 없이 한 번 실행한다.
보고를 받으면 이슈 등록 결과와 남겨 둔 워크트리의 내역을 사용자에게 전달한다.

## 위임받은 세션

대화 기록 파일을 사용자 메시지의 원본으로 삼아 `skill-issue-creator`를 2단계부터 실행한다.
사용자에게 질문할 때는 이 세션에서 묻는다. 절차가 끝나면 "결과 회신"을 따른다.

## 결과 회신

정리, 원래 터미널 핸들로 보고 전달, 인계 전용 터미널 닫기에는
[결과 하나를 받는 인수인계](../../../instructions/cross-repository.ko.md#결과-하나를-받는-인수인계) 규칙을 적용한다.
이슈 링크나 등록하지 않은 이유와 함께, 남겨 둔 각 워크트리의 이름과 이유를 보낸다. 초안은 넣지 않는다.
