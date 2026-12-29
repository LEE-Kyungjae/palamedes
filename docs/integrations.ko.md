# 통합

<p align="center">
  <a href="integrations.md">English</a> · <strong>한국어</strong>
</p>

Palamedes는 실행 에이전트보다 upstream에 위치합니다. Host가 process lifecycle,
credential, side effect, 승인과 delivery 권한을 유지합니다.

## 통합 표면

| 표면 | 용도 |
| --- | --- |
| CLI | 로컬 사람·에이전트 워크플로 |
| HTTP API | 언어 중립 plan-state 접근 |
| Python client | 편의 메서드와 retry 동작 |
| Agent wrapper | 제한된 mission drafting과 handoff |
| Reference adapter | 실험적 host 패턴 |

## HTTP server

```bash
python3 palamedes_server.py --host 127.0.0.1 --port 8787
```

읽기 endpoint에는 `/plan`, `/qa`, `/health`, `/cycle`, `/history`, `/validate`,
`/tools`가 있습니다. 쓰기에는 `/plan`, `/evidence`, `/replan`, restore와 generic tool
실행이 있습니다. 안전한 쓰기는 현재 fingerprint를 사용해 오래된 상태를 거부합니다.

## Python client

```python
from palamedes_sdk import PalamedesClient

client = PalamedesClient("http://127.0.0.1:8787")
cycle = client.get_cycle(history_limit=5)
updated = client.update_plan({"goal": "검증된 agent layer 출시"})
```

Client는 stale-write 처리, refresh-and-retry, 쓰기 후 cycle snapshot, restore,
idempotency key와 선택적 health gate를 지원합니다.

## Host 책임

1. 출처와 경계가 명확한 context를 제공합니다.
2. 계획 identity와 실행 identity를 분리합니다.
3. delivery 전에 명시적 승인을 요구합니다.
4. 귀속을 성급히 단정하지 않고 관찰 가능한 outcome을 반환합니다.
5. fingerprint conflict와 restore 계보를 존중합니다.

## 로컬 모듈과 기획 근거

[오프라인 예제](../examples/verified_planning.py)는 가상의 재고 한 건을 DataGround의
수집 기록 검증기와 투자 분석 어댑터로 처리합니다. Python 3.11 이상과 투자 분석 패키지의
의존성이 설치된 환경에서 Palamedes 저장소를 기준으로 실행하세요. 첫 명령의 두 저장소
경로는 로컬 위치에 맞춰 바꾸면 됩니다. 수집 단계에서만 두 저장소를 불러옵니다.
기획 단계는 고정 응답을 사용하므로 모델이나 데이터베이스가 필요하지 않습니다.

```bash
run="$(mktemp -d)"
PYTHONPATH=.:../dataground/api/app/services:../laplaces-demon/src \
  python3 examples/verified_planning.py collect "$run/observation.json"
PYTHONPATH=. python3 examples/verified_planning.py plan "$run/observation.json" "$run/plan"
python3 palamedes.py planning-verify --mission "$run/plan/mission.json" \
  --generation "$run/plan/generation.json" --receipt "$run/plan/receipt.json"
```

검증 결과의 `domains`에 `collection`, `quant`, `planning`이 차례로 나오고 `valid`가
참이면 통과입니다. 예제의 초안은 인용이 빠져 있습니다. 수정안은 검증된 원문과 ID를
관찰 항목 한 곳에 인용합니다. 새 출력 경로를 지정하고 `collect`에
`--cutoff 2026-01-03T00:04:59Z`를 추가하면 수집 1초 전에는 자료를 사용할 수 없어 실패합니다.

각 [모듈](../palamedes_sdk/modules.py)은 분야별 기법과 실행 함수, 검증 함수를 제공합니다.
검증 함수는 근거 ID를 튜플로 반환하거나 예외를 발생시킵니다. 호스트는 `record`로 실행
기록을 순서대로 저장합니다. 생산 모듈이 `observation_fields=("evidence_id", "claim")`을
지정하면 `outcome.export_observation(parents=receipts[:-1])`으로 근거 ID, 관찰 문장,
실행 기록만 전달할 수 있습니다. 원본 행과 저장 경로는 생산 모듈에 남습니다. 호스트가
문장과 ID의 공유 권한을 확인해야 합니다. 예제는 메타데이터를 대조합니다. 원본 파일의
내용과 발급 주체의 신원은 호스트에서 확인합니다.

설정한 모델을 쓰려면 `planning-brief --evidence`에 관찰 파일을 지정하세요. `--output`은
새 경로로 지정하고 명령이 출력한 JSON을 `planning-verify`의 실행 기록으로 저장합니다.
모델은 초안과 수정 단계에서 관찰 문장을 받습니다. 이 모드에서는 전달한 관찰만 근거로
인정하며 나머지 주장에는 검증 방법을 적어야 합니다. 오프라인 검증은 로컬 기록의 일치
여부를 확인하며 실행 권한을 부여하지 않습니다.

