# 자기 터미널에서 실행하는 명령

> 영어 원본: [terminal-commands.md](../../../instructions/terminal-commands.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

세션이 끝나거나 재개된 뒤에도 계속되어야 하는 명령이나, 호스트가 끝을 알려 주지 않는 긴 명령을 시작하기 전에 읽는다.
[어느 앱인지](cross-repository.ko.md#어느-앱을-쓸지)가 Orca와 Herdr 중 하나를 정한다. 그 밖의 명령은 호스트의 백그라운드 명령을
그대로 쓰고 터미널을 만들지 않는다.

| 경우 | Herdr 터미널에서 | Orca에서 |
|---|---|---|
| 호스트가 끝을 알려 주지 않는다 | `hc run --bg --name <name> <command>` | 호스트가 명령을 실행하고 읽는 방법 |
| 명령이 세션보다 오래 살아야 한다 | `hc run --bg --outlive-parent --name <name> <command>` | 단독으로 실행하는 `orca terminal create --title "<name>" --command '<command>; echo "exit code: $?"' --json` |

- 시작 명령은 단독으로 실행한다. 그래야 상태 훅이 그 터미널을 이 세션의 것으로 기록한다. Herdr의 `<command>`는 프로그램과
  인자이므로 셸 문법은 `sh -c '<text>'`로 감싼다.
- `--outlive-parent`가 없으면 이 세션의 프로그램이 끝날 때 Herdr가 명령도 끝낸다. 명령이 먼저 끝나면 Herdr가
  `<hc>t2 build exited (exit 3). Read: hc read t2</hc>` 같은 알림을 이 세션의 다음 입력으로 제출한다. 그때까지 다른 작업을
  계속하거나 턴을 끝내고, 그동안 상태를 조회하지 않는다.
- 턴 안에서 결과가 필요하면 도구 호출 하나에 `hc wait <terminal>` 하나만 실행하고 반복문을 쓰지 않는다. 이 세션에 온 메시지는
  도구 호출 사이에만 도착하기 때문이다.
- 세션보다 오래 사는 명령이면 터미널 이름과 실행하는 내용을 사용자에게 알리고, Orca에서는 핸들도 알린다. 답변에 Herdr 이름이나
  Orca 핸들이 있으면 턴이 끝날 때의 정리에서도 터미널이 열려 있다.
- 알림에는 종료 코드와 많아야 마지막 몇 줄만 있다. 보고하기 전에 `hc read <terminal> --lines 1000`이나
  `orca terminal read --terminal <handle> --json`으로 출력을 읽는다. 종료 코드가 0이 아니면 실패다. 종료 코드와 원인을 보여
  주는 줄을 함께 적어 실패라고 보고한다.
- 출력을 읽은 뒤 `python3 <Source directory>/scripts/orca_status_hook.py close-terminal <terminal>`로 터미널을 닫는다. 그 터미널을
  만들지 않은 이후 세션은 결과를 읽고, 닫는 일은 사용자에게 맡긴다.
