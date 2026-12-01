# 원격 연산

> 영어 원본: [remote-compute.md](../../../instructions/remote-compute.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

무거운 작업을 어디서 실행할지 여기서 정한다. 병렬 한도는 여전히 [병렬 실행](implementation-delegation.ko.md#병렬-실행)이
정하고, 정리 가능 여부는 [Orca worktree 상태](orca-worktree-status.ko.md#작업이-끝날-때의-정리)가 정한다.

## 확인과 질문

요청의 첫 무거운 명령이나 세션 전에 JSON 객체를 표준 입력으로 넘겨 `python3 <Source directory>/scripts/remote_compute.py check`를
실행한다. `work`에는 동시에 계획한 빌드, 테스트 묶음, 데이터 작업, 에이전트 세션마다 항목 하나를 넣는다. 각 항목에는 고유한
`name`, `kind`(`build`, `test`, `data`, `agent` 중 하나), `cwd`, `repository`(참거짓 값), `extra_files`를 적는다.
`extra_files`에는 Git이 전달하지 않는 필수 입력 중 보호 대상이 아닌 항목을 넣는다. 추적 파일의 수정 내용이나 추적되지
않는 입력, Git이 무시하는 버전 파일이 여기에 포함된다. 사용자가 실행 위치를 이미 말했거나 골랐으면 `placement`를 적는다.
요청에서 이미 질문을 했거나 무거운 작업을 시작했으면 `asked`나 `heavy_started`를 적는다.

- `probe_hosts`가 참이면 `orca host list --json`을 실행한다. 로컬 행은 건너뛴다. 페어링된 서버마다
  `orca diagnostics memory --environment <name or id> --json`을 실행하고 `result.host.availableMemory`를 바이트 단위로 읽는다.
  스냅샷에 CPU 수가 없으면 그 서버의 셸에서 읽는다. SSH 호스트는 확인된 SSH 경로나 그 SSH 호스트에 이미 있는 workspace의
  셸에서 두 값을 모두 읽는다. Linux에서는 `/proc/meminfo`의 `MemAvailable`과 `getconf _NPROCESSORS_ONLN`을 읽는다.
  macOS에서는 `memory_pressure -Q`와 `sysctl -n hw.memsize hw.logicalcpu`를 읽는다. Windows에서는 KiB 단위의
  `Win32_OperatingSystem.FreePhysicalMemory`와 `[Environment]::ProcessorCount`를 읽는다. 확인용으로 연 터미널은 확인이
  끝나면 닫는다. 메모리를 읽지 못한 호스트는 뺀다.
- 로컬보다 가용 메모리가 많은 연결 가능한 호스트마다, 제안하기 전에 어떤 작업을 그 호스트로 옮길 수 있는지 확인한다.
  대상 클론과 정확한 커밋이 든 가져올 수 있는 ref를 확인하거나, 푸시가 필요한지 판단한다. Git이 전달하지 않는 파일과
  저장소가 아닌 폴더는 바로 그 호스트로 파일을 전달할 경로, 예를 들어 동작하는 SFTP나 허가된 공유 마운트를 확인한다. Orca
  페어링이나 workspace만으로는 근거가 되지 않는다. 실행할 workspace와 필요한 도구 또는 그 설치 방법을 확인한다.
  해당 호스트에 필요한 [보호 값](protected-values.ko.md)이 이미 있는지 확인한다. 필요한 보호 값을 그 호스트에서 쓸 수 없으면
  `blocker`를 설정하고 이유를 보고한다. worktree와 임시 폴더의 보호 값에는 모두
  [새 worktree의 내용](cross-repository.ko.md#새-worktree의-내용) 규칙을 적용한다.
- `offer`로 스크립트를 실행한다. `check` 결과, `host_list` JSON 응답 전체, 호스트 ID를 키로 한 `readings`를 넘긴다. 각
  측정값에는 `available_mib`(1,048,576바이트 단위의 정수 MiB), `cpu_count`, 원래 이름을 키로 한 `work`를 적는다.
  작업마다 `commit`(저장소이면 `fetchable`, `push`, `unknown` 중 하나), 해당하면 확인된 `file_channel`, 구체적인
  `preparation` 단계를 적는다. 그 밖에 알려진 이유로 옮길 수 없으면 `blocker`를 적는다. 병렬 규칙도 질문을 요구하면
  권장값, 이유, 계획한 최대 동시 실행 수를 `parallel`에 넣는다. 호스트 확인이 필요 없으면 `host_list`와 `readings`를 뺀다.
- 돌려받은 `question` 하나를 작업을 시작하기 전에 묻는 질문 하나로 만든다. 돌려받은 순서대로 호스트마다 그 명령들을
  제안하되, 현재 세션은 로컬에 남기고, 계획한 에이전트 세션이 나열되어 있으면 함께 제안한다. 작업을 로컬에 두는 선택지도
  넣는다. 로컬과 원격의 가용 메모리와 논리 CPU 수, 필요한 준비, 따로 받아야 하는 푸시 승인, 로컬의 메모리 부족분이나 압박,
  옮길 수 없는 작업마다의 이유를 알린다. 병렬 선택지가 함께 왔으면 같은 질문에 넣는다. 모든 작업을 옮길 수 없으면 위치
  선택지를 빼고, 어떤 작업이 왜 로컬에 남는지 한 줄로 알린다. 질문이 null이고 옮길 수 없는 작업도 없으면 위치를 따로
  논의하지 않는다.
- 시작하기 전에 명시적인 위치 선택과 해당하는 병렬 선택을 기록한다. 질문, 선택, 무거운 작업 시작 여부는 다음 요청까지
  이어지는 실행과 압축을 거쳐도 유지한다. 고른 병렬 한도를 적용하고, 동시에 실행하는 묶음마다 그 호스트의 가용 메모리
  추정치에 맞춘다. 프롬프트가 원격 호스트를 지정하면 어디서 실행할지 묻지 않고, 그 호스트를 찾아 입력과 실행 workspace를
  확인한 뒤 준비한다.

## 경로와 준비

- 페어링된 서버에서는 모든 Orca 명령에 그 서버의 `--environment <name or id>`를 쓴다. 그 환경에서 `orca repo list`와
  `orca worktree list`로 정확한 클론과 workspace를 찾는다.
- SSH에서는 `orca project setups --host ssh:<id>`로 준비된 프로젝트를 고르고, 필요하면
  `orca worktree create --project <project> --host ssh:<id>`로 자식 worktree를 만든다. 셸이 SSH 호스트에서 돌도록
  `orca terminal create --worktree <exact SSH workspace selector>`를 쓴다.
  `orca worktree ps --environment local --json`으로 workspace를 찾는다. 결과 행의 `hostId`가 선택한 호스트의
  `selector`에 있는 `ssh:<id>`와 일치하는지 확인한다. 세션을 시작할 때는 `address.worktree`에서 호스트가 명시된
  `identity:` 선택자를 쓴다. 읽기, 보내기, 기다리기, 닫기는 `--terminal <returned handle>`로 한다. 제어하는 환경은 로컬에 둔다.
  정확한 인자 목록이 필요하면 `route`로 스크립트를 실행하고, 고른 `host` 행과, 실행 파일, 경로 지정 옵션, `--json`을 뺀
  Orca 인자 배열인 `command`를 넘긴다.
- 호스트를 고르면 그 호스트에서의 준비가 허락된 것이다. 추적되는 내용을 바꾸거나 그 호스트 밖에 쓰기 전에는 먼저 묻는다.
  필요한 푸시는 실행 전에 따로 승인을 받는다. 어느 단계가 로그인을 기다리면 사용자에게 한 번 알리고, 로그인이 끝난 뒤
  이어 간다.
- 저장소에서는 고른 호스트에서 `git --no-pager -C <clone> fetch <remote> <ref>`를 실행하고 필요한 커밋을 확인한다. 새 자식
  worktree에는 그 커밋으로 정확히 풀리는 ref를 `--base-branch`로, `--setup skip`을 함께 쓴다. 파일을 복사하거나 작업을
  실행하기 전에 그 HEAD가 필요한 커밋과 같은지 확인한다. 주 클론의 브랜치와 작업 파일은 건드리지 않는다. 저장소가 아닌
  작업은 그 호스트에서 `mktemp -d`나 그 호스트의 같은 기능으로 임시 폴더를 만든다. 필요한 파일 중 보호 대상이 아닌 파일만
  확인된 경로로 그 임시 폴더에 복사하고 거기서 작업을 실행한다.
- Git이 전달하지 않은 필수 입력 중 보호 대상이 아닌 것만 옮긴다. Git이 무시하는 `.tool-versions` 파일이 그 예다. 그 호스트에서 지정된 버전을
  확인한다. 없는 버전은 다시 묻지 않고 로컬 기기의 버전 관리자로 설치한다. 실행 파일 경로를 확인하고, 런타임 설치에 빠진
  `bin` 링크를 포함해 로컬 구성과 같아지도록 설치를 마무리한다. 명령을 실행하거나 에이전트를 시작할 때 `JAVA_HOME` 같은
  필요한 변수를 명시적으로 설정한다. Git 명령마다 `git --no-pager`를 쓴다.

## 실행, 수집, 정리

- 세션이 연 터미널에서 준비한 폴더를 작업 위치로 명령을 시작한다. 새 에이전트 세션은 고른 호스트에서 준비한 폴더와 런타임으로
  [세션 위치](cross-repository.ko.md#세션-위치)를 따른다. 시작 가드가 거부하면 그 거부를 알리고 거기 적힌 대기 규칙을
  따른다. 셸 출력은 같은 경로로 `orca terminal read`를 써서 읽는다. 종료 상태를 받아 두고, 출력이 여러 번의 읽기에 걸치면
  돌려받은 커서로 넘겨 읽는다. 요청한 결과를 모으고, 허락된 경우 확인된 경로로 파일을 가져온다.
- 명령이 끝나고 그곳에서 세션의 작업 프로세스가 더 돌지 않으면 세션의 터미널을 닫는다. 앞에서 실행한 명령뿐 아니라
  분리된 프로세스도 확인한다.
- 임시 worktree를 지우기 전에 고른 호스트에서 연결된 worktree 정리 검사를 적용한다. 임시 폴더도 다시 만들 수 없는 출력이
  남아 있지 않고 그것을 쓰는 프로세스나 리스너가 없다는 것을 포함해 해당하는 같은 조건을 확인한다. 푸시하지 않은 작업이
  있거나 정리 검사가 실패했거나 불확실한 workspace는 남기고, 최종 보고에 그 경로와 이유를 적는다.
