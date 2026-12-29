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

### 두 시점의 관측값 비교

[Quant 비교 모듈](../palamedes_sdk/quant_research.py)은 한 대상과 지표의 수정 이력을
사용합니다. 투자 커널의 `InvestmentLedger`를 쓰는 호스트에서는 근거 ID로 원래의
`(quant_outcome, collection_receipt)` 쌍을 반환하는 `resolve(evidence_id)`를
제공합니다. 아래 날짜는 [연동 시험](../tests/integration_quant_research.py)의 예시와 같습니다.

```python
from palamedes_sdk.quant_research import (
    compare_quant_observations, comparison_observations, metric_samples_from_ledger,
    verify_quant_comparison,
)

query = dict(metric="stock", subject="COPPER", baseline_at="2026-01-01T00:00:00Z",
             current_at="2026-01-02T00:00:00Z", cutoff="2026-01-03T00:00:00Z")
samples = metric_samples_from_ledger(ledger, resolve, **query)
receipts = []
result = compare_quant_observations(samples, record=receipts.append, **query)
verify_quant_comparison(result, samples, **query)
```

원장을 읽을 때는 조회 중 기록이 바뀌지 않았는지, 지표와 근거가 언제 등록됐는지
확인합니다. 원장을 쓰지 않는 호스트는 `MetricSample(point.to_dict(), quant_outcome,
collection_receipt)` 목록을 직접 전달할 수 있습니다. 두 날짜의 수정본을 모두 전달하세요.
최신 값만 조회하면 판단 시점에 실제로 사용할 수 있었던 이전 값이 빠질 수 있습니다.

기준 시각까지 공개와 수집이 모두 끝난 수정본만 선택합니다. 두 관측값의 출처와 단위,
통화가 일치해야 합니다. `result.output`에는 두 관측값을 담고, 현재 값에서 기준값을 뺀
차이를 원래 단위의 십진수 문자열로 표시합니다. 두 근거 ID는 `result.receipt`에 따로
기록합니다. 비교 결과를 직접 관찰한 사실로 내보낼 수 없습니다. 전달받은 이력만
비교하므로 원본 자료에 누락이 없는지는 확인할 수 없습니다.

시각은 `2026-01-03T09:00:00+09:00`처럼 시간대와 함께 기록합니다. 이 시각을
기준으로 삼으면 `2026-01-03T00:00:00Z`에 도착한 수정본은 비교에 포함할 수
있습니다. 1나노초 뒤인 `2026-01-03T00:00:00.000000001Z`에 도착한 수정본은
제외합니다. Palamedes는 전달받은 초의 소수점 이하 자릿수를 모두 비교합니다.
호스트가 기록하기 전에 반올림하거나 버린 자릿수는 복원할 수 없습니다.

### 저장한 자료로 비교 다시 실행하기

투자 호스트는 기준 시각에 사용할 수 있던 수정 이력과 조회 조건을 한 파일에
저장할 수 있습니다. 위의 `samples`와 `query`를 함께 사용합니다. 기준 시각을 바꾸면
원래 이력에서 입력을 다시 만드세요. 이 파일에는 원본 저장 위치와 출처 정보가
들어갈 수 있으므로 투자 호스트 안에서만 보관합니다.

```python
from pathlib import Path
from palamedes_sdk.local_files import write_new_json
from palamedes_sdk.quant_research import quant_comparison_input

write_new_json(Path("input.json"), quant_comparison_input(samples, **query))
```

```sh
palamedes quant-compare --input input.json --output report.json
palamedes quant-verify --input input.json --report report.json
```

첫 명령은 두 관측값과 차이를 출력하고 비교 결과와 실행 기록을 함께 저장합니다.
두 번째 명령은 모델 호출이나 DB 접속, 원본 파일 조회 없이 입력 파일만으로 비교를
다시 실행합니다. 자료를 누가 제공했는지, 이력이 빠짐없이 들어 있는지는 호스트가
확인해야 합니다.