기획 모듈은 기본으로 로컬 기법을 최대 세 개 고르고 모델을 두 번 호출합니다.
`--expert-domain quant --expert-domain collection`으로 두 분야를 추가할 수 있습니다.
`--expert-catalog`에는 신뢰하는 UTF-8 TSV 파일을 지정합니다. 열 순서는 `domain`,
`term`, `cues`, `action`, `check`, `source`이며 검색어는 `|`로 구분합니다.
`--expert-depth 0`은 보강을 끕니다. 일치하는 기법이 있으면 깊이 2, 3, 4에서 총 6회,
7회, 8회를 호출합니다. 수정과 재검토를 한 차례 진행하면 두 번 더 호출합니다.
`--max-calls`로 전체 호출 횟수를 제한할 수 있습니다.

기획 모듈 버전 2는 모델의 단계별 응답을 `expert_stages`에, 각 단계의 입출력 지문을
`expert_review.calls`에 저장합니다. 공통 원문의 지문은 `expert_review.request_id`에
있습니다. 원문까지 대조하려면 `--mission`을 지정하세요. 후보별 누락 용어는
`expert_review.candidates`에, 채택된 지시문을 만든 단계는 `selected`에 표시합니다.
버전 1 기록도 읽을 수 있지만 단계별 지문은 없습니다. 원어가 남아 있는지만으로는
기획안이 해당 기법을 올바르게 적용했는지 판단할 수 없습니다.

### 전달된 원본 파일 확인

[호스트 연동 검사](../tests/integration_stored_capture.py)는 임시 폴더에 합성 자료를
만들고 DataGround 리더로 읽습니다. Python 3.11 이상과 PyMongo, 투자 커널의 의존
패키지가 필요합니다. `PYTHONPATH`에 Palamedes 저장소, DataGround의 `api`와
`api/app/services`, 투자 저장소의 `src`를 포함하세요.

아래 예제는 등록된 필드가 있는 JSON 파일을 확인합니다. 저장소 연결 정보와 필드
선택자는 호스트에 등록된 값을 씁니다. JSON 객체를 전달할 때 ID는 문자열로,
시각은 시간대를 포함해 표기합니다.

```python
from functools import partial
from app.services.artifact_json_preview import field_selection
from app.services.stored_artifact_reader import ReadBudget, StoredArtifactReader
from capture_evidence_verifier import verify_capture_artifact_link
from investment_intelligence.adapters.dataground import DataGroundEvidenceAdapter
from palamedes_sdk.dataground_artifacts import StoredArtifactCheck, bind_file_delivery
from palamedes_sdk.evidence_modules import capture_to_quant

reader = StoredArtifactReader(connection)
check = StoredArtifactCheck(
    partial(reader.verify, budget=ReadBudget()),
    partial(field_selection, registered_fields),
)
result = capture_to_quant(
    capture, bind_file_delivery(artifact, delivery), row, cutoff=decision_time,
    verify_link=verify_capture_artifact_link, from_capture=DataGroundEvidenceAdapter.from_capture,
    record=receipts.append, stored_artifact=check, capture_record=original_record,
)
```

DataGround가 스테이징 전에 레코드 전체로 `content_hash`를 만들었다면 당시 레코드를
그대로 `capture_record`에 넘깁니다. Palamedes는 레코드 지문과 파일 목록에 등록된
체크섬을 따로 검증합니다. 연결 검사에는 레코드 지문을 뺀 파일 참조 정보를 넘기며,
검사가 실패하면 변환을 중단합니다. `content_hash`가 파일의 지문이면
`capture_record`를 생략합니다.

전달 기록에는 전달 완료 상태, 파일명, 양수인 바이트 수, URI, SHA-256,
`metadata_committed_at`이 필요합니다. 시각과 이용 범위를 검사한 뒤에만 리더를
호출합니다. Quant는 수집 시각과 전달 기록 확정 시각 중 늦은 쪽을 사용합니다.
JSON은 `symbol`, `claim`, `event_time`, `known_at`과 입력에 있는 값, 단위, 통화,
수정본, 인용 위치의 선택자를 등록합니다. 선택한 행을 검증할 수 없으면 변환을
중단합니다. 다른 파일은 필드 선택자를 생략합니다.

실행 기록의 `input_checks`에 통과한 검사 이름이 남습니다. 파일 바이트가 일치해도
문서 속 주장의 진위는 알 수 없습니다. 필드 검사는 저장한 행과의 일치 여부까지만
확인합니다. 관찰을 전달할 때 원본 미리보기, 저장 경로, 연결 설정은 기획에 보내지 않습니다.

### 한 묶음에서 수집 재시도 구분하기

출처 안에서 같은 자료를 계속 가리키는 레코드 ID를 쓰고 `row["revision"]`에
수정 버전을 명시합니다. `source_id`, `record_id`, `revision`에는 앞뒤 공백이 없는
문자열을 넣습니다. 빈 문자열은 허용하지 않습니다. 세 값을 따로 비교하므로 ID에
구분자가 있어도 다른 키와 섞이지 않습니다. 정정본에는 새 버전을 지정하세요.

