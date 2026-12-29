# 응답 언어, 질문 대화상자, 코드 주석, DataGrip, 공개 경계 가드

> 영어 원본: [guards.md](../../guards.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

이 문서는 응답 언어, 질문 대화상자, 코드 주석, DataGrip 쿼리, 공개 경계 가드를 설명합니다.

## 응답 언어

언어 가드인 `scripts/language_guard.py`는 모든 답변과 진행 상황 안내가 응답 언어로 작성되었는지 확인합니다.
Claude Code는 `language` 설정에서 언어를 가져오며, 로컬 프로젝트 설정, 프로젝트 설정, 사용자 설정 순서로 읽습니다.
설정이 없으면 아무것도 강제하지 않습니다. Codex는 `HEI5ENBUG_RESPONSE_LANGUAGE`를 읽고, 설정하지 않으면 한국어를
사용합니다. 고유한 문자 체계가 있는 언어만 검사합니다. 한국어, 일본어, 중국어, 러시아어, 우크라이나어, 그리스어,
아랍어, 히브리어, 태국어, 힌디어입니다. 영어나 프랑스어 같은 다른 언어에는 지침만 적용됩니다.

검사는 코드, 인용, URL을 제외합니다. 글자 중 대상 문자 체계의 비율이 30% 이상이면 통과하며, 아주 짧은 글은 항상
통과합니다. 답변이 통과하지 못하면 `Stop` 훅이 다시 쓰도록 요청하며, 한 턴에 최대 3번까지 요청합니다.
Claude Code는 이 요청을 훅 오류가 아니라 `Stop hook feedback`으로 표시하고, Codex는 이어서 진행하라는 프롬프트로
받습니다. 위임된 자식 세션은 검사하지 않습니다. 역할 실행기의 자식처럼 `HEI5ENBUG_ASSIGNED_ROLE`이나
`HEI5ENBUG_PARENT_SESSION`이 설정된 세션은 조정 세션에 답변을 돌려주고, 조정 세션이 사용자에게 응답합니다.
다른 언어로 쓴 진행 상황 안내가 나오면 `PostToolUse` 훅이 같은 턴에서 모델의 다음 요청 전에 알림을 추가합니다.
Claude Code는 이 훅을 동기로 실행하며, 문서에 따르면 백그라운드 훅의 `additionalContext`는 다음 대화 턴에 Claude에게 전달됩니다. Codex는 이 훅을 백그라운드로 실행하고, 출력을 그 턴의 다음 모델 요청에 추가합니다. 사용자가 다른 언어로
요청한 글은 코드 블록이나 인용 블록에 넣습니다.

## DataGrip 쿼리 가드

두 호스트의 `PreToolUse` 훅과 `hooks/codex-hooks.json`만 등록하는 `PermissionRequest` 훅인 `scripts/datagrip_guard.py`는
DataGrip MCP 도구 `execute_sql_query` 실행 전에 동작합니다.
가드는 `projectPath`가 가리키는 DataGrip 프로젝트의 `.idea/dataSources.xml`에서 연결 정보를 읽습니다.
운영이 아니고 확인된 연결에서는 PostgreSQL과 SQL Server의 읽기 쿼리를 승인 없이 실행합니다. PostgreSQL 읽기는 읽기 전용 트랜잭션에서
`SET LOCAL statement_timeout = '60s';`와 함께 실행됩니다. 운영 연결에서는 PostgreSQL 읽기 전에 기록된 계획이 필요하고, SQL Server 읽기에는
잠금 안전장치가 붙습니다([운영 읽기 규칙](approval-guard.ko.md#운영-데이터베이스-읽기) 참고). `approval_guard`를 켜면 비파괴적인 PostgreSQL·SQL Server
쓰기는 다른 모든 쓰기와 세션 쓰기 승인(`write:session`)을 공유합니다. 알 수 없는 연결, 그 밖의 데이터베이스 종류,
가드가 해석하지 못한 텍스트도 같은 승인을 사용합니다. 연결 이름의 `승인`은 그 자체로는 아무 효과가 없습니다.
코드에 `delete`, `drop`, `truncate`가 이름으로 든 문장과 SQL 분류기가 파괴적으로 판단한 문장은 매번 승인을 요청합니다.
`DO`, `EXEC`, `EXECUTE`, `CALL`로 시작하는 문장도 여기에 포함됩니다. 여기서 코드는 문자열 리터럴, 주석, 따옴표나 대괄호로 묶은
식별자를 뺀 나머지 텍스트이므로, 그 안에서만 `delete`를 언급하는 `SELECT`는 읽기로 남습니다. 운영이 아닌 PostgreSQL
연결([운영 데이터베이스 읽기](approval-guard.ko.md#운영-데이터베이스-읽기) 참고)에서 `pglast` 파서가 텍스트를 확인하면, 자기 문장에 `WHERE`가 있는 `DELETE`와, 본문이
PL/pgSQL로 파싱되고 `DROP`, `TRUNCATE`, `EXECUTE`, `ALTER`, `GRANT`, `REVOKE`, `CALL`, 중첩 `DO`, `WHERE` 없는 `DELETE`,
위험 함수 호출(따옴표로 감싼 이름도 검사하며, 여기서는 `set_config`와 `pg_sleep`는 허용)이 없는 `DO` 블록이 대신 세션
쓰기입니다. 세미콜론 없이 문장을 이어 쓸 수 있는 SQL Server와 파서가 확인하지 못한 텍스트는 계속 매번 묻습니다.
SQL Server 읽기에는 `SET NOCOUNT`,
`LOCK_TIMEOUT`, `DEADLOCK_PRIORITY`, `TRANSACTION ISOLATION LEVEL READ UNCOMMITTED|READ COMMITTED|SNAPSHOT`,
`ARITHABORT`,
`ANSI_NULLS`, `ANSI_WARNINGS`, `ANSI_PADDING`, `QUOTED_IDENTIFIER`, `CONCAT_NULL_YIELDS_NULL`, `XACT_ABORT`,
`STATISTICS IO|TIME`,
`SHOWPLAN_XML|ALL|TEXT` 문장도 함께 쓸 수 있습니다.
Codex에서는 쓰기가 준비된 상태면 Codex의 네이티브 승인 창을 열고, 그렇지 않으면 코드와 함께 거부합니다.
매번 묻는 쿼리는 항상 코드와 함께 거부합니다([승인 가드](approval-guard.ko.md#승인-가드)를 참고하세요). 토글을 끄면 모든 쓰기가 이전처럼 승인을 요청합니다. Claude Code에서는 시작된 스킬의 유지된 항목이 선언한 비운영 연결의 쿼리가 묻지 않고 실행됩니다([쓰기나 호출 매칭](approval-guard.ko.md#쓰기나-호출-매칭) 참고). Codex에서는 `/hooks`
에서 이 훅을 신뢰해야 합니다.

선택 사항으로 `pglast` 파서를 한 번 설치할 수 있습니다.

```bash
uv venv --python 3.12 "${XDG_STATE_HOME:-$HOME/.local/state}/hei5enbug-agent-setup/sql-parser"
uv pip install --python "${XDG_STATE_HOME:-$HOME/.local/state}/hei5enbug-agent-setup/sql-parser/bin/python" pglast==8.4
```

파서가 없으면 PostgreSQL은 더 엄격한 텍스트 검사로 대체합니다. 이 검사는 승인을 더 자주 요청할 수 있지만, 승인 없이 쓰기가 실행되는 일은 여전히 없습니다.

## 질문 대화상자 가드

공용 Bash `PreToolUse` 검사는 브랜치 삭제가 실행되기 전에 거부할 수 있습니다. 삭제 요청이 앞서 나온 서로 다른
브랜치 목록 둘 이상을 가리킬 수 있고 각 목록에 이름이 붙어 있으면, 사용자가 브랜치를 선택할 때까지 해당 목록의
브랜치 삭제를 막습니다. 목록에 같은 브랜치가 일부 포함돼 있어도 적용합니다. 삭제할 브랜치를 밝히는 대화상자 선택이나
정확한 브랜치 이름을 담은 자유 입력을 받으면 검사를 통과합니다. 이후 요청에서 대상을 직접 지정하면 일반 검사를 거쳐 진행합니다.
다른 범위 결정에는 [확인 질문 규칙](../instructions/asking-the-user.ko.md#여러-해석이-가능한-신호)을 적용합니다.

`hooks/hooks.json`의 `PreToolUse` 훅은 Claude Code의 `AskUserQuestion`과 Codex의 `request_user_input`에 대해
`scripts/question_guard.py`를 실행합니다. 선택지 이름이 "Other", "Custom", "Type your own", "직접 입력", "기타",
"직접 작성" 같은 자유 입력 이름과 같으면 대화상자가 열리기 전에 호출을 거부합니다. 대소문자, 끝의 문장 부호,
"(Recommended)" 같은 끝의 괄호 메모는 무시합니다. "Other files" 같은 이름은 통과합니다.

거부 메시지는 에이전트에게 그 선택지를 지우고 호스트가 제공하는 자유 입력 줄을 쓰라고 알립니다. 질문 문구와 다이어그램
위치 규칙은 [사용자에게 묻기](../instructions/asking-the-user.ko.md)에 있습니다.

Codex에서는 `/hooks`에서 이 훅을 신뢰합니다. Codex CLI 0.171.0에서 기록한 `probe-question-hook` 실행은
`tool_input.questions`를 받았고, 거부가 질문 호출을 멈추는 것을 확인했습니다.

같은 스크립트를 두 호스트의 `Stop`에서도 실행합니다. 최상위 세션의 답변 어디에든 `?`나 `？`가 있거나 사용자에게 결정을
요청하는 문장이 있을 때마다 안내합니다. 이번 턴의 마지막 질문 도구 호출에서 오류가 반환됐으면 안내를 건너뜁니다. 코드,
인용 블록, 링크의 글자와 주소, 본문에 그대로 쓴 URL, 따옴표 안의 말, 표의 행은 검사하지 않습니다. 다음 고정 표현을 쓴
문장을 결정 요청으로 봅니다.

- 영어: "tell me"나 "let me know" 뒤에 which, whether, what, how가 오는 표현. "please" 뒤에 choose, pick, decide, select,
  confirm whether, confirm which가 오는 표현.
- 한국어: 골라, 선택해, 정해, 결정해, 승인해, 답해 뒤에 주세요나 주십시오가 오는 표현. -지로 끝나는 간접 의문 뒤에 알려,
  말씀해, 확인해와 주세요나 주십시오가 오는 표현.

"Let me know if you need more."처럼 열린 제안은 통과합니다. 다른 말로 한 결정 요청, 물음표 없이 다른 언어로 한 결정 요청,
따옴표나 표의 행 안에만 적은 질문은 이 검사가 찾지 못합니다. 이런 질문에도
[사용자에게 묻기](../instructions/asking-the-user.ko.md)의 규칙은 적용됩니다.

안내는 꼭 필요한 질문이든 선택 질문이든 질문 도구로 묻고, 대화에서 이미 결정됐으면 작업을 이어가고, 사용자에게 하는 질문이
아니면 서술문으로 고치거나 인용하라고 알립니다. Claude Code에서는 훅이 `additionalContext`에
안내를 담아 반환합니다. Codex에서는 `decision: "block"`을 반환해 작업을 이어가도록 요청합니다. 이때 답변은 이미
사용자에게 보였을 수 있습니다.

Codex의 `Stop` 훅은 이번 턴의 마지막 차단 질문이 사용자 답 없이 돌아왔으면 질문이 없는 답변도 막습니다. 빈 결과,
자동·시간 초과·수락·대기열 결과, 일부만 답한 결과가 여기에 해당합니다. 직접 부른 `request_user_input`과 코드 모드 `exec`
셀로 감싼 호출을 모두 다루며, 셀의 출력을 돌려주는 `wait` 호출도 포함합니다. 감싼 호출은 셀이 출력한 내용이 스크립트
텍스트이므로 Codex의 확인된 답 기록이 있을 때만 답한 것으로 봅니다. 안내는 아직 답이 없는 질문 id를 밝히고 그 질문만
`request_user_input`으로 다시 묻게 합니다. 사용자 메시지가 오면 새 턴이 시작되어 기다림이 끝나고, 도구 오류에는 기존처럼
최종 답변에서 한 번 묻는 것을 허용합니다. `PreToolUse` matcher는 질문 도구의 `message_user__` 이름도 받습니다.

## 코드 주석 검사

공용 `UserPromptSubmit` 훅은 Git 기준점과 턴이 시작되기 전에 변경된 Python 경로를 기록합니다.
공용 `Stop` 훅은 턴이 끝날 때 변경된 경로 중 앞서 기록한 경로를 제외하고 검사합니다. Claude Code와 Codex에서는
`Stop` 훅이 사유와 함께 `decision: "block"`을 반환하면 작업을 이어 갈 수 있습니다.

- 명시적인 `__all__`이 있는 모듈에서는 편집한 함수와 블록의 설명용 주석을 찾습니다. 편집한 함수의 이름이 내보내기
  목록에 없고 README나 `docs/`에 API로 소개되지 않았다면 docstring도 지적합니다. 인식할 수 있는 도구 지시문은 보존합니다.
- 한 함수의 코드를 바꾸는 동안 같은 파일의 다른 함수에서 코드 수정 없이 주석이나 docstring을 삭제하면,
  검사 결과에 두 번째 함수의 이름이 나옵니다. 사용자가 해당 정리를 명시적으로 요청할 수 있습니다.
- 새 Python 테스트에는 설명과 단계 표식이 필요합니다. 새 공개 함수에는 docstring이 필요합니다.

에이전트가 지적을 반영하는 동안 검사 시작 때의 기준점을 유지합니다. 일부만 고친 상태는 다시 지적할 수 있으며
같은 상태의 지적은 한 번만 알립니다. 턴 시작 때 이미 변경된 경로는 건너뛰며 소스 파일을 수정하지 않습니다.
다른 도구나 규칙의 예외를 판단하고 이후에도 필요한 우회 이유를 기록하는 일은 세션이 맡습니다.

## 공개 경계 검사

두 호스트 모두 `approval_guard` 옵션의 활성화 여부와 관계없이 모든 프로젝트에서 `Bash`의 `PreToolUse` 훅이
`scripts/public_boundary_hook.py`를 호출합니다. 이 훅은 플러그인의 `.githooks/` 폴더에서 스캐너를 불러오며,
공개할 텍스트, 커밋, 태그에 홈 경로, 비밀 값 형태, 이메일 주소, 비공개 단어가 있으면 `git` 또는 `gh` 쓰기를
실행 전에 차단합니다. 차단할 때는 발견한 항목마다 종류와 위치만 보고하며, 일치한 값은 보고하지 않습니다.
`git`이나 `gh` 단어가 없는 명령, 읽기 전용 명령, 다른 저장소를 대상으로 한 명령은 출력 없이 통과합니다.
`git`이나 `gh` 단어가 나타나기 전에는 표준 라이브러리 외에 아무것도 불러오지 않습니다.

설치된 플러그인이 공개로 선언한 저장소는 보호 대상입니다. 루트 `issue-target.json`에 `"public": true`가 있고,
`tracker`의 종류가 `github`이며 위치가 `<owner>/<repo>`인 경우입니다. 설치된 플러그인은
`CLAUDE_CONFIG_DIR`(기본값 `~/.claude`) 아래 Claude Code의 `plugins/installed_plugins.json`에 있는 플러그인,
`CODEX_HOME`(기본값 `~/.codex`)의 `plugins/cache/<marketplace>/<plugin>/<version>` 아래 각 플러그인의 최신 캐시 버전,
그리고 실행 중인 플러그인의 루트(`CLAUDE_PLUGIN_ROOT`, Codex에서는 `PLUGIN_ROOT`)입니다. `gh` 쓰기는 `--repo`나 `-R`이
보호 대상 저장소를 지정하면 검사 범위에 듭니다. 그 옵션이 없으면 `GH_REPO`가 지정한 저장소를 따릅니다. 이 값은 해당 명령에
인라인으로 설정하거나, 같은 명령의 앞선 `export`로 설정하거나, 훅의 환경에 설정할 수 있습니다. 둘 다 없으면 작업 디렉터리의
`origin`을 따릅니다. `gh issue comment <url>`처럼 이슈나 풀 리퀘스트 URL 피연산자는 그 URL의 저장소를 지정하며, `gh api`
엔드포인트의 `{owner}`와 `{repo}` 자리표시자는 `gh`와 같이 `GH_REPO`나 작업 디렉터리의 `origin`으로 채웁니다. 호스트가 붙은
저장소 이름은 `github.com`의 저장소만 보호합니다. `git.example.com/<owner>/<repo>`는 다른 저장소입니다. 호스트 없이 지정한
저장소와 현재 저장소는 `GH_HOST`가 설정한 호스트를 따르며(인라인, `export`, 훅의 환경 모두 해당), 없으면 `github.com`입니다. 댓글이나 메시지를
남기는 `gh`의 close, reopen, merge도 쓰기입니다. 앞에 붙인 `NAME=value`는 해당 명령에만 적용됩니다. `git` 커밋과 태그는 그 저장소의
`origin`이 보호 대상 저장소일 때 검사 범위에 듭니다. 그 저장소는 작업 디렉터리의 체크아웃이거나, 명령이 `--git-dir`,
`GIT_DIR`, `GIT_WORK_TREE`로 지정한 git 디렉터리입니다. `git push`는 닿는 목적지 중 하나라도 보호 대상이면 검사 범위에
듭니다. 목적지는 명시한 URL이나 remote 이름이며 remote의 push URL로 확인하고, 없으면 브랜치의 push remote, 그다음
`origin`입니다. push는 보내는 ref에서 닿는 모든 커밋을 검사합니다. ref를 지정하지 않으면 HEAD를 검사하고,
`push.default=matching`이나 `remote.<name>.push` 설정이 더 보낼 수 있으면 모든 로컬 브랜치도 검사합니다. `--all`이면
모든 브랜치, `--tags`이면 태그를 검사하고, 지정한 ref가 아직 없으면 HEAD와 모든 브랜치를 검사합니다. `2>&1` 같은
리다이렉트는 ref로 보지 않습니다. 이때 설정되어 있고 보호 대상인 목적지 remote의 원격 추적 ref에 있는 커밋만 제외합니다. 따라서 무관한
remote가 이미 가진 커밋도 검사합니다. 이 값들의 변수는 `git -c` 설정의 변수를 포함해 명령 자신의 할당으로 확장하며,
확인할 수 없는 대상은 보호 대상으로 봅니다. 확인할 수 없는 `--repo`, `GH_REPO`, push 목적지는 검사하고, 확인할 수 없는 git
디렉터리는 차단합니다. 확인할 수 없는 `-C`나 `cd` 값도 `git` 쓰기와 저장소를 지정하지 않은 `gh` 쓰기 앞에서는 차단합니다. 저장소를 고르는 디렉터리(`-C`,
`--git-dir`, `--work-tree`, `GIT_DIR`, `GIT_WORK_TREE`)는 공개되는 텍스트로 검사하지 않습니다.

`--body-file -`, `-F -`, `git commit -F -`처럼 본문을 표준 입력에서 읽는 쓰기는 그 출처와 함께 검사합니다. heredoc은
명령의 일부로, 파이프라인은 `|`로 끝나는 앞 줄의 명령을 포함한 앞선 명령과, 와일드카드를 확장한 뒤 `cat`이나 `<`
리디렉션이 지정한 파일로, `echo`나 `printf`는 그 텍스트로
검사합니다. 그 밖의 명령이 파이프라인에 내용을 넣으면 실행 전에 출력을 검사할 수 없으므로 쓰기를 차단합니다. 명령 치환으로
만든 본문이나 메시지는 치환이 heredoc, 리터럴 텍스트의 `echo`나 `printf`, 이름을 지정한 파일의 `cat`이면 검사하고, 그 밖에는
차단합니다. 이름 있는 파이프처럼 일반 파일이 아닌 입력 파일과 이름을 확인할 수 없는 파일도 그 파일을 기다리지 않고
쓰기를 차단합니다. `gh api`의 `-f`나 `--raw-field` 값은 리터럴 텍스트이며, `-F`나 `--field`만 `@file`을 읽습니다. 스캐너가
없거나 실패하면 훅은 `git`이나 `gh` 명령도 차단합니다.

다음 형태는 공개될 내용을 검사할 수 없으므로 훅이 차단합니다. 확인할 수 없는 `cd`나 `git -C` 디렉터리, heredoc이 아닌 명령
치환(리터럴 텍스트의 `echo`나 `printf`, 이름을 지정한 파일의 `cat`은 예외), 확인할 수 없는 표준 입력 파일 이름, 일반 파일이
아닌 입력 파일입니다. 대신 경로를 그대로 쓰거나, 본문을 heredoc이나 파일로 전달해야 합니다.

비공개 단어는 `HEI5ENBUG_PUBLIC_BOUNDARY_WORDS`가 지정한 파일과, 설치된 각 플러그인이 루트의
`public-boundary.json`에 정확히 `{"version": 1, "private_words_file": "<path>"}`로 선언한 파일에서 가져옵니다.
경로는 상대 경로이며 해당 플러그인 루트 안에 있어야 합니다. 텍스트 단어 파일은 한 줄에 단어나 구절 하나를 담고, `#` 주석
줄을 사용합니다. `.json` 파일은 [선언](development.ko.md#비공개-단어-목록-선언)에서 설명한 대로 `words`와 선택 항목인
`patterns`, `allowed_identity_emails`를 담습니다. 선언이 유효하지 않거나 파일을 읽을 수 없으면 플러그인 이름과 이유만
담은 문제로 보고하며, 단어는 보고하지 않습니다. 검사를 완료할 수 없으므로 쓰기를 차단합니다. 이 저장소에는 목록을 두지 않습니다.

공개 쓰기를 검사할 때 목록을 찾지 못하면 훅은 매번 그 사실을 알립니다. 통과한 쓰기는 사용자용 `systemMessage`와
모델용 `hookSpecificOutput.additionalContext`가 있는 JSON을 출력합니다. 차단된 쓰기는 오류 출력에 같은 문장을 추가합니다.

이 저장소의 체크아웃에서 설치된 플러그인이 오래되었거나 없는 세션을 위해 `.claude/settings.json`과
`.codex/hooks.json`의 프로젝트 훅도 유지하므로, 그곳에서는 호출 한 번에 두 훅이 모두 실행될 수 있습니다.
`skill-issue-creator` 스킬은 `skills/skill-issue-creator/scripts/scan_draft.py`를 호출해 게시 전에 같은 스캐너로
이슈 초안을 검사합니다. 트래커를 소유한 플러그인이 선언한 목록도 `--plugin-root`로 받아 읽으며, 그 플러그인이 설치되지
않았어도 읽습니다.

## 커밋과 푸시 시 필수 검사

Bash 디스패처는 도구 호출 전에 `scripts/required_checks_hook.py`를 실행합니다. 훅은 커밋이나 허용된 푸시 전에
필수 검사를 하나씩 나열하라고 에이전트에 알립니다. 대상 ref 중 하나라도 끝 커밋의 전체 테스트 실행 근거가 없거나,
끝 커밋을 로컬에서 확인하는 데 명시적 refspec이 필요하면 푸시를 거부합니다.

### 전체 테스트 실행 근거

푸시할 ref가 있는 저장소에서 다음 명령으로 전체 테스트 실행 근거를 기록합니다. `<plugin-root>`에는 플러그인의
소스 디렉터리를 넣습니다.

| 작업 | 명령 |
| --- | --- |
| 저장소의 전체 테스트 명령을 저장하거나 교체 | `python3 "<plugin-root>/scripts/required_checks.py" suite '<command>' ...` |
| ref의 끝 커밋을 깨끗하게 체크아웃한 상태에서 저장된 명령 하나를 실행 | `python3 "<plugin-root>/scripts/required_checks.py" run -- <command> [args...]` |
| 변경과 무관한 실패가 있는 커밋을 푸시하도록 사용자가 승인한 사실을 기록 | `python3 "<plugin-root>/scripts/required_checks.py" allow --commit <commit>` |

근거에는 저장소, 커밋, 명령, 체크아웃이 깨끗했는지 여부, 종료 코드, 출력의 마지막 부분을 기록합니다.
깨끗한 작업 트리에서 통과한 기록은 정확히 같은 커밋을 다시 푸시할 때도 유효합니다. `assume-unchanged`로 표시한 파일과
`skip-worktree`로 표시했지만 작업 트리에 있는 파일은 Git 인덱스와 일치해야 합니다. 희소 체크아웃 범위 밖의 파일처럼
`skip-worktree`로 표시되어 있고 작업 트리에 없는 파일은 검사에서 제외합니다.
승인은 승인된 커밋의 깨끗한 작업 트리에서 저장된 테스트 목록을 실행해 이미 기록한 실패에 적용됩니다. 테스트 명령을
고르는 법과 실패 처리 규칙은 [전체 테스트 실행 근거](../instructions/push-evidence.ko.md)를 참조합니다.

다음 표는 훅이 근거를 확인하는 조건을 보여 줍니다.

| 푸시 대상 | 훅이 확인하는 내용 |
| --- | --- |
| 브랜치 또는 기타 ref | 푸시 대상의 로컬 원격 추적 ref가 같은 커밋을 가리켜도 푸시할 원본 커밋을 검사합니다. |
| 명시적으로 지정한 태그 또는 `--tags` | 로컬 원격 추적 ref의 이력에 해당 커밋이 있어도 태그가 가리키는 정확한 커밋을 검사합니다. |
| 자동으로 함께 푸시하는 태그 | 푸시 대상에 같은 이름의 태그가 없으면 태그가 가리키는 정확한 커밋을 검사합니다. 푸시 대상의 태그를 읽을 수 없으면 푸시를 거부합니다. |
| 삭제 또는 드라이런 | 근거가 필요 없습니다. |
| 이름이 일치하는 ref, `--all`, `--mirror`, 또는 해석할 수 없는 기본 대상 | 명시적 refspec을 요구합니다. |
| 실제로 적용되는 서브모듈 모드가 `on-demand` 또는 `only` | 서브모듈마다 근거를 검사할 수 있도록 각각 푸시하라고 안내합니다. |

근거 검사에서 시간이 초과되거나 내부 오류가 발생하면 훅이 푸시를 거부합니다. 거부 사유에 근거를 기록하는 명령과 재시도
방법을 안내합니다.

## Orca 세션 시작

두 호스트 모두 `Bash`와 `EnterWorktree`의 `PreToolUse` 훅인 `scripts/orca_placement_hook.py`를 실행합니다. 거부할
이유가 없는 명령, 이 단어들을 언급만 하는 텍스트, 잘못된 형식의 입력, 명령이 없는 입력에는 아무것도 출력하지
않습니다. 훅은 `$(...)`나 백틱 명령 치환의 안쪽도 검사하고, here-document 본문에서는 그런 치환만 검사합니다.
Codex에서는 `/hooks`에서 이 훅을 신뢰해야 합니다.

- **최상위 worktree.** `--no-parent`가 있는 `orca worktree create`나 `--worktree new-top-level`이 있는
  `orca orchestration worker-start`는 `instructions/cross-repository.md`의 "Session placement"에 따라 대신 사용할
  부모를 알려 주며 거부합니다. workspace가 없는 저장소이거나 사용자가 명시적으로 요청한 경우에는
  `orca worktree set --no-parent`로 기존 worktree를 최상위로 옮길 수 있습니다. 이 규칙을 둔 이유는 2026-11-06에
  조정 세션이 티켓 두 개를 위해 티켓 참조 없이 `--no-parent`로 worktree 세 개를 만들어, `orca reference find`가
  하나도 찾지 못했고 이후 세션이 그룹에 참여할 수 없었기 때문입니다.
- **다른 저장소의 부모.** `orca worktree create`, `--worktree new-child`로 worktree를 만드는 `worker-start`,
  `orca worktree set --parent-worktree`는 부모가 worktree와 다른 저장소에 속하면 거부합니다. 각 worktree는 자기
  저장소의 workspace 아래에 두고, 한 티켓의 worktree는 참조, 이름, Run으로 묶기 때문입니다
  (`instructions/orca-groups.md`). 훅은 `id:<repoId>`와 `id:<repoId>::<path>` 선택자에서는 Orca 저장소 ID를,
  `path:` 선택자에서는 Git 디렉터리를 비교합니다. `active`는 현재 worktree이며, 그 저장소 ID는
  `orca worktree current`에서 한 번 읽습니다. 이름이나 브랜치 선택자, 확인할 수 없는 저장소, 읽을 수 없는 Orca는
  명령을 허용합니다. 사용자가 티켓을 위해 정한 Orca 폴더 workspace인 `folder:<id>` 부모는 어느 저장소에도 속하지
  않으므로 허용합니다.
- **작업이 남은 완료.** `orca worktree set --workspace-status completed`는 대상 worktree, 즉 현재 worktree나
  `--worktree` 선택자가 `id:<repoId>::<path>`나 `path:`로 가리키는 worktree에 커밋하지 않은 변경이나 업스트림에 없는
  커밋이 있으면 거부하며, 거부 사유에 남은 것을 나열합니다. 세션은 코멘트를 쓰지 않으므로 거부 사유가 코멘트를 요구하지
  않습니다. 깨끗한 worktree, 다른 상태, 확인할 수 없는 대상은 허용합니다.
- **호스트가 만드는 worktree.** Orca 터미널에서 `path` 없는 `EnterWorktree`는 훅이 기록하지 않는 worktree를 만들므로,
  대신 쓸 `git worktree add` 명령을 알려 주며 거부합니다. 기존 `path`로 들어가는 호출과 Orca 밖의 호출은 허용합니다.
- **세션을 위한 workspace만 허용.** `orca worktree create`는 Orca workspace가 필요하다는 근거가 없으면 거부합니다.
  `--agent`도, 나중 단계에서 에이전트 세션이 그곳에서 시작됨을 뜻하는 `HEI5ENBUG_WORKSPACE_FOR=session` 접두어도, 사용자가
  workspace를 요청했음을 뜻하는 `HEI5ENBUG_WORKSPACE_FOR=user` 접두어도 없고, 다른 호스트(`--host`, `--environment`, `--on`,
  `--pairing-code`, `--host` 없는 `--project`)도 아닌 경우입니다. 거부 사유에는 `path:` 또는 `id:<repoId>::<path>` 저장소
  선택자, 이름, 브랜치, 기준으로 만든 같은 일을 하는 `git worktree add` 명령과 필요를 보이는 방법이 들어 있습니다. 필요를
  보이는 명령은 처음부터 통과합니다. `--retry-request`나 `--retry-launch`를 쓴 재시도도 통과합니다. `instructions/`의
  모든 생성 명령은 `--agent`나 접두어를 갖고 있으며 `tests/test_orca_placement_hook.py`가 이를 검사합니다. 2026-12-16에 자식
  workspace 여섯 개 중 네 개가 한 번도 쓰지 않은 셸만 가지고 있었고, 조정 세션이 자신이나 네이티브 서브에이전트가 편집할
  worktree를 위해 만든 것이었기 때문에 생겼습니다.
- **만들기 전에 다시 쓰기.** 같은 훅이 부르는 `scripts/orca_reuse_guard.py`는 이 컴퓨터에서 실행하는 `orca worktree create`의
  `--name`이 같은 저장소에 있는 연결 worktree의 브랜치, 표시 이름, 폴더 이름과 같으면 거부하고, 다시 쓸 worktree의 id를
  알려 줍니다. 에이전트를 시작하지 않는 `orca terminal create`도, 같은 worktree에 이 세션이 기록한 셸이 열려 있고 사용자
  보관 표시가 없으며 빈 프롬프트에서 쉬고 있으면 거부하고 그 셸을 알려 줍니다. 다른 호스트로 보내는 명령은 검사하지 않고,
  읽기에 실패하면 명령을 허용합니다. `tests/test_orca_reuse_guard.py`가 둘 다 검사합니다.
- **기록할 수 있는 생성 형태.** Orca 터미널에서 `--detach` 유무와 관계없이 `git worktree add`나 `orca worktree create`를
  실행하는 명령은, 훅과 `scripts/orca_cleanup_state.py`의 기록기가 함께 쓰는 `scripts/worktree_creation_form.py`의
  정의대로 리터럴 값만 쓴 단순 명령 하나가 아니면 거부합니다. `cd`, `&&`, `;`, 파이프, 리디렉션, 변수, 치환이 없어야 하고
  `orca worktree create`는 `--json`도 있어야 합니다. `git worktree add`는 `-C`, `-b`, `-B`, `--detach`, `--track`,
  `--no-track`, `-q`, `-f`, `--lock`, `--reason`, `--checkout`, `--no-checkout`, `--guess-remote`, `--relative-paths`를 쓸 수
  있고 다른 옵션은 거부합니다. 대상 경로는 빈 폴더로도 존재하면 안 됩니다. 기록기가 명령이 그것을 만들었다고 보일 수
  없기 때문입니다. 기록기는 명령 전에 없던 브랜치만 만들어진 것으로 기록하므로, 기존 브랜치를 되돌리는 `-B`는 정리가 그
  브랜치를 지우지 않게 합니다. `instructions/session-cleanup.md`가 설명하는 임시 확인용 `git worktree add --detach`도 같은
  형태를 따릅니다. 디스패처는 `worktree`라는 단어가 든 명령마다 이 검사를 실행합니다. Orca 터미널 밖의 명령은 영향을
  받지 않습니다. Codex에서는 같은 훅이 `hooks/hooks.json`에서 실행되며, Codex는 셸 명령에 그 `^Bash$` 그룹을 매칭합니다.
- **주 클론 이름.** `orca worktree set --display-name`은 `--worktree` 선택자가 가리키는 worktree가 모두
  `orca worktree list`에서 저장소의 주 클론일 때, 이름이 비어 있거나 정확히 `<repository folder> · <current branch>`가
  아니면 거부합니다. `active`와 `current`는 `orca worktree current`로 읽습니다. 폴더는 클론 경로의 마지막 구성 요소이고
  브랜치는 레코드가 보여 주는 브랜치입니다. 거부 사유는 허용되는 이름과, 세션에 이름을 붙이는 `orca terminal rename`을
  알려 줍니다. 주 클론 여러 개를 가리키는 선택자는 이름이 그 모두에 맞을 때만 허용합니다. 브랜치가 없는 클론에는 빈 이름만
  허용합니다. 목록에 없는 대상과 Orca를 읽을 수 없는 경우는 허용합니다. 2026-11-06에 한 세션이 저장소의 주 클론에 티켓
  이름을 고정했고 그때도 글로 된 규칙은 이미 이를 금지하고 있었으며, 2026-11-26에 서로 다른 저장소의 작업 공간이 같은
  브랜치에서 구별되지 않았기 때문에 생겼습니다.
- **세션의 모델.** 같은 네 가지 시작은 모델을 적지 않았거나, 사용자가 승인하지 않은 `claude-fable-5-2`, `fable`,
  `gpt-6.3-astra`를 적으면 거부합니다. 승인 기준은 아래의 "예약 CLI 모델"과 같습니다. 거부 사유는
  `instructions/cross-repository.md`의 "Session placement"가 정한 역할별 모델과 effort, 그리고 그것을 전달하는
  플래그를 알려 줍니다. Orca 명령 세 가지와 `claude` 명령 안에서는 `--model`과 `--effort`, `codex` 명령 안에서는 `-m`과
  `-c model_reasoning_effort="<level>"`입니다. 훅은 두 호스트의 기록에서 도구 결과, 압축 요약, 주입된 맥락을
  건너뜁니다. 메모리와 배치 거부가
  함께 해당하면 그쪽이 우선합니다. 사용자가 직접 입력하거나 Orca 창에서 만드는 시작은 도구 호출이 아니므로 훅이 보지
  못합니다. 플러그인의 역할 실행기와 플러그인 에이전트는 세션 시작이 아니며 고정된 모델을 유지합니다. 2026-11-17에 한
  세션이 모델 없이 이슈를 새 Claude Code 세션에 넘겼고 호스트가 그 세션을 `claude-fable-5-2`로 시작했기 때문에
  생겼습니다.
- **메모리 부족.** 훅은 Orca 에이전트 세션을 시작할 대상의 가용 메모리를 `session_memory_min_mb` 옵션과 비교한다.
  기본값은 2048 MB다. 대상은 `--agent`가 있는 `orca worktree create`, `orca orchestration worker-start`,
  `orca agent launch`, `claude`나 `codex`를 실행하는 `orca terminal create` 또는 `terminal send`이며 명령 치환도
  포함한다. 시작 명령에 `--help`나 `-h`가 있으면 세션을 시작하지 않으므로 메모리와 모델을 모두 검사하지 않는다.
  둘 이상이 적용되면 배치 거부가 우선한다. 로컬 가용 메모리는 macOS에서 memory-pressure의 여유 비율에 물리
  메모리를 곱하고 Linux에서 `MemAvailable`을 읽는다. 로컬 측정값을 읽지 못하면 시작을 허용한다. 로컬 메모리가
  부족하면 페어링 환경을 확인해 여유가 있는 환경을 메모리가 많은 순서로 알려 주고 묻지 않고 시작하라고 지시한다.
  `worker-start`에는 `--on "<name>"`을, 다른 명령에는 `--environment "<name>"`을 쓴다. 여유를 확인한 환경이 없으면
  막힌 작업을 알리고 메모리를 반복 조회하지 않고 독립적인 작업을 계속한다. 페어링 대상은 로컬 대신 해당 환경의 가용 메모리를 검사하며,
  읽은 값이 기준 미만일 때만 환경과 양을 알려 주고 거부한다. 대상을 찾거나 읽을 수 없으면 허용하고, SSH 대상은
  메모리 검사 없이 허용한다. 페어링 대상은 병렬로 읽고 완료된 결과를 보존하며 훅 기한 0.5초 전에 기다리기를 멈춘다.
  옵션을 `0`, `off`, `false`, `no`로 설정하면 규칙이 꺼지고 잘못된 값이면 2048을 사용한다. Codex에서는
  `HEI5ENBUG_SESSION_MEMORY_MIN_MB`를 설정한다.

## Orca 터미널 입력

Bash 디스패처는 `orca terminal send`를 실행하기 전에 `scripts/orca_send_guard.py`로 다음 조건을 확인합니다.

| 대상과 입력 내용 | 판단 |
|---|---|
| `--on`을 지정한 터미널 명령 | 입력을 거부하고 페어링된 서버에 메일을 보내는 명령을 안내합니다. |
| 에이전트 터미널에 일반 텍스트 입력. Orca 깨우기 알림도 포함됩니다. | 전송을 거부하고 대상 핸들이 들어간 큐 명령을 안내합니다. |
| 에이전트 터미널에 호스트 명령 입력 | 화면을 한 번 읽습니다. 대화상자가 열려 있거나 입력창에 사용자가 입력한 글이 있거나 화면 조회 결과의 `draft`가 비어 있지 않으면 전송을 거부합니다. 현재 Claude Code 작성창 기록과 화면이 모두 빈 입력인데 Orca가 draft를 보고하면, 거부 사유에서 둘이 어긋난다고 알려 줍니다. 입력창이 비어 있거나 호스트의 자리표시 문구만 있으면 허용합니다. 로컬 Claude Code 터미널에서는 작성창의 글이나 그와 같은 Orca draft를 다음 조건을 모두 만족할 때만 허용합니다. 프로세스 시작 뒤에 쓴 작성창 기록에 입력한 글이 없고, 그 글의 해시가 표시된 제안으로 기록되어 있고, 화면과 기록을 한 번 더 읽어도 같아야 합니다. mod는 Tab으로 받아들인 제안과 직접 입력을 입력한 글로 기록합니다. 호스트가 보내지 않은 기록 갱신은 알아낼 수 없고, 마지막 확인과 터미널이 명령을 받는 사이에 입력이 바뀔 수 있습니다. 플러그인 갱신은 이 허용에 기대지 않습니다. 제안과 입력한 글은 확인 문자 하나로 구분하고, 기록이 사용자의 보관 글을 배제하면 입력한 글을 Ctrl+S로 보관해 둡니다. Claude Code는 명령을 제출할 때 그 글을 돌려줍니다. `orca_send_guard.py classify --terminal <handle>`은 입력하지 않고 같은 판정(`empty`, `suggestion`, `text`, `unknown`)을 출력합니다. |
| 셸, 에이전트 식별 정보 없음, 대상 조회 실패 또는 시간 초과, 호스트 명령의 화면 조회 실패 또는 시간 초과 | 전송을 허용합니다. |
| 셸 치환으로 만든 것으로 확인된 본문 | 안전한 전송을 막지 않도록 치환 결과를 읽지 않고 허용합니다. |

호스트 명령은 한 줄입니다. `/` 다음에 영문자, 숫자, 하이픈, 콜론으로 이루어진 이름이 오고, 그 뒤에 공백이 오거나 줄이 끝납니다.
`/tmp/work/demo.txt` 같은 경로는 일반 텍스트입니다. 에이전트끼리 메시지를 주고받는 방법은
[다른 세션에 메시지 보내기](../instructions/cross-repository.ko.md#다른-세션에-메시지-보내기)를 참고하세요.

터미널과 제목을 문자열 그대로 지정한 Orca 전송에서 보류 응답을 받으면 상태 훅이 수신 터미널의 화면을 읽습니다.
Claude Code 수신 세션은 자체 메일함 감시 훅이 깨우도록 둡니다. 로컬 Codex 스레드가 유휴 상태임을 확인하면 화면을
다시 확인한 뒤, 발신 세션과 수신 터미널 조합마다 메일함 확인 안내를 한 번 대기열에 넣을 수 있습니다.
두 호스트에서 훅은 터미널, 제목, 관찰한 보류 상태를 알립니다. 전달 여부는 보장하지 않습니다.

### 작업자 할당의 SQL 구조 추가

작업자 할당에 `SQL additions:`가 있으면 역할 실행기가 허용된 테이블과 열을 쓰기 훅에 넘깁니다. Claude Code는
`Write`와 `Edit`의 입력으로 `file_path`와 수정 내용을 제공하고, Codex는 `apply_patch`의 `tool_input.command`에
패치 내용을 제공합니다. 같은 검사는 Bash 명령에서 SQL 파일로 직접 리디렉션하는 SQL도 확인합니다. 지정된 범위 밖의
추가는 차단하며 조정자에게 알릴 수 있도록 이름을 표시합니다. 기계가 읽을 수 있는 범위가 없는 할당에는
[구조 재사용 확인](../instructions/implementation-execution.ko.md#구조-재사용-확인)을 적용합니다.

## Orca 상태

작업 공간과 터미널을 관리할 때 훅 `scripts/orca_status_hook.py`는 작업 공간 이름을 설정하고, 탭 제목을 추적하며,
세션이 만든 완료된 자식 worktree를 삭제합니다. 보드 상태, worktree 코멘트, 읽지 않음 플래그는 사용자가 관리합니다.
세션이 질문하면 Orca가 사용자에게
알립니다. 훅은 `ORCA_TERMINAL_HANDLE`이 설정된 경우에만
실행되고, 서브에이전트나 지정된 작업자에서는 실행되지 않으며, Orca, Git, 기록을 읽지 못하면 그 이벤트를 통과시킵니다.
Claude Code 기록과 Codex rollout을 읽으며, `hooks/hooks.json`이 두 호스트에 이 훅을 제공합니다. Codex rollout은 도구 호출마다
`function_call`이나 `custom_tool_call`로 기록하고 그 스크립트나 인자 텍스트에 명령이 들어 있으므로, 거기서는 `git commit`,
`git checkout`, `git switch`, `git branch`를 텍스트로 찾고 모든 호출을 도구 사용으로 세며, `orca terminal rename`은 호출의
`cmd` 문자열이 그 명령일 때만 셉니다. 따라서 `rg "orca terminal rename" instructions`처럼 이 문구를 언급하기만 하는 명령은
세지 않습니다.
`# AGENTS.md instructions`와 `<environment_context>` 같은 rollout의 주입 컨텍스트는 프롬프트가 아닙니다. 두 호스트 모두
기록 경로를 `transcript_path`로 넘기며, Codex 훅 문서는 그 형식이 안정된 인터페이스가 아니라고 하므로 읽기에 실패하면
멈춤을 통과시킵니다.

훅은 `PostToolUse`에서 Bash 명령 `orca terminal rename`이 현재 터미널을 대상으로 하는지 확인합니다.
터미널은 `"$ORCA_TERMINAL_HANDLE"`이나 그 값으로 지정해야 합니다. `--title`이나 `--title=`에 적은 제목 중
현재 터미널의 성공 JSON 응답으로 확인된 마지막 제목을 저장합니다. 실패한 명령이나 다른 터미널의 응답,
달러 기호나 백틱이 들어간 제목은 무시하고 이전 제목을 유지합니다. 저장된 제목이 있으면 `UserPromptSubmit`마다 한 줄로
그 제목을 보여 줍니다. 다른 티켓, PR, 저장소, 문서나 목표로 넘어가면 시작 전에 제목을 바꾸고, 같은 작업의 후속 요청이나
수정, 검토, 병합, 질문이라면 유지하도록 안내합니다. 사용자가 직접 정한 제목도 유지합니다. 저장된 제목이 없으면
안내하지 않습니다. 상태는 `$XDG_STATE_HOME/hei5enbug-agent-setup/orca-status/<session id>.json`에 저장합니다.

훅은 작업이 이어지는 동안 끝난 Orca 워크스페이스와 Git 전용 항목을 확인합니다. Bash 명령의
`PostToolUse`마다 도구 입력에서 `orca worktree create`와
`orca orchestration worker-start --worktree new-child`가 만드는 worktree, 그리고 `worker-start`와
`orca terminal create --command claude`가 이름이 있는 worktree에 시작하는 에이전트 세션을 상태 파일에 기록하며, 변수가 든
저장소나 worktree 선택자는 버립니다. 만든 worktree는 `orca worktree list`가 보여 주는 이름 붙은 저장소의 주 클론이 아닌
worktree 중 `lineage.createdAt`이 그 명령이 실행된 시간 안에 있고 세션의 앞선 명령이 차지하지 않은 하나입니다. 실행 시간은
Claude Code `PostToolUse` 입력의 `duration_ms`이고, 시간을 보고하지 않는 Codex에서는 이벤트 앞 120초입니다. 개수가 하나가
아니면 아무것도 기록하지도 삭제하지도 않습니다. 두 호스트 모두 같은 도구 호출 ID를 공유하는 Bash 실행 전후 훅 이벤트를
제공합니다. Bash 디스패처는 리터럴로 적힌 Git worktree 또는 브랜치 생성을 실행 전에 스냅샷으로 남깁니다. 상태 훅은 실행 후
성공 결과를 그 스냅샷과 맞춰 보고 새 Git 기록을 확인합니다. Orca 터미널에서 어떤 명령이 실행될지는 여전히 배치 검사가 정합니다.

`Stop`에서 훅은 저장소나 티켓 그룹의 유휴 워크스페이스를 확인합니다. 병합, 푸시, 리베이스, cherry-pick, pull을 실행하면
새로 기록한 Git 전용 항목이 확인 대상이 됩니다. 목표를 마쳤다고 보고한 터미널 자식은 `orca_session_exit.py`가 종료를
확인하고 시작한 세션의 생성 기록을 찾은 뒤 같은 확인을 요청할 수 있습니다. 분리된 실행은 worktree 밖에서 시작합니다.
Git이나 Orca CLI가 멈춰도 `HEI5ENBUG_CLEANUP_RUN_SECONDS`(120초) 뒤에 자신과 하위 프로세스를 끝냅니다. 남긴 항목이 있는
동안에는 분리된 재확인 프로세스 하나가 기다리며 항목마다 최대 30분에 한 번 다시 시도합니다. 새로 대상이 되거나 재확인
시각이 된 항목이 없는 턴은 Git 명령을 실행하지 않습니다.

훅은 위의 기록할 수 있는 형태로 단독 실행한 `orca terminal create`나 `orca worktree create`의 성공 JSON 출력으로 터미널
소유권을 확인합니다. 터미널 핸들, PTY, worktree, 세션 ID가 든 기록을 최대 50개 보관합니다. worktree를 만들었을 때는 직후
해당 worktree를 조회해 터미널이 하나만 나오면 기록합니다. 터미널 목록은 `hostScope.omittedHostIds`에 worktree를 가진
호스트가 없으면, Orca가 다른 어떤 호스트를 뺐더라도(페어링 서버가 있는 머신처럼) 완전한 것으로 봅니다. 목록이 소유
호스트를 이름으로 들거나, 다른 환경으로 라우팅하는데 기록에 소유 호스트가 없으면 읽을 수 없는 것으로 보고 터미널을 열어
둡니다. `close-first`, `close-terminal`, `keep-terminal`은 멈춘 검사를 표준 오류에 한 줄로 출력하고 1로 끝납니다. 재시도하거나 진행 중인 요청에 합류하거나 이전 결과를 받으면 기록하지 않습니다.
턴이 끝나면 주 클론을 포함해 worktree 전반의 기록된 셸을 확인합니다. PTY가 일치하고 다른 프로세스가 실행되지 않으며
프롬프트가 유휴 상태인지 검사하고, 사용자를 위해 남긴 터미널은 열어 둡니다. 프롬프트를 검사하기 전에 화면에서
줄바꿈된 줄을 잇습니다. 명령 출력을 읽고 즉시 닫을 때도 같은 검사를 합니다.

`scripts/orca_terminal_cleanup.py`의 한 번도 쓰지 않은 셸 검사는 전체 출력에 프롬프트만 있고, 마지막에 읽은 화면에
입력이 비어 있는 프롬프트 하나만 있는지 확인합니다. Powerline과 Nerd Font의 U+E0A0부터 U+E0D7까지 구분 기호는
프롬프트 끝에 올 수 있고 구간 사이에 반복될 수 있습니다. 구분 기호로 끝나는 줄에 일반 프롬프트 기호가 먼저 나오거나
줄 안에 두 칸 이상의 공백 또는 탭이 있으면 입력이 비어 있는지 판단할 수 없습니다. 그런 줄이나 이전 명령, 초안,
프로세스가 있거나 읽기에 실패하면 터미널을 열어 둡니다. 입력한 글이 구분 기호로 끝나면 초안이나 이전 명령으로
드러나지 않는 한 프롬프트처럼 보일 수 있습니다. Orca 터미널 밖에서 작업할 때 첫 터미널을 닫으려면 새로 만든 소유권
기록이 있고, 원래 호스트와 PTY가 일치하며, 새 worktree에 터미널이 하나뿐이어야 합니다.

실행은 [정리 계약](../../instructions/orca-worktree-status.ko.md#작업이-끝날-때의-정리)을 따릅니다.
`scripts/git_content_check.py`로 저장소마다 각 원격을 한 번만 가져오고, 가져온 PR 대상 브랜치나 원격 기본 브랜치에 병합된
내용이 있는지 확인합니다. `origin`과 `upstream`의 URL이 서로 다른 저장소를 가리키는 포크 클론에서는 원격이 `upstream`이고,
PR은 포크 소유자와 브랜치 이름으로 `upstream`에서 찾습니다. 포크의 기본 브랜치에만 있는 작업은 내용 검사에서 실패하고,
`upstream`을 읽을 수 없으면 그 항목은 남습니다. 푸시 검사는 여전히 브랜치 자신의 추적 브랜치를 씁니다. 푸시했지만 병합되지 않은 작업이 남은 브랜치는 남깁니다. 업스트림이 사라졌어도 병합된 내용이
있으면 대상이 될 수 있습니다. 셸을 닫기 전에 워크스페이스의 에이전트, 모든 Dispatch, 남은 터미널을 확인합니다. worktree에
남아도 되는 무시된 경로는 `__pycache__`, `.pytest_cache`, `node_modules`, `build`, `dist`, `.gradle`, `*.tsbuildinfo`뿐입니다.
대상 셸을 닫은 뒤 프로세스와 리스너를 확인하고, 체크아웃과 내용이 그대로인지 다시 확인합니다. 로컬 브랜치를 쓰는
worktree가 없는지 확인한 뒤, 검증한 커밋을 기대값으로 삼아 그 ref를 지웁니다. 내용 검사 뒤 움직인 브랜치는 남깁니다.
ref를 지운 뒤 해당 로컬 브랜치 설정도 지웁니다.

실행은 삭제한 항목은 작업을 담은 기준 브랜치나 커밋과 함께, 남긴 항목은 그 이유와 함께 상태 파일 옆의
`<session id>.cleanup.json`에 기록합니다. 실패했거나 읽지 못한 검사가 있으면 항목을 남깁니다. 실행 뒤 첫 훅 이벤트에서
사용자에게 `systemMessage`를 돌려주고, 다음 `UserPromptSubmit`이 같은 내용을 세션 컨텍스트에 한 번 더합니다.

이름 검사는 세션의 첫 프롬프트, 세션의 `orca worktree create` 직후, 그리고 `git checkout`, `git switch`,
`git commit`, `git branch`를 실행한 턴이 끝날 때 실행합니다. 이름에는 등록된 저장소 폴더와 작업 공간 브랜치를 씁니다.
자식 worktree 브랜치에 티켓 키가 있으면 티켓 키를 씁니다. 자동 이름, worktree 폴더나 브랜치 전체나 마지막 구간과
같은 고정 이름, 이전 브랜치가 붙은 이름을 바꿉니다. 고정 이름을 비교할 때는 대소문자를 구분하지 않고 브랜치의 슬래시는 하이픈으로 봅니다.
이미 붙은 티켓 키, 그 밖에 사용자가 붙인 이름, 브랜치가 없거나 다른 에이전트 터미널이 있는 작업 공간의 이름은 유지합니다.

훅은 마지막으로 확인한 작업 공간과 브랜치를 기록합니다. 다음 프롬프트에서는 이름을 확인하려고 Orca를 읽지 않습니다.
이름 검사를 하는 Stop에서 로컬 Git으로 브랜치가 그대로임을 확인할 수 있으면 Orca를 부르지 않습니다. 그렇지 않으면 현재
작업 공간을 한 번 읽습니다. 이벤트마다
이름 검사와 변경에 쓰는 Orca 호출의 제한 시간은 모두 합해 3초입니다. 읽기에 실패하면 이름을 유지합니다. 쓰기에 실패하면
`orca worktree set --worktree id:<id> --display-name "<name>" --json`을 셸 명령 하나로 안전하게 표현할 수 있을 때
정확한 명령을 알려 줍니다. 검사와 쓰기에는 모델을 호출하지 않습니다.

Stop에서는 도구를 처음 실행한 턴이 끝났을 때 저장된 제목이 없고 기록에도 이름 변경이 없다면 탭 제목을 한 번 알려 줍니다.
도구를 실행하지 않은 턴에는 알리지 않습니다. 같은 Stop에서 이름을 쓰지 못하면 알림 하나에 두 명령을 담습니다. 이 검사에서
모델에 전달되는 출력은 탭 제목 컨텍스트 한 줄과 알림입니다.

## 최종 보고 검토

`hooks/claude-hooks.json`만 등록하는 `Stop` 훅인 `scripts/final_report_hook.py`는 변경 뒤에 나가는 최종 보고를
`instructions/shared-text.md`가 최종 보고에 요구하는 텍스트 점검이 확인하지 않았을 때 턴을 한 번 이어 가게 합니다. 이유는
`hookSpecificOutput.additionalContext`로 돌려주며, Claude Code는 이를 훅 오류가 아니라 `Stop hook feedback`으로
표시합니다. 각 이유는 한 턴에 한 번까지만 보냅니다. `stop_hook_active`가 true인 멈춤을 모두 건너뛰는 대신, 세션
기록의 현재 턴에서 자신이 앞서 보낸 피드백을 찾습니다. 그래서 이 훅이나 다른 훅이 이어 간 멈춤도 검사하고, 요청한 검토
뒤에 보낸 보고도 검토한 초안과 비교합니다. 아래 조건이 모두 맞을 때만 턴을 이어 가게 합니다.

- 이벤트가 주 세션의 것입니다. `agent_id`가 없고, `HEI5ENBUG_ASSIGNED_ROLE`과 `HEI5ENBUG_PARENT_SESSION`이 모두
  설정되지 않았습니다.
- 현재 턴이 같은 이유를 아직 받지 않았습니다.
- `background_tasks`가 없거나 비어 있습니다. 작업이 아직 돌고 있으면 그 답은 최종 보고가 아니기 때문입니다.
- 마지막 실제 사용자 프롬프트부터 끝까지의 현재 턴이 파일을 바꿨습니다. `Edit`, `Write`, `MultiEdit`,
  `NotebookEdit` 호출, Bash `git commit`, 또는 heredoc 본문을 뺀 Bash 명령이 `>`, `>>`, `>|`, `&>`, `tee`,
  `sed -i`, `perl -i`로 파일을 쓰는 경우가 그렇습니다. 이런 쓰기는 `$`, `~`, `&`로 시작하지 않고 `/dev/`, `/tmp/`,
  `/private/`, `/var/folders/` 아래가 아닌 글자 그대로의 경로일 때만 셉니다. 또 Bash 명령이 `env` 등 래퍼 뒤에 오는 경우를
  포함해 `python`, `python3`, `python3.N`, `node`, `ruby`, `perl`을 실행하면서 코드를 stdin의 heredoc이나 `-c`, `-e`로
  받고, 그 코드(heredoc 본문 포함)에 `write_text(`, `write_bytes(`, `.write(`(`stdout`, `stderr`에 대한 것은 제외),
  쓰기 모드(`w`, `a`, `x`)의 `open(`, `json.dump(`, `shutil.copy`, `shutil.move`, `os.replace(`, `os.rename(`,
  `writeFileSync(`, `appendFileSync(`, `File.write(` 같은 쓰기 호출이 있으면 셉니다. 훅은 그런 스크립트가 쓰는 경로를
  해석하지 않습니다. 위임한 작업도 셉니다. 위임된 실행의 편집은 주 세션 기록에 남지 않기 때문입니다. `subagent_type`을
  대소문자 구분 없이 봤을 때 `scout`, `review`, `explore`, `plan`, `guide`, `statusline` 중 어느 것도 포함하지 않거나
  `subagent_type`이 없는 `Agent`·`Task` 호출(기본 에이전트는 쓸 수 있기 때문)과, `role_runner.py`를 파일 이름 기준으로
  (`python3` 뒤에 붙은 경우도 포함해) 실행하면서 첫 위치 인자가 `worker`, `implementation`, `designer`, `language`,
  `writer`, `agent`인 Bash 명령이 그렇습니다.
- 그 턴이 `text_review.py review --kind final-report`와 `text_review.py check --kind final-report`를 하나도 실행하지
  않았고(`python3` 뒤에 붙은 실행도 셉니다), 그 턴의 Bash 결과 중 `"stage": "review"`, `"kind": "final-report"`,
  `final_report_sha256` 해시를 가진 검토 결과가 하나도 없습니다. 그래서 셸 변수로 실행한 검토도 센 뒤 그 해시를 씁니다.
  그 턴이 쓴 문서처럼 다른 종류의 글을 검토한 것과 `"stage": "review"`가 없는 해시는 치지 않습니다.
- `last_assistant_message`가 보고입니다. 앞뒤 공백을 뺀 길이가 400자 이상이고, 비어 있지 않은 마지막 줄이 `?`나
  `？`로 끝나지 않습니다.

이유는 네 문장 이내이며, 이 턴이 파일을 바꿨고 어떤 텍스트 검토도 확인하지 않은 최종 보고로 끝난다고 말하고, 플러그인의
`instructions/shared-text.md`의 "Independent text review" 절과 `text_review.py check --kind final-report <file>`
명령을 알리며, 그 지적을 고치라고 요청하고, 이 턴이 다른 사람을 위해 쓴 나머지 모든 글도 그 절이 말하는 대로 각자의
`--kind`로 검토하라고 요청한 뒤, 보고를 다시 보내라고 요청합니다. 최종 보고에는 검토자 단계가 없으므로, 훅은 `review`
실행도 여전히 받아들이지만 더는 그 실행을 요청하지 않습니다. 훅은 기록을 한 번만 스트리밍으로 읽고 하위 프로세스를
시작하지 않습니다. 기록이 없거나 읽기나 파싱에 실패하거나 입력 형식이 잘못되면 멈춤을 통과시키고, 통과할 때는 아무것도
출력하지 않습니다. 이슈 #69의 평가 실행에서 에이전트가 텍스트 규칙을 읽지도 검토를 실행하지도 않고 최종 보고를 보냈고,
다른 실행에서는 Bash heredoc으로 문서를 쓴 뒤 검토 없이 보고를 보냈기 때문에 이 훅이 있습니다.

훅은 턴이 파일을 바꿨고, 통과한 `text_review.py check --kind final-report`나 `review --kind final-report`가 `final_report_sha256`을 냈는데
보낸 보고의 SHA-256이 그 값과 다를 때도 턴을 이어 가게 하며, 보고의 길이는 상관없고 비어 있지 않은 마지막 줄이 `?`나 `？`로 끝나는
메시지만 제외합니다. 양쪽 모두 줄바꿈 방식, 줄 끝 공백, 반복된 빈 줄, 앞뒤 빈 줄의 차이는
무시합니다. 이유는 보고가 마지막으로 통과한 검토가 확인한 초안과 다르다고 말하고, 그 글을 그대로 보내거나 바뀐 보고에
`check --kind final-report`를 다시 실행하라고 요청합니다. 검토가 해시를 낸 적이 없는 턴은 이 규칙으로 이어 가게 하지 않습니다. 이슈 #69의 다른 평가 실행에서
에이전트가 검토를 통과한 뒤 최종 보고에 줄을 더해 보냈고, 채점자가 그 줄에서 문제를 찾았기 때문에 이 규칙이 있습니다.
인터프리터 스크립트 감지와 길이에 상관없는 불일치 규칙은 이슈 #69의 이후 평가 실행 둘 때문에 있습니다. 한 실행은
`python3` heredoc 스크립트로만 파일을 고친 뒤 검토 없이 711자 보고를 보냈고, 다른 실행은 통과한 초안과 다른 296자 보고를
보냈습니다.

최종 보고 검사에서 `--reuse-candidate`로 기존 저장 후보를 넘기면 훅은 그 턴이 끝날 때까지 목록을 유지합니다.
이후 검사에서 그 인자를 빼더라도 보고에 빠진 이유를 요청합니다.

## 요청 한도와 병렬 한도

요청 예산 훅과 역할 실행기는 위임 실행을 세고, 사용자가 고른 병렬 한도가 있으면 그것을 지킨다. 실행 한도와 재시도
한도의 개수는 프롬프트를 받은 세션의 승인 상태 파일에 있다. 에이전트 시작, 역할 실행기 실행,
`HEI5ENBUG_PARENT_SESSION`으로 연결된 역할 실행기 자식의 시작이 이 개수를 함께 쓴다. 프롬프트와 주 세션의 `Stop`
이벤트가 개수를 되돌린다. 자동 연속은 `Stop`에서 개수를 새로 받고, 사용자의 병렬 선택은 유지한다. 그 요청의 실행이
아직 백그라운드에서 돌고 있으면 `Stop`은 개수를 유지하고, 다음 턴을 여는 완료 알림도 유지하므로 그 사이의 재시도도 센다. Codex에서는
`/hooks`에서 훅을 신뢰한다.

- **한도.** `request_run_cap`은 위임 실행, 즉 플러그인 에이전트 시작과 역할 실행기 자식 실행을 제한하고, `request_retry_cap`은 재시도,
  즉 오류나 0이 아닌 종료 뒤 같은 에이전트 유형의 시작이나 같은 역할의 역할 실행기 실행을 제한한다. 한도를 넘는 시작은 `Request cap
  reached`로 시작하는 메시지와 함께 거부된다. 메시지는 한도와 개수를 밝히고, 실행 중인 작업은 끝나도 되며, 세션은 그 요청을 끝낸 일과 남은
  일과 함께 중단된 것으로 보고하고 끝난 것으로 보고하면 안 된다고 말한다. 실행 한도 10은 열 번째 실행을 허용하고 열한 번째를 거부한다. 동시에
  온 두 시작은 차례로 받는다. 기본값 실행 40, 재시도 5는 `config/request-distribution.json`에서 나온다. 2026-11-22 이전 30일의
  분포로, 요청 1,967개 중 304개가 위임 실행을 가졌고 한 요청의 최대는 실행 39, 재시도 4였다. 그래서 실행 한도는 39 위의 가장 작은 10의
  배수이고 재시도 한도는 4에 1을 더한 값이다. 이 기록은 개수만 담고 세션 내용은 담지 않는다. `0`, `off`, `false`, `no`는 한도를 끈다.
  위임 실행이 없는 기록이면 두 한도를 `0`으로 출하한다.
- **메모리 권장값.** 사용자 프롬프트마다 가용 메모리를 실행 하나의 추정 MiB로 나눈 값을 내림해 알리며, 최소 1이다.
  프롬프트의 작업 폴더나 그 Git 최상위 폴더에 Gradle 또는 Maven 빌드 파일이 있으면 추정값은 1536 MiB, 없으면 512
  MiB다. 추정값은 `config/parallel-limit.json`의 `run_memory_mib`와 `jvm_run_memory_mib`로 정하며, 없거나 잘못된
  값이면 출하값을 쓴다. 가용 메모리를 알 수 없으면 권장값은 6이다. macOS에서 메모리 압력이 warning이면 권장값을
  절반으로 줄이고(최소 1), critical이거나 가용 메모리가 10퍼센트 미만이면 1이다. 프롬프트는 참고용으로 CPU 용량,
  부하 평균, 호스트 한도도 알린다.
- **병렬 선택.** 기본적으로 플러그인은 실행 한도와 재시도 한도 안에서 모든 병렬 시작을 허용한다. 계획한 최대 동시
  실행 수가 메모리 권장값을 넘고 사용자가 아직 고르지 않았으면, 주 세션은 첫 병렬 시작 전에 한 번 묻는다. 사용자가
  숫자나 무제한을 고르면 주 세션은 `python3 scripts/parallel_limit.py choose --session HOST:SESSION --limit <n>`
  또는 `--unlimited`로 기록한다. 선택은 다음 사용자 프롬프트까지 유지된다. 숫자로 고르면 그 요청의 호스트 에이전트와
  역할 실행기 쌍을 동시에 센다. 자리가 모두 차면 역할 실행기 쌍은 자리가 날 때까지 기다리고, 호스트 에이전트 시작은
  `Parallel limit reached`를 받으며 진행 중인 실행이 끝나는 대로 사용자에게 다시 묻지 않고 시작할 수 있다. 무제한이면
  기본 허용 규칙을 따른다.
- **집행하지 않는 것.** 요청 전체의 비용과 경과 시간. 두 호스트 모두 요청의 비용을 알리는 훅을 문서화하지 않았고, 경과 시간은 도구 호출이 있을
  때만 보이므로 플러그인은 시간 예산에서 실행 중인 작업을 멈출 수 없다. Codex `PostToolUse`는 `spawn_agent` 실행이 어떻게 끝났는지 알리지
  않으므로, 그곳의 재시도는 응답이 오류를 담을 때만 센다. 기록은 이 기계의 Claude Code 기록과 Codex 롤아웃에서 읽었고, 하위 에이전트의 시작은
  메인 세션 파일에 있는 것만 담는다.

## 훅 시간 제한과 기기 부하

각 훅은 등록이 선언한 timeout의 절반을 받으며, 시간은 런처가 시작한 때부터 셉니다. 셸이 자식 프로세스 없이 시계를 읽을 수 있으면 런처가 그 시각을
`HEI5ENBUG_HOOK_STARTED_AT`(에포크 기준 초)에 기록하고, 이 값이 없는 훅은 자기 프로세스 시작부터 셉니다. 선언된 timeout은
`scripts/hook_runtime.py`에 한 번만 있고, 테스트가 이를 모든 훅 파일과 비교합니다. 마감 뒤에 시작한 훅은 아무 일도 하지 않고
시간 초과 결과를 바로 돌려줍니다. 시간이 다 된 훅은 하던 일을 멈추고, 출력하려던 내용을 버리고, 스스로 답합니다.

- `PreToolUse`와 `PermissionRequest`의 승인 가드, Orca 배치 훅, 에이전트 가드, DataGrip 가드, 질문 대화상자 가드는
  거부를 돌려줍니다. 이유에는 플러그인과 훅의 이름을 밝히고, 부하가 내려간 뒤 다시 시도하거나 어느 세션이 기기를 쓰는지
  확인하라고 안내합니다. 공개 경계 훅은 종료 코드 2와 같은 문장을 stderr에 내어 막습니다.
- 푸시에서 바뀐 파일이 1MB를 넘고 Git이 이 검사기의 `pre-push` 모드를 실행하는 경우에는, 에이전트 훅이 커밋 검사를 시간
  제한이 없는 그 `pre-push` 실행에 맡기고 푸시되는 태그만 검사합니다. `--no-verify`를 쓴 푸시나, 훅 경로에 그런 `pre-push` 훅이
  없는 저장소의 푸시는 전과 같이 검사합니다.
- 공개 경계 훅이 푸시할 커밋을 검사하다가 시간을 초과하면 검사 범위의 커밋 수와 변경된 파일의 전체 크기 합계를 알려 줍니다.
  보호 대상 원격에 이미 공개된 이력은 검사 범위에서 뺍니다. 커밋 검사를 시작하기 전에 시간을 초과하면 기기가 바쁘다는 메시지를 표시합니다.
  - 푸시할 ref가 아직 커밋을 가리키지 않으면 해당 ref를 알려 주고, HEAD와 모든 로컬 브랜치를 검사한다고 설명합니다.
    별도 명령으로 ref를 만든 뒤 다시 푸시하라고 안내합니다.
  - 그 밖에는 푸시 규모가 커서 검사하기 어렵다고 알리고, 커밋 이력을 더 작은 first-parent 묶음으로 나누어 푸시하라고 안내합니다.
- 필수 검사 훅은 [근거 검사](#전체-테스트-실행-근거)에서 시간이 초과되면 푸시를 거부합니다.
- 그 밖의 모든 훅은, 그렇지 않았다면 턴을 이어 가게 했을 `Stop` 훅도 포함해, 종료 코드 0과 출력 없음으로 끝나므로 에이전트의 작업이 이어집니다.

Bash의 `PreToolUse` 디스패처인 `scripts/bash_pretool_checks.py`의 제한 시간은 40초입니다. 같은 입력에 대해 공개 경계, 필수 검사,
Orca 배치, Orca 터미널 입력, 예약 CLI 모델 순으로 검사합니다. 각 검사는 자신이 선언한 제한 시간의 절반 안에 끝나야 하며, 예약 CLI 모델 검사는 2.5초 안에 끝나야 합니다.
시간은 각 검사가 시작한 때부터 세되, 첫 검사만 런처가 시작한 때부터 셉니다. 처음 거부가 나오면 실행을 끝내고 거부한 검사의 이름과 함께 돌려줍니다.
검사에서 예외가 발생하거나 시간이 초과되면 해당 검사의 실패 또는 시간 초과 처리 규칙을 적용합니다. 그 결과 호출이 허용되면
디스패처는 나머지 검사를 실행하고, 오류가 있으면 시스템 메시지로 알립니다. 통과한 검사의 안내와 알림 문구는 응답 하나로 합칩니다.

- **예약 CLI 모델.** Claude Code와 Codex는 Bash 명령을 `tool_input.command`로, 세션 기록 경로를 `transcript_path`로 보냅니다.
  디스패처는 `--model`, `-m`, `-c model=`, `--config model=`로 Fable이나 Astra를 고르는 `claude`와 `codex` 직접 호출을
  검사합니다. 단순한 셸 래퍼, `sh -c`와 `bash -c`, 명령 치환, 따옴표 없는 here-document 안의 치환도 검사합니다. 모델 이름을
  데이터로만 쓰는 경우와 다른 모델을 고르거나 모델 옵션이 없는 호출은 허용합니다. 플러그인의 `role_runner.py`는 자체 승인
  검사를 유지합니다. 직접 호출이나 새 세션에는 해당 모델을 써 달라는 명시적 요청이나 확인된 승인이 필요합니다.
  모델에 관한 질문은 승인으로 보지 않습니다. 사용자가 금지하면 다시 허용할 때까지 이전 승인도 무효입니다.
  부정어처럼 보일 뿐인 낱말이나 작업의 다른 부분에 걸리는 부정어는 금지로 읽지 않고, 모델에 걸리는 말만 금지로 읽습니다.
  승인 선택지를 고르거나, 짧게 승인하거나, 이미 승인했다고 답하면 질문이 묻는 모델 하나를 승인하고 이전 금지를 풉니다. 조건을
  붙인 답은 승인으로 보지 않습니다. 금지 때문에 거부할 때는 역할 실행기와 에이전트 가드처럼 금지로 읽은 문장을 함께 보여 줍니다.
  거부할 때는 `instructions/model-routing.md`의 작업 경로를
  알려 주고, 모델과 실행 횟수, 예상 비용을 호스트 질문 UI로 물으라고 안내합니다.
Orca 배치 훅은 `EnterWorktree`용 등록을 따로 유지하고, `scripts/hook_python.sh`는 `ORCA_TERMINAL_HANDLE`이
설정되지 않았거나 비어 있으면 인터프리터를 고르기 전에 `orca_status_hook.py`에 대해 0으로 끝납니다.

Orca 배치 훅의 `orca`와 `git` 호출에는 자체 고정 제한이 없으므로 멈춘 호출은 위의 거부로 끝납니다. 에이전트나 사용자에게 닿는 실패,
예를 들어 0이 아닌 종료 코드, stderr 문구, 거부는 플러그인과 훅의 이름, 건너뛰거나 막은 일, 다음 단계를 밝히고 추적 정보를 담지 않습니다.
잘못된 입력이나 관련 없는 입력은 여전히 조용히 끝납니다. 모든 도구 호출이나 프롬프트마다 도는 훅은 자식 프로세스를 시작하지 않고, 그 입력에
대한 결정에 필요한 것만 네트워크로 부릅니다. 예를 들어 `orca` 명령일 때만 `orca`를 실행합니다. [설정](configuration.md)의 백그라운드 인터프리터 해결이 유일한 예외입니다.

Claude Code에서는 승인 가드(`PreToolUse`와 `PermissionRequest`), DataGrip 가드, 공개 경계 검사를 실행하는 Bash 디스패처의 등록에 `"onFailure": "block"`을
둡니다(Claude Code 2.1.295 이상). 이 훅이 시작하지 못하거나, 0이나 2가 아닌 코드로 끝나거나, 시간이 초과되거나, 잘못된 출력을 내면 호출을
실행하게 두지 않고 막거나 권한 요청을 거부합니다. 다른 등록은 기본값을 유지하므로 알림, 상태, 언어, 세션, `Stop` 훅이 실패해도 작업을 막지
않습니다. Codex 0.170.0은 이 필드를 둔 훅 파일을 경고 없이 나열합니다.

사용자가 프롬프트를 보낼 때마다 승인 가드의 `UserPromptSubmit` 단계는, 1분 평균 부하가 논리 CPU 수의 두 배 이상이거나, 가용 메모리가 물리 메모리의 10% 미만이거나,
작업 폴더가 있는 볼륨의 여유 공간이 10% 미만이면 프롬프트 맥락에 한 줄을 더합니다. 줄은 부족한 자원마다 현재 값과 기준을 밝히고, 빌드나 전체 테스트 실행, 여러 병렬
에이전트 같은 무거운 작업 전에 사용자에게 알리라고 에이전트에게 말합니다. CPU나 메모리라면 에이전트가 대부분을 쓰는 프로세스나 Orca 세션을 밝히거나 두드러진 것이 없다고 말하고,
그 세션을 확인하고 부하가 내려갈 때까지 기다리라고 권합니다. 저장 공간이라면 기다려도 소용없으므로 공간을 비우라고 권합니다. 에이전트는 가벼운 작업을 스스로 막거나 늦추지 않습니다.
줄은 세션마다 부족 상태가 시작될 때 한 번만 나옵니다. 줄이 나온 뒤에는 세 조건이 모두 거짓인 프롬프트가 나올 때까지 줄이 없고, 그 뒤 조건 하나가 참인 다음 프롬프트에서 다시 나옵니다.
계수기는 자식 프로세스 없이 운영체제에서 읽으며(`os.getloadavg`, `os.cpu_count`, `os.statvfs`, Linux는 `/proc/meminfo`, macOS는 `ctypes`로 읽는 `sysctl`),
읽을 수 없는 계수기는 부족하지 않은 것으로 칩니다. 부하 평균이 논리 코어 10개에서 60~69였던 기기에서 Codex 세션이 많은 명령 앞에 `hook timed out after 5s`를 보였고,
시간 초과된 검사는 적용되지 않았기 때문에 이 규칙이 있습니다.
