# 전체 테스트 실행 근거

> 영어 원본: [push-evidence.md](../../../instructions/push-evidence.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

푸시에 필요한 테스트 근거를 정한다. 그 밖의 검사는 [수용](implementation-execution.ko.md#수용) 절을 따른다.

- 저장소의 지침, README 또는 CI에서 전체 테스트를 구성하는 명령을 모두 찾는다. 명시된 명령이 하나도 없으면
  어떤 명령을 쓸지 사용자에게 한 번 묻는다. `python3 "<plugin-root>/scripts/required_checks.py" suite '<command>' ...`로
  목록을 저장하고 전체 테스트 구성이 바뀌면 저장한 목록을 갱신한다.
- 푸시로 갱신하는 각 ref의 끝 커밋을 깨끗한 작업 트리에 정확히 체크아웃하고, 필수 명령을 모두
  `python3 "<plugin-root>/scripts/required_checks.py" run -- <command> [args...]`로 실행한다.
  `suite`에 넣을 때는 명령 하나를 따옴표로 감싸 인자 하나로 전달한다. 셸 문법이 필요한 명령은 그 인자 안에서
  `sh -c '<command>'`로 감싸고, `run`에도 같은 인자 배열을 사용한다. 저장소, 커밋, 명령이 모두 일치하는 통과 기록은
  재사용한다. ref를 삭제할 때는 근거가 필요 없다. 추적 ref, 태그, 명시적 refspec은
  [푸시 대상 규칙](../docs/guards.ko.md#전체-테스트-실행-근거)을 따른다.
- 변경으로 생긴 실패는 푸시하기 전에 모두 고친다. 실패가 변경과 무관해 보이면 실행한 명령과 그렇게 판단한 근거를
  사용자에게 보여 준다. 출력에서 실패한 테스트를 확인할 수 있으면 함께 알린다. 먼저 고칠지 그대로 푸시할지 한 번 묻는다.
- 사용자가 그대로 푸시하기로 하면 승인한 커밋을 지정해
  `python3 "<plugin-root>/scripts/required_checks.py" allow --commit <commit>`을 실행한다. 승인은 그 커밋에서 저장된
  전체 테스트 목록에 대해 이미 기록된 실패 실행에 적용된다.