```python
from palamedes_sdk.capture_batch import CaptureSubmission, capture_batch_to_quant

item = CaptureSubmission(record_id, capture, bind_file_delivery(artifact, delivery), row,
                         capture_record=original_record)
batch = capture_batch_to_quant(
    [item, item], cutoff=decision_time, verify_link=verify_capture_artifact_link,
    from_capture=DataGroundEvidenceAdapter.from_capture, record=receipts.append,
    stored_artifact=check,
)
assert len(batch.evidence_ids) == 2 and len(batch.by_evidence) == 1
outcome, source = batch.by_evidence[batch.evidence_ids[0]]
```

한 번에 처리할 자료를 묶어 넘기면 완전히 같은 입력은 한 번만 검증하고 변환합니다.
집계에는 `by_evidence`를 쓰고, 원래 입력 순서대로 결과를 찾을 때는 `evidence_ids`를
씁니다. 두 값은 호스트에서 보관합니다. 공유가 허용된 관찰은
`outcome.export_observation(parents=[source])`로 전달합니다.

같은 키에 수집 기록이나 사용 목적 등 내용이 서로 다르면 호스트를 호출하기 전에
중단합니다. 필요한 경우 항목마다 `capture_record`와 `use`를 지정하고 묶음에 이용권
검사 함수를 넘기세요. 검사 중에 실패하면 이미 남긴 개별 기록은 보존하고 묶음 결과는
반환하지 않습니다. 다시 호출하면 파일 상태와 이용권을 포함해 처음부터 검사합니다.

### 이용권이 필요한 자료

Quant 모듈은 변환 전에 선택한 원본과 행 번호, 스테이징 위치, 시각 순서를 대조합니다.
수집 기록의 `license_policy`가 `entitlement:<id>` 형식이면 투자 커널의 이용권 검사
함수와 사용 목적도 필요합니다. 원장에 이용권을 등록한 호스트에서 아래처럼 자료 사용
시각과 판단 기준 시각을 각각 지정합니다.

```python
from functools import partial
from capture_evidence_verifier import verify_capture_artifact_link
from investment_intelligence.adapters.dataground import DataGroundEvidenceAdapter
from palamedes_sdk.evidence_modules import capture_to_quant
from investment_intelligence.data_entitlement import require_data_entitlement

use = dict(provider=provider, dataset_id=dataset_id, purpose="automated_research", as_of=use_time)
result = capture_to_quant(
    capture, artifact, row, cutoff=decision_time, verify_link=verify_capture_artifact_link,
    from_capture=DataGroundEvidenceAdapter.from_capture, record=receipts.append,
    use=use, require_entitlement=partial(require_data_entitlement, ledger),
)
```

검사 함수가 일치하는 이용권을 반환해야 합니다. 등록되지 않았거나 만료됐거나 사용 범위를
벗어난 경우 변환을 중단합니다. 이 검사 함수를 거친 결과는 로컬에서만 사용하며
`export_observation`으로 내보낼 수 없습니다. 다른 형식의 정책은 호스트에서 사용 권한과
공유 범위를 확인해야 합니다.

## Custom cognition provider

Provider 선택은 registry 기반입니다. Host는 CLI parser를 만들거나
`provider_from_config`를 호출하기 전에 `ProviderRegistration`을 등록해 cognition
cycle을 수정하지 않고 새 provider를 추가할 수 있습니다.

```python
from palamedes_chat import (
    ProviderCapability,
    ProviderRegistration,
    register_chat_provider,
)

register_chat_provider(
    ProviderRegistration(
        capability=ProviderCapability(
            name="company-llm",
            transport="internal-gateway",
            default_model="reasoner-v1",
            supports_streaming=True,
            supports_usage=True,
            structured_json_mode="prompt_validated",
            credential_kind="workload_identity",
        ),
        factory=lambda config: CompanyProvider(config),
        health=lambda config: {
            "provider": "company-llm",
            "status": "ok",
            "credential_hint": "workload identity",
        },
    )
)
```

Provider object는 `stream(messages)`를 구현하고 안정적인 `provider_name`, `model`, 선택적
`last_usage`를 제공합니다. Capability metadata는 `provider_capabilities()`로 확인할 수
있습니다. Provider 등록은 tool, delivery 또는 decision 권한을 부여하지 않습니다. 새
provider도 기존 validator에 제한된 cognition output만 공급합니다.

## 상세 가이드

- [AgentScope 통합](integration-agentscope.md)
- [Agent team 통합](integration-agent-teams.md)
- [Agents bootstrap](palamedes-agents-bootstrap.md)
- [Agent skills](palamedes-agents-skills.md)
- [Pre-planner contract](palamedes-pre-planner-contract.md)
- [Reference agent pattern](reference-agent-patterns.md)
- [Python SDK](../palamedes_sdk/client.py)
- [TypeScript consumer](../palamedes_reference_consumer.ts)
- [Kernel adapter 예제](../examples/palamedes_kernel_adapter.py)
- [Planner host 예제](../examples/palamedes_planner_host.py)

[STABILITY.md](../STABILITY.md)에 별도 표시가 없으면 reference 표면은 실험적입니다.
