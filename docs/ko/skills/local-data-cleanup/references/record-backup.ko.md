# 세션 기록 백업

> 영어 원본: [record-backup.md](../../../../../skills/local-data-cleanup/references/record-backup.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

이 파일은 오래된 세션 기록을 백업하고, 삭제하고, 복원하는 방법을 정한다. 기록에는 소스 코드, 이슈 내용, 명령 출력이 들어 있으므로
암호화한 상태로만 이 컴퓨터 밖으로 나간다.

## 규칙

- 병합한 계획이 제안하는 기록만 백업한다. `SKILL.md`의 나이 기준과 세션 검사가 그대로 적용된다.
- 사용자는 첫 백업 때 입력이 가려지는 대화 상자에 암호를 한 번 정한다. 스크립트가 그 암호를 사용자의 macOS 키체인에
  `agent-session-record-backup`으로 저장하고, 이 맥에서 하는 이후의 모든 확인, 백업, 복원에 쓴다. 에이전트는 암호를 묻거나,
  키체인에서 읽거나, 되풀이하거나, 다른 곳에 저장하지 않는다. 사용자가 대화에 암호를 적으면 노출되었다고 알리고, 대화
  상자에는 다른 암호를 쓰라고 한다.
- 저장된 암호는 클라우드에 있는 파일을 지키며, 이 맥을 지키지는 않는다. 사용자 권한으로 실행되는 프로그램은 암호를 읽을 수 있다.
  새 암호를 정하려면 사용자가 그 키체인 항목을 지운다. 그러면 이전 이미지는 열 때 자기 암호를 묻는다.
- 계정 이름, 토큰, 클라우드 주소를 파일이나 설정에 저장하지 않는다.
- macOS `hdiutil`이 없으면 백업할 수 없다고 말하고 기록을 그대로 둔다.

## 단계

1. 로그인된 Google Drive 계정을 읽는다. 로그인된 계정이 없거나 사용자가 다른 계정을 원하면, Aside에서 Drive에 로그인해 달라고
   요청하고 다시 실행한다.

   ```text
   python3 scripts/local_data.py drive-account
   ```

2. 질문은 한 번만 한다. 제안된 기록 항목의 번호와 크기, 그 계정을 알리고, 어느 항목을 거기에 백업한 뒤 지울지 묻는다. 승인을
   받으면 다음 단계는 다시 묻지 않고 실행한다. 첫 백업이면 대화 상자가 12자 이상의 새 암호를 묻고 확인을 위해 한 번 더 묻는다는
   것과, 암호가 없으면 백업을 읽을 수 없으므로 암호 관리자처럼 이 맥 밖에도 사본을 두어야 한다는 것을 함께 알린다.
3. 승인된 항목만으로 이미지를 만든다. 첫 백업은 대화 상자를 기다리므로 제한 시간을 길게 준다. `passphrase_saved`가 false이면
   이후 단계에서 암호를 다시 묻는다고 사용자에게 알린다.

   ```text
   python3 scripts/local_data.py backup --plan <plan.json> --select <id> [--select <id>]... --out <temporary folder>/backup
   ```

4. 승인된 계정으로 올린다. Drive가 다른 계정으로 로그인되어 있으면 명령이 멈춘다. 이미지를 32MiB씩 나누어 올리고 조각마다 전송
   시간 외에 약 20초가 걸리므로 백그라운드로 실행한다. 실패하면 다시 실행한다. 빠진 조각만 올린다.

   ```text
   python3 scripts/local_data.py drive-upload --image <image> --account <approved account>
   ```

5. 이미지를 다시 내려받아 그 사본을 확인한다. 로컬 원본으로 확인하지 않는다.

   ```text
   python3 scripts/local_data.py drive-download --name <image file name> --out <temporary folder>/downloaded
   python3 scripts/local_data.py verify-backup --backup <backup.json> --downloaded <file>
   ```

6. `verified`가 false이면 이유를 보고하고 아무것도 삭제하지 않는다. true이면 2단계에서 승인된 항목에 `--backup <backup.json>`을
   붙여 `delete`를 실행한다. 백업 뒤에 바뀐 기록은 남고 건너뛴 항목으로 나온다.
7. 사용자가 기억해야 할 파일 이름과 계정, 확보한 크기, 빠지거나 건너뛴 모든 기록을 보고한다. 그런 다음 이 세션의 임시 파일인 이미지의
   로컬 사본 두 개와 `backup.json`을 지운다.

`aside` 명령이 없거나 다른 클라우드 서비스를 쓸 때는 사용자에게 이미지를 직접 올리고 다시 내려받아 달라고 한 뒤 `verify-backup`부터
이어 간다.

## 복원

```text
python3 scripts/local_data.py restore --image <file> (--all | --select <part of a record path>...)
```

- 먼저 `drive-download`로 Drive에서 이미지를 가져오거나, 사용자가 내려받게 한다. 직접 받을 때는 `cat <image>.part* > <image>`처럼
  조각을 이름 순서대로 합친다.
- 이미 있는 기록은 덮어쓰지 않는다. 건너뛴 항목으로 나오고 종료 코드는 1이다.
- 복원한 기록은 새 기록으로 취급되므로, 호스트와 이 스킬이 곧바로 오래된 기록으로 보지 않는다.
