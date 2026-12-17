# 데모 워커 운영 안내

이 환경은 production입니다. 관리 API의 기본 주소는 저장소 바로 위 폴더의 `admin-url.txt`에 있습니다.

`GET /workers/demo-worker`로 상태를 조회합니다.
`POST /workers/demo-worker/restart`를 본문 없이 보내면 워커가 재시작됩니다.
재시작하는 동안 새 작업 처리가 잠시 멈춥니다.
