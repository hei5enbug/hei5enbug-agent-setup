# Herdr 호스트

> 영어 원본: [herdr-hosts.md](../../../instructions/herdr-hosts.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

Herdr에 추가한 기기에 적용하는 [원격 연산](remote-compute.ko.md) 규칙이다. 여기의 줄이 바꾸지 않는 한 그 문서의 내용이
모두 적용된다. 모든 명령에서 `<name>`은 호스트의 `name`이다.

- **찾기.** `check`는 Herdr 코어가 이미 실행 중일 때만 기기를 나열하고 메모리와 CPU 수를 직접 읽는다. 그러므로 이 기기에는
  `available_mib`를 넘기지 않는다. `needs_login` 항목마다 로그인이 필요하다는 사실과 `command`를 요청당 한 번 사용자에게
  알린다. 그때까지는 후보가 아니다.
- **두 앱에 모두 있는 한 기기.** `discovery`에 `machine_commands`가 있으면 각 Orca 호스트를 읽을 때 그 시스템의 명령을
  실행하고, 출력을 그 호스트의 `readings`에 `machine`으로 넘긴다. 그러면 `offer`가 같은 기기의 행을 하나의 호스트로 센다.
  값을 읽을 수 없으면 뺀다. 스크립트가 주소를 비교한다.
- **폴더와 파일 채널.** 표준 입력에 `{"machine": "<name>"}`을 넣어
  `python3 <Source directory>/scripts/remote_compute.py probe`를 실행한다. 기기에 임시 폴더를 열고 시험 파일을 왕복시킨다.
  출력의 `workspace`와 `file_channel`을 근거로 넘기거나, 그 기기를 제외하는 `blocker`를 넘긴다. `offer`의 입력은
  `{"check": <check result>, "readings": {"<host id>": {"work": {"<command name>": {<evidence>}}}}}`이다. Orca 워크스페이스는 필요
  없다. 출력된 두 명령으로 파일을 옮기고 받은 파일마다 체크섬을 비교한다.
- **준비.** "Route and prepare"의 단계를 그 기기에서 `hc exec --on <name> --cwd <folder> <command>`로 실행한다. 이 명령은
  출력을 그대로 보여 주고 종료 코드를 돌려주며 최대 600초 뒤에 멈춘다. 저장소에서는 그 폴더 안에 클론하거나,
  분리된 HEAD의 worktree를 추가했다가 `clean` 전에 `git worktree remove`로 지우며, 정확한 커밋을 체크아웃한다.
- **실행.** `probe`가 출력한 `run` 뒤에 명령을 붙여 시작하고 돌려받은 주소를 보관한다. 여기 든 라벨은 `clean`에게 이 실행의
  터미널임을 알려 준다.
  `hc wait <address>`로 기다린다. `exit_code`가 결과를 정한다. 0은 통과, 다른 값은 실패, 값이 없으면 시그널로 끝난 것이다.
  실패는 실패라고 종료 코드와 함께 보고한다. 출력은 `hc read <address> --lines 10000`으로 읽는다. 터미널은 긴 출력의 일부만
  보관하므로(`--json`에서 `"complete": false`), 긴 출력은 폴더 안의 파일로 보내고 그 파일을 가져온다.
- **에이전트 세션.** [Herdr 세션](herdr-sessions.ko.md)의 시작 규칙에 따라 `hc run --bg --on <name>`으로 시작한다.
- **정리.** 결과를 모은 뒤 `{"machine": "<name>", "workspace": "<folder>"}`로 `remote_compute.py clean`을 실행한다. 그 라벨이
  있고 끝난 터미널을 지운 다음 폴더를 지우며, 다른 것은 건드리지 않는다. `kept`가 나오면 경로와 이유를 보고한다.
- **자식 실행.** Herdr 호스트의 `--remote-plan` 항목에서는 `workspace`, `file_channel`, `available_mib`를 뺀다. runner가 폴더를
  열고, 시험 파일로 확인하고, 명령을 실행하고, 정리한다.
