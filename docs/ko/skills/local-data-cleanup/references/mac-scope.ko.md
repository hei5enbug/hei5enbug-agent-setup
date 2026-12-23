# 맥 전체 범위

> 영어 원본: [mac-scope.md](../../../../../skills/local-data-cleanup/references/mac-scope.md)
> 이 문서는 사람을 위한 비권위 한국어 번역본이다. 에이전트 실행 시 읽거나 사용하지 않는다.

이 파일은 `mac` 범위가 무엇을 제안하고 어떻게 보고할지 정한다. 여기의 규칙이 바꾸지 않는 한 `SKILL.md`의 단계, 검사, 삭제 규칙이
그대로 적용된다.

## 조사

```text
python3 scripts/local_data.py survey --scope mac [--min-size SIZE] [--large-min SIZE] [--protect PATH]... \
  --out <temporary folder>/survey.json
python3 scripts/local_data.py merge --survey <survey.json> --self-host <claude|codex> --out <temporary folder>/plan.json
```

- 사용자가 크기를 정하지 않으면 `--min-size 100M`을 쓴다. 조사는 몇 분 걸리므로 백그라운드로 실행한다.
- 두 번째 판정은 생략한다. 아래 종류는 모두 규칙이 결정한다.
- 공간을 찾으려고 `xcrun simctl`, `docker`, 패키지 관리자 같은 다른 도구를 실행하지 않는다. 이런 도구는 목록 명령만으로도 캐시를
  비우거나 서비스를 시작할 수 있다.

| 종류 | 제안하는 조건 | 남기는 것 |
|---|---|---|
| Cargo 빌드 결과 | `target`에 Cargo의 `CACHEDIR.TAG`가 있고, `Cargo.toml` 옆에 있으며, Git이 무시하고 그 안의 무엇도 추적하지 않음 | 깊이와 관계없이 패키징된 앱이 든 `bundle` 폴더와 `cargo-timings` |
| Go 모듈 캐시, npm 다운로드 캐시 | 폴더가 있음 | npm의 `_npx` |
| Rust 툴체인 | rustup 기본값과 override가 가리키지 않고, `Library`와 `.local` 같은 도구 데이터 폴더를 뺀 홈 아래 아홉 단계까지의 툴체인 파일도 가리키지 않음 | `stable`, 직접 이름 붙인 툴체인 |
| 이전 JetBrains IDE 캐시 | 같은 IDE의 더 새로운 버전에 캐시 폴더가 있음 | `LocalHistory`, AI 기록, 설정, 그 밖의 모든 하위 폴더 |
| 큰 폴더 | 제안하지 않음. report-only임 | 전부 |

## 보고

- 제안하는 종류마다 되찾는 데 드는 비용을 밝힌다. 전체 재빌드, 새 다운로드, 재색인 중 하나다. 찾아본 폴더 밖의
  프로젝트가 지운 툴체인을 쓰면 rustup이 다시 설치한다.
- 큰 폴더는 따로 제목을 두고 크기순으로 20개까지만 나열한다. `du`는 APFS clone을 여러 번 세므로 지워도 더 적게 확보될 수 있다고
  밝힌다. 목적이 같은 폴더는 한 행으로 묶는다.
- 큰 폴더마다 이름, 날짜, 파일이 보여 주는 것과 사용자가 확인해야 할 것을 적는다. 쓰는 프로세스가 없다는 이유로 안전하다고 하지
  않는다. 프로세스가 없는 폴더에도 하나뿐인 결과가 들어 있을 수 있다.
- 큰 폴더를 손으로 삭제하지 않는다. 사용자가 삭제를 요청하면 먼저 무엇이 들었는지, 프로세스나 열린 티켓이 아직 쓰는지, 내용을 다시
  만들 수 있는지 확인하고, 묻기 전에 그 결과를 보고한다.
- Docker 이미지, 시뮬레이터, 휴지통은 그것을 관리하는 도구를 알려 주고 사용자가 직접 실행하게 한다.