원문 두 건을 공유할 권한이 있으면 아래 첫 명령으로 새 파일에 저장합니다.
두 번째 명령은 보관한 원문을 같은 조건으로 다시 계산한 결과와 대조합니다.

```sh
palamedes quant-verify --input input.json --report report.json --export-evidence pair.json
palamedes quant-verify --input input.json --report report.json --evidence pair.json
```

기획에는 `planning-brief --evidence pair.json`으로 원문 묶음만 전달합니다. 저장된
기획은 `planning-verify`에 기획 결과와 실행 기록, `--evidence pair.json`을 함께
지정하면 원문과 인용 순서까지 대조합니다. 서로 다른 기준 시각에 같은 원문이 선택될
수 있으므로 기준 시각을 확인하려면 Quant 입력과 비교 결과도 보관하세요. 출력에는
항상 새 경로를 사용합니다. 같은 키를 중복해서 쓴 JSON은 읽지 않습니다.

### 여러 원문을 기획에 인용하기

`comparison_observations`는 같은 시점과 수정 이력으로 비교를 다시 실행한 뒤 기준값과
현재 값에 해당하는 관찰 두 건을 순서대로 반환합니다. 두 원문을 공유할 권한이 있을 때만
기획에 전달하세요. 아래 코드는 위 예제의 `result`, `samples`, `query`를 사용합니다.

```python
from pathlib import Path
from palamedes_sdk.local_files import write_new_json

pair = comparison_observations(result, samples, **query)
write_new_json(Path("observations.json"), pair.to_dict())
```

`generate_planning_brief(..., evidence=pair)`로 직접 전달하거나 CLI에서
`--evidence observations.json`을 지정합니다. 별도 관찰 파일이라면
`--evidence baseline.json --evidence current.json`처럼 반복하세요. 기획은 원문마다
`observed` 항목 하나에 해당 ID만 인용합니다. 차이와 해석은 묶음에 포함되지 않습니다.
기획에 전달하는 관찰은 최대 24건이고 ID와 원문은 각각 1,600자까지 허용합니다.
전달할 관찰 목록을 공백 없이 UTF-8 JSON으로 인코딩한 크기는 96,000바이트 이하여야 합니다.

여러 출처를 받는 모듈은 `consumes_observation_set=True`로 선언합니다.
`ObservationSet.receipts()`는 공통 조상 기록을 한 번만 반환합니다. 이 목록을
`parents`에 저장하고 소비 모듈의 실행 기록도 보관하세요. `palamedes-module/2`는
`parent_ids` 순서로 원문을 대조합니다. 단일 출처에는 기존 `parent_id`를 씁니다.
기획 검증은 각 원문과 기록을 대조합니다. 비교 시점과 계산을 다시 확인할 때는
원본 이력으로 `verify_quant_comparison`을 실행하세요.

### 모듈 실행 기록 공유하기

관찰을 전달할 때는 해당 실행 기록과 모든 상위 기록이 함께 넘어갑니다. 호스트 메모,
모델 응답, 저장 경로는 `receipt_id`를 키로 삼아 로컬에 따로 보관하세요. 기록 하나에라도
정의되지 않은 필드가 있으면 전달을 중단합니다. 다시 검증할 때는 모듈이 처음 발급한
기록을 사용하세요.

두 버전 모두 기법 이름을 `terms` 목록에 담습니다. 빈 목록도 허용합니다.
검토 단계를 다시 확인할 때는 선택한 기법을 원래 지침과 대조합니다.
관찰을 공유하려면 `observation_fields`와 `observation_id`가 모두 있어야 합니다.
`input_checks`에는 검사 이름만 넣습니다. 지문은 발급 당시의 64자리 소문자 16진수 값을
유지하세요. 검토 기록이 있으면 `module_prompt_id`도 그대로 둡니다. 기록의 발급 주체와
식별자·이름·원문의 공유 권한은 호스트가 확인해야 합니다.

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
