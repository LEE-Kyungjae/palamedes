# 운영 레퍼런스

<p align="center">
  <a href="operations-reference.md">English</a> · <strong>한국어</strong>
</p>

## 명령 그룹

```text
plan, replan                 방향 생성과 수정
evidence, hypothesis         주장과 불확실성 기록
view, inquiry, encounter     관점 변화 보존
probe                        학습을 만드는 개발 단계 등록
observe, watch               제한된 작업공간 신호 수집
qa, validate, health         상태와 계약 품질 검사
history, restore             revision 확인과 복원
chat                         provider 기반 cognition 실행
workspace                    저장소 등록과 선택
```

전체 옵션은 `palamedes --help` 또는 `palamedes <command> --help`로 확인합니다.

## Fingerprint와 동시성

쓰기 가능한 모든 계획에는 fingerprint가 있습니다. Client는 상태를 바꿀 때 예상
fingerprint를 제공해야 합니다. 불일치는 덮어쓰기 허가가 아니라 conflict입니다. 최신
계획을 다시 읽고 변경이 여전히 타당할 때만 retry해야 합니다.

## Restore

Restore는 복원 가능한 과거 상태에서 새 revision을 만들며 중간 역사를 삭제하지
않습니다. 복원 전에 대상을 preview하고 반환된 새 fingerprint를 보존하세요.

## 저장소

기본 state root는 선택한 작업공간의 `.palamedes/`입니다. revision, event, mission,
observation과 워크플로별 store를 포함합니다. 일관성은 `palamedes health`와
`palamedes storage`로 검사합니다.

## HTTP API

```bash
python3 palamedes_server.py --host 127.0.0.1 --port 8787
```

```text
GET  /plan /qa /health /cycle /history /validate /tools
POST /plan /evidence /replan /restore/preview /restore
POST /tools/<tool_name>
POST /tools/execute
POST /agent/act
```

현재 실행 가능한 표면은 server의 `/tools` 응답을 기준으로 합니다.

## 개발 검증

```bash
make compile
make test
make scaffold-test
make schema-check
make package-check
make check
```

`make package-check`는 기획·SDK 코드에서 직접 가져오는 Palamedes 모듈이
`pyproject.toml`의 배포 목록에 있는지 검사합니다. 함수 안에서 가져오는 모듈도
추적합니다. Python 3.11 이상을 쓰거나 이전 버전의 개발 환경에 `tomli`를 설치하세요.
설치에 필요한 스키마, 규격, 정책 문서와 계약 검사 사례는
`scripts/core_contracts.txt`에 나열합니다. wheel을 지정하면 Python 코드와 계약
파일의 목록과 내용을 원본과 대조합니다. 누락, 중복, 변경, 예상 밖의 데이터 파일이
있으면 검사가 실패합니다.

```bash
make package-check WHEEL=dist/palamedes-0.6.0-py3-none-any.whl
```

설치 후에는 저장소 밖에서 `palamedes schema --check`와
`palamedes conformance --in-process`를 실행하세요. 두 명령은 패키지에 포함된
계약을 읽습니다. `palamedes schema`는 JSON을 출력합니다. 원본 파일을 갱신하는
`schema --write`는 소스 작업 폴더에서 실행합니다.

팀 원장은 기본 패키지에서 `palamedes_sdk._team_cognition`으로 설치됩니다.
독립 실행용 `palamedes-agents` 패키지는 따로 설치할 수 있습니다. 문자열로 지정하는
동적 임포트와 호스트 연결은 설치한 환경에서 해당 명령을 실행해 확인하세요.

## 계약 문서

- [안정성 등급](../STABILITY.md)
- [계약 버전 정책](../CONTRACT_VERSIONING.md)
- [기여 가이드](../CONTRIBUTING.md)
- [Plan schema](../schemas/plan.schema.json)
- [SDK client](../palamedes_sdk/client.py)

운영 명령은 로컬 Palamedes 상태를 변경할 수 있습니다. Host가 명시적으로 호출하지 않는
한 실행 에이전트와 외부 시스템은 Palamedes 권한 밖에 있습니다.
