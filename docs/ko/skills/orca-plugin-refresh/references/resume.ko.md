# 세션 재개

> 영어 원본: [resume.md](../../../../../skills/orca-plugin-refresh/references/resume.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

`apply`는 `host_release_outdated` 또는 `codex_plugin_folder_replaced`를 보고한 다른 세션 중 아래의 모든 확인을
통과한 세션을 자동으로 재개한다. 새 프로세스가 시작할 때 설치된 플러그인을 불러오므로 재개한 세션에는
`/reload-plugins`를 보내지 않는다. 이후 `/compact`는 불러온 지침이 오래됐을 때만 보내므로, 대화에는 최종적으로
현재 지침이 한 벌만 남는다. 확인을 통과하지 못한 세션은 계획된 상태를 유지하고, 실패한 확인을 `resume_check`에
표시하며, 승인을 한 번 요청한다. `plugin_load_error`가 있는 세션은 승인 없이 재개하지 않는다. 바쁜 Codex 세션은 남은 작업 `resume`과 함께 `deferred`가 되며,
롤아웃에 턴 종료가 기록되면 도우미가 묻지 않고 재개한다. 그때 확인이 실패하고 6시간 제한에서도 여전히 실패하면 `resume_check`와 `resume_approval_needed`를 함께 기록하고 `skipped`로 끝난다.

`resume` 하위 명령은 `resume_approval_needed`를 보고한 Claude Code 또는 Codex 세션에만, 그리고 현재 요청에서 사용자가
승인한 터미널에만 실행한다. `python3 <script> resume --run-id <run_id> --terminal <handle> --json`을 실행하며,
승인된 세션마다 `--terminal`을 반복한다. 핸들은 보고서의 `…` 접미사가 아니라 Orca 터미널 핸들 전체다.

## Codex

- 롤아웃의 `session_meta` 기록에서 스레드 ID를 읽는다. 프로세스의 `CODEX_HOME`과 시작 옵션을 유지한다.
  이전 프롬프트, 재개 대상 선택 옵션, `--last`, `--all`을 뺀다. 알 수 없는 옵션이 있거나 도움말을 읽지 못하면
  `/exit` 전에 중단한다.
- 아래 기준에 따라 유휴 상태, 빈 입력 줄, 프로세스 종료를 확인한다. 같은 터미널에서
  `codex resume <thread ID> -c check_for_update_on_startup=false`를 실행한다. 같은 설정이 있으면 이 값으로 바꾼다.
- 같은 터미널에서 새 Codex 프로세스의 스레드 ID와 `CODEX_HOME`이 같고, 화면에 Codex 입력 줄이 보이는지 확인한다.
  확인을 통과하면 `done`, `resumed`, `instructions_load_on_next_turn`을 보고한다.
  관찰한 Codex 재개에서는 이전 표식이 남은 상태에서 입력 줄이 나타났다. 새 Codex 세션은 첫 턴에 표식을 기록했다.
  도우미는 다음 턴에 기록된 표식을 받아들이고, 이미 확인된 재개는 완료 상태로 유지한다.
- Codex CLI의 업데이트 안내에 **Update now**와 **Skip**이 표시되면 `codex_update_prompt`를 보고하고 키를 보내지
  않는다.
- `decide`가 Codex 업데이트를 설치하면 오래된 CLI 릴리스나 교체된 플러그인 폴더를 쓰는 Codex 세션에 이 확인을 적용한다.

## Claude Code

지정한 Claude Code 터미널마다 다음 순서로 처리한다.

1. 세션 표식의 기록 파일 이름에서 대화 ID를 읽는다. 없으면 그 세션을 건너뛴다.
2. 세션이 자체 턴 기록으로 유휴 상태이고, 백그라운드 알림이 남아 있지 않고, 화면에 열린 질문이나 승인 프롬프트가
   없고, 입력 줄이 비어 있는지 확인한다. 갱신과 같은 입력 기록과 화면을 읽으며, 필요한 경우 확인 문자를 입력하고 정리한다.
   입력 판정과 확인 문자 정리 규칙은 [안전과 한도](safety-and-limits.ko.md)에 있다.
3. 세션 자신의 환경에 있는 `ORCA_TERMINAL_HANDLE`로 세션 프로세스를 찾고, 터미널의 셸이 아니라 그 프로세스에서
   정확한 인자와 `CLAUDE_CONFIG_DIR`를 읽는다.
4. `/exit`를 보내 그 프로세스가 끝나기를 최대 60초 기다린 뒤, 120초 동안 더 확인한다. 프로세스가 사라지고 터미널에
   입력 줄이 빈 셸 프롬프트가 나타나면 같은 터미널에 한 줄을 보낸다. 그 줄은 프로세스의 `CLAUDE_CONFIG_DIR`,
   현재 `claude` 실행 파일, 원래 옵션 인자, 그리고 `--resume <conversation ID>`로 이루어진다.
   프롬프트는 ASCII 프롬프트 문자로 끝나거나, ASCII 프롬프트 문자가 하나도 없는 줄이면 Powerline 구분자 같은
   private-use 글리프로 끝나고 오른쪽에 넓은 간격이 없을 때 빈 것으로 본다.
   어느 토큰이 옵션 값인지는 `claude --help`에서 읽고, 위치 인자 프롬프트와 `--continue`, `--resume`, `--session-id`,
   `--fork-session`, `--print`는 뺀다. 도움말을 읽을 수 없거나 옵션이 도움말에 없으면 `/exit` 전에
   `launch_arguments_unknown`으로 그 세션을 건너뛴다.
5. 세션 표식이 같은 대화에 대해 `source: resume`으로 다시 쓰였는지, 새 프로세스의 `CLAUDE_CONFIG_DIR`가 같은지,
   이어서 보낸 `/reload-plugins`가 오류 없이 불러오는지 확인한다. `apply`의 재개는 reload를 보내지 않고
   마지막 확인을 건너뛴다.

## 세션별 보고

- `done`과 `resumed`: 모든 확인을 통과했다. `note: no_config_dir_in_process`는 종료한 Claude Code 프로세스에
  명령에 포함할 `CLAUDE_CONFIG_DIR`가 없었다는 뜻이다. 버전을 확인하면 `release_before`와 `release_after`에 보고한다.
- `skipped`: 아무것도 보내지 않았고 세션을 끝내지 않았다. `busy`, `unsent_input`, `input_unknown` 등 준비되지 않은
  이유는 세션이 유휴 상태이면서 입력 줄이 비어 있는 조건을 충족하지 못했다는 뜻이다. `background_task`는 백그라운드 작업,
  서브에이전트, 예약된 깨우기가 아직 알림을 남겨야 하고 세션을 끝내면 멈춘다는 뜻이다.
  사용자에게 알리고 나중에 다시 고르게 한다.
  `session_id_unknown`, `process_not_found`, `session_process_ambiguous`, `claude_missing`, `launch_arguments_unknown`, `codex_missing`은
  재개할 대상을 식별하지 못했다는 뜻이다. `not_an_agent_session`은 Claude Code도 Codex도 아니라는 뜻이다.
  `resume_not_needed`는 그 Codex 세션을 더 이상 재개할 필요가 없다는 뜻이다.
- `done`과 `exit_late`: 프로세스가 끝나거나 터미널에 빈 셸 프롬프트가 보인 것이 처음 60초가 지난 뒤였고, 그 후 재개
  줄을 보냈다.
- `failed`: 세션을 끝냈다. `exit_timeout`은 재개 줄을 보내지 않았다는 뜻이며, 보고에는 `terminal_handle`, 정확한
  `resume_line`, 그리고 `exit_state`가 담긴다. `exit_state`는 `ended_late`(프로세스는 끝났지만 터미널에 입력이 빈
  셸 프롬프트가 나타나지 않음), `process_list_unreadable`(프로세스 목록을 읽지 못함), `still_running` 중 하나다.
  `ended_late`에는 `prompt_shape`도 담긴다. 마지막 화면 줄의 마지막 글자, 그 글자가 ASCII가 아닌지, 셸 프롬프트
  문자가 있는지, 에이전트 화면이 아직 보이는지를 알려 주므로 터미널을 읽지 않고도 원인을 가릴 수 있다.
  사용자에게 터미널과 정확한 줄을 알려 준다. 이전 프로세스가 끝났고 터미널에 입력이 빈 셸 프롬프트가
  보이는지 확인한 뒤에만 실행하도록 안내한다.
  `resume_marker_missing`은 Claude Code가 새 표식을 쓰지 않았다는 뜻이다. `resume_session_mismatch`는 재개한
  대화가 다르다는 뜻이다. `resume_input_unconfirmed`는 Codex 입력 줄을 확인하지 못했다는 뜻이다.
  `resumed_process_missing`과 `config_dir_mismatch`는 새 프로세스가 없거나 다른 설정 폴더로 실행 중이라는 뜻이다.
  `plugin_load_error`는 재개된 세션이 여전히 로드 오류를 보고한다는 뜻이며 `plugin_load`에 개수가 있다. 해당
  터미널을 확인하라고 사용자에게 알린다. 스크립트는 다시 시도하지 않는다.

## 메모리 압력에 따른 점검

- macOS 메모리 압력이 경고 이상이면 주 세션 프롬프트가 분리된 점검을 최대 하나 시작한다.
  `memory_resume=off`이면 시작하지 않는다. 값이 없거나 잘못되었으면 `log`를 쓴다.
- Orca의 다른 Claude Code 세션을 프로세스 트리의 메모리 사용량이 큰 순서로 확인한다. 압력이 정상으로 돌아오면 멈춘다.
  60분 이상 유휴 상태이고, 기록상 입력 줄이 비어 있으며, 세션 턴이 유휴 상태이고 남은 작업이 없어야 한다.
  받은 메일함을 읽을 수 있고 전달해야 할 읽지 않은 메일이 없으며, 시작 인자를 재현하고 세션을 점유할 수 있어야 한다.
  MCP 상태가 남았거나, 실행 중 설정이 바뀌었거나, 열린 작업이 있거나, 승인 또는 권한 모드를 확인할 수 없거나,
  플러그인 로드 오류가 있거나, 판단에 필요한 정보가 없으면 건너뛴다. 점검 중에는 키를 보내지 않는다.
  열린 작업을 유지한 채 재개할 수 있는지 검증할 때까지 작업 목록을 계속 확인한다.
- `log` 모드는 플러그인 상태 폴더의 `memory-resume.jsonl`에 확인한 후보마다 JSON 한 줄을 추가한다.
  시각, 터미널, 프로세스 트리와 식별한 MCP 서버의 메모리 사용량, 유휴 시간(분), 판정, 이유, 설정 인자를 가린 재개 명령을 기록한다.
  하위 프로세스를 인라인과 파일 기반 MCP 시작 설정에 대조한다. 확인하지 못한 설정에 속할 수 있는 하위 프로세스가 있으면
  `mcp_attribution: unknown`을 기록한다.
  재시작 동안 메일 전달을 보류할 수 있을 때까지 `on`도 `mail_hold_unavailable`을 붙여 기록만 남긴다.
- 메일을 보류한 상태에서 재시작이 실패하면 메일을 계속 보류하고 점검을 멈춘다. 빈 셸만 남아 있고 에이전트 프로세스가 없음을
  확인한 뒤에만 해당 터미널을 닫는다. 셸의 안전을 확인하지 못하면 실패 이유에 `shell_safety_unconfirmed`을 붙인다.
