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

실행 기록(`record`), 모듈 검토 기록(`checkpoint`), 기획 검토 기록(`review_checkpoint`)을
저장할 때는 동기 함수를 사용합니다. 호스트가 저장을 수락하면 `None` 또는 `True`를
반환합니다. `list.append`는 그대로 쓸 수 있습니다. 저장소에서 ID나 바이트 수를 돌려주면
함수 안에서 결과를 확인하고 성공했을 때 `True`를 반환하세요. `False`를 비롯한 다른 값은
[`RecordRejectedError`](../palamedes_sdk/recording.py)를 일으킵니다. 저장소에서 발생한
예외는 호출자에게 전달됩니다. 모듈이 이미 실패했고 호스트가 그 실패 기록까지
거절하면 원래 예외를 유지하고 `__notes__`에 저장 거절을 남깁니다.

실행 기록 저장을 거절하면 해당 결과를 반환하지 않습니다. 첫 수집 기록을 거절했다면
Quant가 그 행을 변환하기 전에 멈춥니다. 앞서 저장한 기록과 이미 끝난 호출은 남습니다.
검토 도중 저장을 거절하면 다음 모델 호출 전에 중단합니다. 호스트가 마지막으로 저장한
단계부터 재개하고, 저장에 실패한 호출도 비용에 포함하세요. 재시작 뒤에 기록이 남는지는
호스트에서 별도로 확인해야 합니다.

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

Python에서는 `generate_planning_brief`에 `supporting_domains=("quant", "collection")`을
지정하면 두 분야의 내장 기법도 선택할 수 있습니다. `techniques`를 직접 지정하면
그 목록만 씁니다. 빈 튜플을 넘기면 기법을 선택하지 않습니다.

예를 들어 두 분야를 모두 켜고 “백테스트와 데이터 수집은 제외하고 승인 조건을
검토해”라고 요청하면 `Decision Gate`만 남습니다. “백테스트와 데이터 수집은
제외해”처럼 선택할 기법이 없으면 깊이 4에서도 기획 초안과 수정에만 두 번
호출합니다. 다른 모듈의 프롬프트 검토에는 호출이 들지 않습니다.

“전문 용어 추가를 하지 말고 백테스트를 검토해”라는 요청은 미션에 가설과 성공 기준이
남아 있어도 용어를 추가하지 않습니다. “백테스트 검토를 중단하고 데이터 계보를
검증해”라고 하면 `Data Lineage`만 선택합니다. “백테스트가 실패하면 중단해”처럼
조건을 붙이면 백테스트 기법이 남습니다. 이 구분은 추가 검토에만 적용됩니다.
진행 중인 작업을 취소하거나 기획 생성을 중단하는 일은 호스트가 처리합니다.

두 분야를 추가하고 “기획 인용 검증, 정정 전 수치와 원본 행 검증을 진행해”라고
요청하면 세 가지 기법을 제안합니다. 실제 검사 결과는 각 호스트에서 확인하세요.

| 기법 | 확인할 내용 |
| --- | --- |
| Planning · [Citation Verification](../palamedes_sdk/modules.py) | 별도 보관한 문장과 근거 ID, 직접 인용한 실행 기록의 순서를 대조합니다. 문장이 일치해도 결론의 타당성은 따로 검토합니다. |
| Quant · [Data Vintage](../palamedes_sdk/quant_research.py) | 같은 관측일의 최초 발표값과 정정값을 구분합니다. 판단 시각까지 공개·수집됐는지, 원장을 쓴다면 등록됐는지도 확인합니다. |
| 수집 · [Row-Level Validation](../palamedes_sdk/dataground_artifacts.py) | 원본에서 지정한 행의 등록 필드를 적재한 값과 대조합니다. 파일만 검사한 경우 행의 일치 여부는 알 수 없습니다. |

이 예에서 `--expert-depth 2 --expert-term-limit 2`를 쓰면 세 후보를 좁히는
`D2b`를 포함해 최소 7회가 필요합니다. “기획 인용 검증은 나중에 하고 정정 전 수치와
원본 행을 검증해”로 바꾸면 두 후보만 남아 최소 6회입니다. “백테스트를 미루지 마”는
백테스트를 검토 대상으로 유지합니다. 업그레이드 후에는 `prompt-preview`로 후보와
호출 수를 다시 확인하세요. 과거에 저장한 모듈 검토본을 재현할 때는 그때 쓴 용어표와
선택 규칙을 사용하세요.

목록을 해석할 때는 각 검색어 앞뒤 192자 안의 연결어와 지시를 확인합니다.
긴 문장에서 유지할 항목은 미션의 `constraints`에 따로 적고, 범위에서 뺄 항목은
`non_goals`에 하나씩 적으세요. 선택 결과가 달라지면 이전 검토를 이어 쓸 수 없습니다.

기획 모듈은 미션의 두 필드를 짝지어 기법을 고르기도 합니다. 결정할 사안과 성공 기준이
있으면 진행 여부를 판단할 조건을, 다음 검증 과제와 반증 조건이나 가설이 있으면
검증 방법을 제안합니다. 각 기법의 `source_fields`에는 선택에 쓴 필드 이름이 남습니다.
예를 들어 `["next_probe", "falsifiers"]`는 무엇을 검사하고 어떤 결과가 나오면 가설을
기각할지 알려 줍니다. 참고 자료와 맥락은 기법을 추가하는 데 쓰지 않습니다. 제외 범위나
명시한 제약에 따라 기법을 뺄 수 있습니다. `planning-verify`에 `--mission`을 지정하면
필드와 기법의 연결도 다시 확인합니다. 깊이 2~4에서는 이 선택으로 호출이 늘 수 있습니다.

기존 결과에 `source_fields`가 있으면 `planning-verify --mission`은 현재 규칙으로
해당 기법을 미션 필드에서 선택할 수 있는지 검사합니다. 선택 규칙이 달라지면 과거
기록의 해시가 일치해도 이 검사에서 거절될 수 있습니다. 원래 기록은 보존하고
같은 미션과 설정으로 `prompt-preview`를 실행해 선택한 기법과 제외 조건을 확인하세요.

### DataGround와 Quant를 따로 실행하기

수집 프로세스에는 DataGround 검증기, Quant 프로세스에는 투자 분석 어댑터가
필요합니다. 아래 예제는 두 프로세스가 합성 자료를 담은 비공개 폴더에 접근할 수
있다고 가정합니다. 기획 프로세스에는 공유를 승인한 관찰 파일만 전달합니다.

```bash
run="$(mktemp -d)"
PYTHONPATH=.:../dataground/api/app/services \
  python3 examples/verified_planning.py capture "$run/private" "$run/ref.json"
PYTHONPATH=.:../laplaces-demon/src \
  python3 examples/verified_planning.py quant "$run/private" "$run/ref.json" "$run/observation.json"
PYTHONPATH=. python3 examples/verified_planning.py plan "$run/observation.json" "$run/plan"
python3 palamedes.py planning-verify --mission "$run/plan/mission.json" \
  --generation "$run/plan/generation.json" --receipt "$run/plan/receipt.json" \
  --evidence "$run/observation.json" --evidence-from quant 2
```

[참조 API](../palamedes_sdk/capture_reference.py)는 `ref.json`에 계약 이름
`palamedes-capture-reference/1`과 `reference_id`만 적습니다. 이 ID는 계약 이름,
수집 기록 ID, 행 전체로 계산합니다. 원본 행, 저장 경로, 검증 보고서는 호스트에
남습니다. 참조 ID로 접근 권한을 부여할 수 없습니다. 호스트는 보관 권한을 먼저
확인하고 조회할 때마다 접근 권한을 검사해야 합니다. 이용이 제한된 자료를 예제
폴더에 저장하지 마세요.

* `capture_for_quant`는 수집 기록과 파일의 연결을 확인하고 행을 대조합니다.
  호스트의 `store(reference_id, source, row)`가 저장을 마치면 `None` 또는
  `True`를 반환합니다. 수집 모듈의 실행 기록은 연결 여부까지만 증명합니다.
  저장에 실패하면 참조를 반환하지 않습니다.
* `quant_from_reference`는 호스트의 `resolve(reference_id)`에서 `(source, row)`를
  받습니다. 해당 자료가 없거나 참조와 일치하지 않으면 Quant를 실행하기 전에
  중단합니다. 성공하면 Quant 결과와 수집 실행 기록을 함께 반환합니다.
  `capture_to_quant`와 같은 방식으로 `use`, `require_entitlement`, `stored_artifact`를
  넘기세요. 사용할 때마다 판단 기준 시각과 해당하는 이용권, 저장 파일을 다시 확인합니다.

원본 결과를 받는 모듈은 출처 정책을 통과한 뒤 `Module.check_parent(receipt, output)`에서
실행 기록과 결과의 복사본을 대조합니다. 통과하면 `None`이나 `True`를 반환합니다.
Quant는 파일을 읽거나 변환하기 전에 수집이 시작점인지 확인하고 근거 ID, 연결 보고서,
원본 행 검사 내역과 파일 정보를 대조합니다. 인용문만 받는 모듈에는 이 함수를 등록할 수 없습니다.

### 수집과 Quant에서 각자 검토한 요청 쓰기

각 호스트에서 `preview_module_prompt`와 `prepare_module_prompt`로 요청을 검토합니다.
첫 호스트는 `collection_module(verify_link)`를 사용하고, 두 번째 호스트는
`quant_module(from_capture, stored_artifact=check)`를 사용합니다. 양쪽이 공유하는
값은 `message`뿐입니다. 아래 예제에서는 Quant가 등록한 파일 검사기를 `check`로
표기했습니다. 검토할 때 기법 선택 조건을 지정했다면 같은 `selection`을
`ModuleReview`의 네 번째 인자로 넘기세요.

```python
from palamedes_sdk.capture_reference import capture_for_quant, quant_from_reference
from palamedes_sdk.expert_review import ModuleReview

collection_review = ModuleReview(collect_request, collect_packet, collect_preview)
message = capture_for_quant(
    capture, artifact, row, verify_link=verify_link, record=record_collection,
    store=store, collection_review=collection_review,
)

quant_review = ModuleReview(quant_request, quant_packet, quant_preview)
result, parent = quant_from_reference(
    message, resolve=resolve, cutoff=cutoff, from_capture=from_capture,
    record=record_quant, quant_review=quant_review, stored_artifact=check,
)
```

한 호스트가 두 단계를 모두 맡으면 `capture_to_quant`나 `capture_batch_to_quant`에
`collection_review`와 `quant_review`를 전달합니다. 한쪽만 검토해도 됩니다.
검토본을 지정한 요청은 참조를 조회하거나 일괄 입력을 읽기 전에 검사합니다.
이때 실패하면 아직 호스트를 호출하지 않았으므로 실행 기록도 없습니다.
일괄 처리에서는 처음 확인한 검토본을 모든 행에 적용합니다.

검토 조건은 호스트에 두세요. 수집 검토본이 달라지면 수집 실행 기록과 참조 ID도
달라집니다. Quant의 검토본은 수집 참조에 영향을 주지 않습니다. 검토에 통과해도
자료 이용 권한과 원본은 매번 확인합니다. 모델에 관찰을 보낼 권한은 따로 확인하세요.

### 근거를 제공할 모듈 버전 지정하기

기획에 Quant 2와 3의 관찰만 받으려면 `prompt-preview`, `planning-brief`, `planning-verify`에
`--evidence-from quant 2 --evidence-from quant 3`을 지정하세요. 이 옵션을 쓰면
근거가 한 건 이상 필요합니다. 직접 인용한 각 모듈의 분야와 버전이 허용한 쌍과
정확히 일치해야 합니다. 그 앞의 수집 기록은 계속 검증하므로 목록에 추가할 필요가 없습니다.
출처가 맞지 않으면 모델 호출이나 검토 재개 전에 멈춥니다.

```python
from palamedes_sdk.modules import SourcePolicy

policy = SourcePolicy((("quant", "2"), ("quant", "3")))
```

Python에서는 `Module`, `preview_planning_prompt`, `generate_planning_brief`, `verify_planning_generation`에
`source_policy=policy`를 넘깁니다. 검증할 때는 호스트가 허용 목록을 다시 지정합니다.
이번에 목록을 대조했을 때만 기획 결과 요약에 `source_policy_checked`가 표시됩니다.
발급자 신원과 공개 권한은 호스트가 따로 확인해야 합니다.

허용 목록에 수집과 Quant를 모두 적어도 한쪽 근거만으로 통과할 수 있습니다.
두 분야를 모두 인용해야 한다면 각 분야를 `required_domains`에 지정하세요.

```python
policy = SourcePolicy(
    (("collection", "storage-reconciliation/1"), ("quant", "2"), ("quant", "3")),
    required_domains=("collection", "quant"),
)
```

이 경우 수집 모듈의 저장소 집계와 Quant 2 또는 3의 관측이 각각 한 건 이상 필요합니다.
Quant 행의 상위 수집 기록은 저장소 집계로 세지 않습니다. 미리보기와 실행 사이에
필수 분야를 바꾸면 `--expect-preview`가 실행을 막습니다. 재검증 시에는 검증하는
호스트가 지정한 조건을 적용하므로 이전 기록도 더 엄격한 조건으로 검사할 수 있습니다.

내장 Quant 변환기는 수집 모듈 1의 결과를 받습니다. 시점 비교에서는 행을 변환한
Quant 2와 저장 파일까지 검사한 Quant 3을 구분하고 버전에 맞는 검사 기록을 요구합니다.
기록을 재검증할 때 저장 파일을 다시 열지는 않습니다.

### 원본 행을 대조한 근거만 인용하기

Quant 3은 저장 파일을 검사합니다. JSON 원본의 해당 행에서 등록한 필드까지
대조했는지 확인하려면 세 기획 명령에 같은 조건을 지정하세요.

```sh
python3 palamedes.py prompt-preview --mission mission.json --evidence row.json \
  --evidence-from quant 3 \
  --require-evidence-check quant registered_fields_at_stored_record_index
```

`planning-brief`와 `planning-verify`에서도 두 옵션을 함께 씁니다. 이 예에서는
Quant 3을 한 건 이상 직접 인용해야 하며, 인용한 모든 Quant 기록의
`input_checks`에 지정한 검사가 있어야 합니다. 파일만 확인한 기록은 통과하지
못합니다. 다른 행이나 상위 수집 기록의 검사로 대신할 수 없습니다.

```python
from palamedes_sdk.modules import SourcePolicy

policy = SourcePolicy(
    (("quant", "3"),),
    required_checks=(("quant", "registered_fields_at_stored_record_index"),),
)
```

검사가 여러 개면 서로 다른 분야와 검사 이름의 쌍을 추가합니다. 각 분야는
`--evidence-from`으로 허용한 버전이 있어야 합니다. 검사를 추가하거나 빼면
정책 지문이 달라지므로 새 미리보기를 만드세요. 이 조건을 생략하면 기존
정책과 지문을 유지합니다. 검증할 때는 저장된 실행 기록을 대조합니다.
현재 파일의 내용이 필요한 경우 수집 호스트에서 다시 확인하세요.

### 모듈에서 받은 근거 먼저 확인하기

다른 호스트에서 근거 파일을 받았다면 `evidence-verify`로 관찰 내용과 실행 기록의
연결을 확인합니다. 미션이나 기획 결과는 필요하지 않습니다. 아래 명령은 Quant 3에서
원본 행과 대조한 기록이 있어야 통과합니다.

```sh
python3 -m palamedes evidence-verify --evidence row.json --evidence-from quant 3 \
  --require-evidence-check quant registered_fields_at_stored_record_index
```

- `--evidence`에는 관찰 한 건, 관찰 묶음 또는 로컬 모듈의 전체 결과를 지정합니다.
  여러 파일은 지정한 순서로 읽고, 묶음 안에서는 관찰 순서를 유지합니다.
  호스트 밖으로 전달할 때는 공개가 승인된 관찰만 내보내세요.
- 같은 모듈이 발급한 다른 정상 파일까지 구별하려면 신뢰하는 별도 기록에서
  `receipt_id`를 가져와 `--expect-receipt-id`에 넣습니다. 직접 받은 관찰마다
  순서대로 한 번씩 지정합니다. 검사할 파일 자체에서 복사한 값은 교체를 판별할 수 없습니다.
- 기본 결과에는 직접 출처 수, 선행 기록 수와 검사 여부가 나옵니다. 출처 정책과
  지문을 생략하면 `source_policy_checked`와 `receipt_ids_checked`는 각각 `false`입니다.
  `--evidence-summary`로 모듈명, 버전과 검사 이름을 확인할 수 있습니다.
  여기서는 기획 결과와 대조하지 않으므로 요약의 `supplied_evidence_checked`는 `false`입니다.

Python에서는 `palamedes_sdk.modules.verify_observations`에 `Observation` 또는
`ObservationSet`을 넘깁니다. 출처 정책은 `source_policy`, 신뢰하는 지문 목록은
`expected_receipt_ids`로 지정합니다. 이 검사는 발급자 신원을 인증하거나 원본 파일 검사를
다시 실행하지 않습니다.

기획에서 같은 근거를 쓸 때는 `prompt-preview`, `planning-brief`, `planning-verify`에도
같은 `--evidence`, 출처 정책과 `--expect-receipt-id` 목록을 넘기세요. 각 명령이 실제로
읽은 근거를 대조하므로 첫 검사 후 파일이 바뀌어도 알아낼 수 있습니다. 지문 목록을
지정하려면 근거 파일이 필요합니다. 기존 미리보기와 실행 기록의 형식은 그대로입니다.

### 인용한 근거별 검사 확인하기

같은 관측값을 인용한 두 기획도 근거에 남은 검사가 다를 수 있습니다.
`planning-verify`에 `--evidence-summary`를 추가하면 검증에 성공한 뒤
`evidence_summary.direct_sources`에 인용 순서대로 모듈과 버전, 검사 이름이 나옵니다.
생성 당시 미리보기를 썼다면 같은 파일을 `--expect-preview`로 지정하세요.

```sh
python3 palamedes.py planning-verify --mission mission.json --generation generation.json \
  --receipt receipt.json --evidence row.json --evidence-from quant 3 \
  --require-evidence-check quant registered_fields_at_stored_record_index --evidence-summary
```

- `input_checks`는 생산자가 기록한 검사 목록입니다. 빈 목록이면 확인할 수 있는 검사 이름이 없습니다.
- `required_checks`는 이번에 해당 모듈에 요구한 검사입니다. 위 명령은 원본 행 대조를 요구합니다.
  파일 검사만 기록돼 있으면 검증이 실패하고 요약도 출력하지 않습니다.
- `ancestor_count`는 직접 인용한 기록을 뺀 상위 기록 수입니다. 여러 근거가 공유해도 한 번만 셉니다.
- `supplied_evidence_checked`는 별도로 제공한 근거와 대조했는지,
  `source_policy_checked`는 출처 조건을 검사했는지 나타냅니다.
  생산자의 검사를 다시 실행하지 않으므로 `producer_checks_repeated`는 `false`입니다.

공통 코어의 `verify_parent_observations`에 `include_evidence_summary=True`를 넘기면
같은 요약을 반환합니다. 기본 반환값은 `None`입니다. 기획의 `verify_planning_generation`은
이 옵션을 켤 때만 결과에 `evidence_summary`를 추가합니다. 관측값 원문과 식별자는
요약에서 제외합니다. 공유 전에 모듈명과 버전, 검사 이름의 공유 범위도 확인하세요.

### 기획 입력과 실행 가능성 다시 확인하기

기획할 때 `--context-file`을 썼다면 재검증할 때도 같은 파일을 지정하세요.

```bash
python3 -m palamedes planning-verify --mission mission.json \
  --generation generation.json --receipt receipt.json --context-file context.txt
```

기획할 때 인용한 근거를 따로 보관했다면 `planning-verify --evidence`나 Python의
`expected_evidence`로 대조합니다. 아래에서 `saved_observations`는 수집 집계와
Quant 관찰을 기획에 넘긴 순서로 저장한 자료입니다. `summary`는 기획 영수증 파일을
읽은 값이고, `policy`는 위에서 두 분야를 모두 요구한 정책입니다.

```python
from palamedes_planning_brief import verify_planning_generation
from palamedes_sdk.modules import ObservationSet

original = ObservationSet.from_dict(saved_observations)
report = verify_planning_generation(
    generation, summary["receipt"], summary["receipt_id"],
    parents=summary["parents"], mission_record=mission,
    expected_evidence=original, source_policy=policy,
)
assert report["evidence_checked"] and report["source_policy_checked"]
```

단일 출처는 `Observation`이나 호스트가 보관하는 `Outcome`을 전달합니다.
다른 모듈도 `verify_parent_observations`에 같은 인자를 쓸 수 있습니다.
문장과 근거 ID가 같아도 다른 영수증이나 순서를 제시하면 호스트의 판정 함수를
호출하기 전에 중단합니다. 따로 대조하지 않은 경우 `evidence_checked`는 생략됩니다.
이 검사는 현재 이용권이나 저장 파일의 상태를 다시 조회하지 않습니다.

`valid`와 `structurally_valid`는 문서 구조와 저장 기록을 검사한 결과입니다.
새 기획 기록의 `planning_inputs`에는 맥락 원문 대신 지문과 기획 단계, 규모,
검토 깊이, 호출 한도가 들어갑니다. `inputs_checked`는 원래 미션, 맥락, 기획
설정과 전달된 관찰로 입력 지문을 재현했을 때만 참입니다. 맥락이 비어 있었다면
미션만으로 재현할 수 있습니다. 이전 형식의 기록은 입력을 확인할 수 없으므로
이 값이 거짓입니다.

호스트가 실행 가능성을 따로 판정했다면 `actionable`, `decision`,
`reason_codes`, `overall_valid`도 확인하세요. 문서가 형식에 맞아도 호스트가
거절하면 `decision`은 `reject`, `overall_valid`는 거짓입니다. 판정이 없으면
이 네 필드가 생기지 않습니다. 어떤 경우에도 실행 권한은 발급하지 않습니다.

Python 호스트는 `generate_planning_brief`와 `verify_planning_generation`에
같은 로컬 함수 `assess(brief, context)`를 전달할 수 있습니다. 함수는 검증된
최종 기획안의 사본과 원래 맥락을 받습니다. 승인 시에는
`{"actionable": true, "decision": "accept", "reason_codes": []}`를 반환합니다.
거절 시에는 `actionable`을 거짓으로 두고 `decision`에 `reject`,
`reason_codes`에 한 개 이상의 사유 코드를 담습니다. 결과는
`reality_validation`에 저장되므로 공유 가능한 정보만 반환하세요.

재검증에 원래 입력과 같은 함수를 제공하면 저장된 판정 전체를 다시 계산해
비교합니다. `assessment_rechecked`가 거짓이면 검사 함수를 다시 실행하지
않은 것입니다. 기본 CLI는 저장된 기록을 읽습니다. 외부에서 받은 기록은
발급자와 자료의 신뢰성을 별도로 확인해야 합니다.

### 기존 작업 공간의 계획 검토하기

목표를 입력한 최신 형식의 계획은
`python3 -m palamedes prompt-preview --plan-file .palamedes/plan.json`으로 확인합니다.
파일 경로는 명령을 실행한 폴더를 기준으로 지정합니다. 이 명령은 계획 파일을
생성하거나 갱신하지 않으며 미리보기에 `input_id`를 포함합니다.
`planning-brief --expect-preview`와 `planning-verify`에도 같은 `--plan-file`을 지정하세요.

기획안을 생성할 때 모델에 전달할 수 있는 계획 필드는 `goal`, `success_metric`,
`selected_option`, `constraints`, `non_goals`, `definition_of_done`, `deadline`,
`planning_horizon`, `review_cadence`, `phase_plan`입니다. 값이 있는 필드만 전달하므로
해당 내용을 먼저 확인하세요. 검증한 관찰은 `--evidence`로 따로 지정합니다.
로컬에서는 `updated_at`을 제외한 계획 전체를 대조합니다. 내부 메모만 바뀌어도
다시 미리 보고 새 검토를 시작하세요. 파이썬에서는 `palamedes_sdk.plan_mission`의
`planning_mission_from_plan(plan)`으로 같은 입력을 만듭니다.

계획에 빠진 제외 범위가 승인한 미션이나 기획 인계 파일에 있으면 해당 파일을
`--mission`으로 지정하세요. 이 옵션은 파일 내용 전체를 모델에 보낼 수 있으므로
작업 공간의 계획 파일에는 쓰지 마세요. 계획만으로 승인이나 실행 권한을 판단할 수 없습니다.

### 실행 전에 기법과 호출 수 확인하기

`prompt-preview`는 새 요청에 쓸 기법, 적용 방법, 확인 기준과 호출 한도를
JSON으로 보여 줍니다. 기획은 미션 JSON을, 다른 모듈은 호스트가 검토용으로
선택한 UTF-8 요청 파일을 읽습니다. 모델 설정과 원본 데이터는 필요 없습니다.

```bash
run="$(mktemp -d)"
printf '%s' '{"mission":"원본 수집과 백테스트의 승인 조건을 정해"}' > "$run/mission.json"
python3 -m palamedes prompt-preview --mission "$run/mission.json" \
  --expert-domain collection --expert-domain quant --expert-depth 2 --max-calls 7

printf '%s' '원본 수집과 백테스트 절차를 검토해' > "$run/request.txt"
python3 -m palamedes prompt-preview --module collection --request-file "$run/request.txt"
python3 -m palamedes prompt-preview --module quant --request-file "$run/request.txt" --expert-depth 3
```

첫 명령은 검토 4회와 기획 초안·수정 2회를 합쳐 `calls.minimum`이 6입니다.
한도가 7이면 검토를 시작할 수 있습니다. 보정과 재검토까지는 총 8회가 필요해서
`calls.can_cover_repair`가 거짓입니다. 보정 단계 자체가 없는 경우 이 값은
`null`입니다. 한도가 부족해도 미리보기는 결과를 출력합니다. `calls.can_start`는
호출 수만 따집니다. `--resume-review`를 지정하면 저장한 검토 단계도 검사합니다.
모델에 접속하지는 않습니다.

수집과 Quant는 각각 자기 분야의 기법만 고릅니다. 별도 분야는 `--expert-catalog`로
불러와 `--module`에 해당 분야 이름을 지정하세요. 모델을 쓰는 후속 업무가 있다면
SDK의 `preview_module_prompt(module, request, depth=3, reserved_calls=2)`처럼
호스트가 쓸 횟수를 따로 예약합니다. 실행 함수가 준비되기 전에는 `module` 자리에
`palamedes_sdk.expert_prompt.PromptProfile`을 쓸 수 있습니다.

기획용 `palamedes_planning_brief.preview_planning_prompt`와 공통 SDK의
`palamedes_sdk.expert_review.preview_module_prompt`는 모델을 호출하지 않습니다.
실행 후 `request_id`와 `guidance_id`를 실행 기록과 대조하세요. 미리보기는
요청 원문을 출력하지 않지만 선택한 용어표의 지침과 출처는 표시합니다.

### 미리 본 근거로 기획하기

`quant-verify --export-evidence`로 저장한 `pair.json`이 있다면 아래처럼 미션과
함께 검사하세요. 이 예시는 Quant 2의 관찰을 받습니다. 저장 파일까지 검사한
Quant 3을 썼다면 아래 세 명령에서 허용 버전을 3으로 바꾸세요.

```bash
python3 -m palamedes prompt-preview --mission "$run/mission.json" \
  --evidence pair.json --evidence-from quant 2 > "$run/preview.json"
```

미리보기는 실행 기록의 연결, 관찰 원문과 순서, 중복 ID, 자료 크기와 허용 버전을
확인합니다. `source_count`는 관찰 수입니다. `input_id`에는 미션과 맥락, 기획 설정,
관찰 내용이 반영됩니다. 같은 관찰을 다른 출처가 제공한 경우 `parent_id` 또는
`parent_ids`로 구분합니다. 원문과 파일 경로는 미리보기에 싣지 않습니다.

근거와 별도 기획 설정 없이 미션만 대조할 때는 `prompt-preview --bind-inputs`를
쓰세요. Python에서는 `preview_planning_prompt(mission, bind_inputs=True)`로
호출합니다. 기본 미리보기에는 입력 지문이 없어 실행 조건으로 쓸 수 없습니다.

다음 명령은 모델을 호출합니다. `--expect-preview`를 지정하면 호출 전에 미리보기를
다시 계산합니다. 입력, 출처, 허용 목록, 선택한 지침이나 호출 한도가 달라지면
중단합니다. `--context-file`, `--plan-scale`, `--planning-stage`를 썼다면 같은 값으로
실행하세요. 원본 파일을 다시 수집하거나 발급자 신원을 확인하지는 않습니다.

```bash
python3 -m palamedes planning-brief --mission "$run/mission.json" \
  --evidence pair.json --evidence-from quant 2 --expect-preview "$run/preview.json" \
  --output "$run/brief.json" > "$run/receipt.json"
```

`--expect-preview`로 생성하면 기획 결과와 명령 출력에 미리보기 전체의 지문인
`planning_preview_id`가 남습니다. 기획안을 받는 쪽에서는 검토한 미리보기를 따로
보관했다가 다음 명령으로 대조하세요. 모델과 용어표가 없어도 검사할 수 있습니다.

```bash
python3 -m palamedes planning-verify --mission "$run/mission.json" \
  --evidence pair.json --evidence-from quant 2 --expect-preview "$run/preview.json" \
  --generation "$run/brief.json" --receipt "$run/receipt.json" --review-summary
```

원래 미션이나 계획, 맥락, 출처 정책과 `--expect-context-binding`을 사용한 그대로
지정하세요. 미리보기 지문과 입력, 기법, 직접 인용한 출처까지 대조해야
`preview_checked`가 참입니다. 지문이 없는 이전 결과에 이 옵션을 쓰면 거절됩니다.
옵션을 생략하면 기존 검증만 하고 `preview_checked`는 표시하지 않습니다.
이 검사는 발급자 신원이나 현재 용어표의 선택 결과를 보증하지 않습니다.

Python에서는 `generate_planning_brief`와 `verify_planning_generation`에
`expected_preview=preview`를 넘깁니다. 검증할 때도 받는 쪽이 신뢰하는 미리보기를
사용하세요.

### 공통 용어표와 모듈 용어표 함께 쓰기

설치한 버전에서 제공하는 기법과 분야별 개수는 아래 `expert-catalog` 명령으로 확인하세요.
기획은 [대안 비교](https://www.nasa.gov/reference/6-8-decision-analysis/)에 쓸 기준을 정하고,
Quant는 [시계열 교차 검증](https://otexts.com/fpp3/toolbox.html#sec-tscv)으로 학습 구간과 예측 기간을 대조하도록 안내합니다.
수치 정밀도 오류를 진단할 때는 [십진수 연산](https://docs.python.org/3/library/decimal.html)으로
값의 차이와 증감 방향을 검산합니다.
수집은 [원본 무결성](https://www.dpconline.org/handbook/technical-solutions-and-tools/fixity-and-checksums)을 확인하고
[중복 수집](https://spark.apache.org/docs/latest/streaming/apis-on-dataframes-and-datasets.html#streaming-deduplication)을
걸러낼 때 정정본을 보존하도록 안내합니다. 실제 검사는 호스트가 실행합니다.

`prompt-preview`와 `planning-brief`에는 신뢰하는 용어표를 여러 개 지정할 수 있습니다.

```bash
python3 -m palamedes prompt-preview --mission mission.json \
  --expert-domain quant --expert-domain collection \
  --expert-catalog shared.tsv --expert-catalog research.tsv
```

분야 이름과 버전은 대소문자와 내부 공백까지 그대로 비교합니다. 앞뒤에 공백이 있으면
`Module` 등록 단계에서 거부합니다. 이전 실행 기록은 원문대로 읽으며, 공백을 뺀
이름이나 버전으로 출처 정책을 통과할 수 없습니다.

[새 분야 연동 예제](../tests/test_custom_module.py)에서 `audit` 호스트는 두 목록의
ID가 각각 고유한지 확인하고 누락 건수를 계산합니다. 기획은 `audit` 버전 `1`에서
`unique_ids` 검사를 마친 결과만 인용합니다. 개별 ID는 호스트에 남습니다.
저장소 루트에서 모델이나 외부 서비스 없이 예제를 실행할 수 있습니다.

```sh
python3 -m unittest discover -s tests -p test_custom_module.py
```

선택한 분야에서만 항목을 합칩니다. 기법 이름은 대소문자와 연속 공백을 정규화해
중복을 찾습니다. 두 표의 분야, 이름 표기, 적용 방법, 확인 기준, 출처가 모두 같으면
검색어를 합치고 후보 하나로 셉니다. 내용이 다르면 모델을 호출하기 전에 오류를 냅니다.
한 파일 안에서는 같은 분야에 같은 기법을 두 번 적을 수 없습니다. 깊이 0에서는 파일을 읽지 않습니다.

여러 호스트에서 같은 표를 쓰려면 `expert-catalog`로 새 TSV 파일을 만드세요.

```bash
work="$(mktemp -d)"
python3 -m palamedes expert-catalog --domain planning --domain quant --domain collection \
  --output "$work/modules.tsv"
python3 -m palamedes prompt-preview --mission mission.json \
  --expert-domain quant --expert-domain collection --expert-catalog "$work/modules.tsv"
```

`expert-catalog`에도 `--expert-catalog shared.tsv`를 추가하면 공통 표의 검색어와
기법을 함께 저장합니다. `--domain`을 생략하면 내장 표와 지정한 표의 모든 분야를
포함합니다. 표를 다시 읽어 항목과 순서를 확인한 뒤 파일을 만들고 분야별 개수와
파일의 SHA-256을 출력합니다. 기존 파일은 덮어쓰지 않습니다. 호스트는 공유 전에
표의 출처와 내용을 확인하세요.

`--table`을 지원하는 `expert-terminology`에서는 `terms.py --table "$work/modules.tsv" --check`로
확인한 뒤 같은 표를 지정해 조회할 수 있습니다. 지정한 표만 읽으므로 필요한 공통
기법도 내보낼 때 포함하세요. Palamedes에 다시 넣으면 해당 모듈의 내장 기법과 합칩니다.

독립 스킬에서도 같은 규칙을 쓰려면 [term_matching.py](../palamedes_sdk/term_matching.py)를
스킬에 포함하고 `select_techniques(request, rows)`를 호출하세요. 파이썬 표준 라이브러리만
필요합니다. 호출자가 허용한 분야에서 `domain`, `term`, `cues` 속성이 있는 항목을 넘기면
분야별로 한 개씩 먼저 고르고 기본으로 최대 세 개를 돌려줍니다. 예를 들어
`Skip scenario probabilities and verify the checksum`은 원본 무결성만 고릅니다.
같은 요청을 비교할 때는 규칙 파일과 용어표 버전, 항목 순서, 분야를 맞추세요.
기획의 구조화 필드와 제약도 후보에 영향을 줍니다. SDK는 로컬 스킬을 자동으로 읽지 않습니다.

### 확정한 시나리오의 예측 점수 확인하기

Quant는 시나리오가 두 개일 때도 [브라이어 점수](https://scikit-learn.org/stable/modules/generated/sklearn.metrics.brier_score_loss.html)를
전체 시나리오의 제곱오차 합으로 계산합니다. 확률이 0.8이던 사건이 일어나면 그 사건의 제곱오차는 0.04입니다.
다른 사건의 오차 0.04를 더하면 전체 점수는 0.08입니다. 전체 점수의 범위는 0~2입니다.
평균을 낼 때는 같은 척도의 점수끼리 묶습니다.

투자 패키지를 설치한 호스트에서 다음 예제 데이터로 확인할 수 있습니다.

```python
from investment_intelligence.evaluation import score_scenarios
from palamedes_sdk.modules import run_module
from palamedes_sdk.quant_predictions import scenario_score_module

inputs = {
    "hypothesis": {"hypothesis_id": "h1", "scenarios": [
        {"name": "up", "probability": 0.8}, {"name": "down", "probability": 0.2},
    ]},
    "decision": {"hypothesis_id": "h1", "decision_id": "d1"},
    "evaluation": {"hypothesis_id": "h1", "decision_id": "d1",
                   "realized_scenario": "up", "brier_score": 0.08},
}
receipts = []
result = run_module(scenario_score_module(score_scenarios), "Check scenario probabilities.",
                    inputs, record=receipts.append)
report = result.checked_output("quant")
assert round(report["brier_score"], 2) == 0.08
```

기록된 가설, 결정, 평가를 각각 사전으로 전달합니다. 아직 결과가 나오지 않았으면
`evaluation=None`을 전달합니다. 이 경우 채점 함수를 호출하지 않고 점수를 비워 둡니다.
시나리오 이름은 서로 달라야 하며 두 개 이상이어야 합니다. 확률 합과 1의 차이는 0.000001까지 허용합니다.
Quant는 기록된 점수와 호스트가 다시 계산한 점수를 모두 독립 계산값과 대조한 뒤 검증 결과를 남깁니다.
원본의 출처와 시점 확인은 호스트가 담당합니다. 이 검사는 점수를 원본 관측값으로 내보내거나 주문을 실행할 수 없습니다.

### 기준 시각의 예측 결과 집계하기

호스트에서 투자 원장 `ledger`와 검토할 결정 ID 목록 `decision_ids`를 준비합니다.
ID는 한 개 이상 지정하고 중복을 피합니다. 보고서는 입력 순서를 따릅니다.
`cutoff`에는 시간대가 포함된 ISO 형식의 기준 시각을 지정합니다.

```python
from investment_intelligence.evaluation import score_scenarios
from palamedes_sdk.modules import run_module
from palamedes_sdk.quant_scorecard import prediction_scorecard_module, verify_prediction_scorecard

module = prediction_scorecard_module(ledger, score_scenarios)
inputs = {"decision_ids": decision_ids, "cutoff": cutoff}
request = "Check scenario probabilities using Point-in-Time Analysis."
receipts = []
result = run_module(module, request, inputs, record=receipts.append)
verify_prediction_scorecard(result, ledger, request, inputs)
report = result.checked_output("quant")
print(report["counts"], report["mean_brier_score"])
```

모듈은 원장의 이벤트 수와 마지막 기록을 검증하고, 채점 후 같은 범위를 다시 읽습니다.
원장 등록 시각과 해당 측정·평가 시각이 모두 기준 시각 이내여야 합니다.
나중에 평가를 추가해도 그 전 시점의 보고서는 그대로입니다. 요청한 결정이 없거나
한 결정에 최종 결과가 여러 개이거나 채점 중 검토 대상이 바뀌면 결과를 발행하지 않습니다.

평균에는 확정(`resolved`) 건만 포함합니다. 확정 건이 없으면 평균은 `None`입니다.
평가 대기(`pending`), 취소(`cancelled`), 측정 불가(`unable`)는 따로 셉니다.
구리 예측은 사전에 기록한 시나리오 확률과 가설의 확률이 일치해야 합니다.
일반 평가와 구리 전용 사본이 같으면 한 건으로 세고, 두 기록이 다르면 검증에 실패합니다.

검토를 마친 요청에는 두 호출에 같은 `prepared_prompt`를 전달합니다.
재검증은 원장을 다시 읽고 외부 채점 함수와 모델을 호출하지 않습니다.
열람 범위는 호스트가 정합니다. 이 검사는 기록된 결과 분류와 점수의 일관성을 확인합니다.
실제 결과를 올바르게 분류했는지, 표본이 전체를 대표하는지는 별도로 확인해야 합니다.

### 반복 장애 진단하기

같은 자료를 두 번 수집했다면 재전송과 정정본을 어떻게 구분할지 먼저 정합니다.
다음 명령은 모델 호출 없이 검토 단계와 예산을 보여 줍니다.

```bash
printf '%s\n' '재시도 후 중복 수집이 발생한 원인을 분석해' |
  python3 -m palamedes prompt-preview --module collection --request-file /dev/stdin \
    --expert-depth 3 --expert-diagnostic
```

`planning-brief`에도 깊이 2·3·4와 함께 `--expert-diagnostic`을 지정할 수 있습니다.
검토자는 관찰과 가설을 구분하고, 대조군과 가설을 반증할 실험을 요구합니다.
수정 요청에서는 임시 조치와 복구를 구분하고 변경을 되돌리는 방법과 회귀 검사도 확인합니다.
호출 수는 같은 깊이의 일반 검토와 같습니다. 일치하는 기법이 없으면 검토를 건너뜁니다.

Python에서 모듈 미리보기와 검토에는 `diagnostic=True`, 기획에는 `expert_diagnostic=True`를
넘깁니다. 재개할 때는 같은 설정을 사용하세요. `diagnostic_reviewed`는 기획 프롬프트가
진단 검토를 통과한 경우에만 표시됩니다. 원인 확인과 복구 실험은 호스트가 수행합니다.

### 두 번째 후보까지 검토하기

기본 설정에서는 첫 프롬프트가 통과하면 검토를 마칩니다. 두 후보를 모두
확인하려면 `prompt-preview`와 `planning-brief`에 `--expert-depth` 2, 3, 4 중 하나와
`--expert-full`을 함께 지정하세요. 첫 평가(`D6`)를 통과해도 수정본을 작성하고(`D7`)
다시 평가합니다(`D6b`). 후보마다 모델 판정과 선택한 용어의 누락 여부를 함께
확인합니다. 수정본이 통과하면 수정본을, 첫 후보만 통과하면 첫 후보를 사용합니다.
둘 다 탈락하면 생성을 중단합니다. 평가 응답이 없거나 형식이 잘못되면 검토를
끝낼 수 없습니다.

일치하는 기법이 있고 별도 선별 단계가 없을 때 깊이 2의 전체 검토에는
6회, 기획 초안과 수정까지 총 8회가 필요합니다. 미리보기의 `review_stages`와
`calls.minimum`에 두 차례의 검토가 모두 포함됩니다. 일치하는 기법이 없으면
검토를 건너뜁니다. 재개할 때도 같은 설정을 쓰세요. 파이썬에서는 공통 검토 함수에
`full=True`, 기획 함수에 `expert_full=True`를 전달합니다. 기획 결과 요약의
`full_reviewed`와 `selected_stage`에서 검토 여부와 선택된 후보를 확인하세요.
모델이 평가한 대상은 프롬프트입니다. 최종 산출물은 별도로 검증해야 합니다.

### 검토할 기법 수 제한하기

`--expert-candidate-limit`은 요청문에서 찾은 후보 수, `--expert-term-limit`은
모델 검토를 거쳐 최종 적용할 기법 수의 상한입니다. 두 값 모두 양의 정수입니다.
기본 검색은 후보를 최대 3개까지 고릅니다. 여러 기법을 함께 검토할 때는 후보
상한을 늘릴 수 있습니다. 제외 조건은 그대로 적용하고, 관련 기법만 고릅니다.

```sh
work="$(mktemp -d)"
printf '%s' '백테스트와 시계열 교차 검증, 확률 예측과 수치 정밀도 오류를 검토해' > "$work/request.txt"
python3 -m palamedes prompt-preview --module quant --request-file "$work/request.txt" \
  --expert-candidate-limit 6 --expert-depth 2 --expert-term-limit 2
```

이 요청에는 Quant 기법 4개가 일치합니다. `D2`에서 네 기법의 의미를 확인한 뒤
`D2b`에서 최대 2개를 선별합니다. 검토에는 최소 5회, 보정까지 하면 7회가 듭니다.
미리보기는 모델을 호출하지 않습니다. 상한을 바꾸면 같은 기법이 선택되더라도
이전 검토 기록을 재사용할 수 없습니다.

기획의 미리보기와 생성에 같은 `expert_candidate_limit`을 넘기세요. 다른 모듈은
`SelectionContext(candidate_limit=6)`을 `selection`으로 지정하고 미리보기부터
검토·실행·검증까지 유지합니다. 독립 검색은 `select_techniques(request, rows,
candidate_limit=6)`을 씁니다. 설치된 스킬에서 지원하면 `terms.py`에
`--candidate-limit 6`을 지정해 같은 표를 조회할 수 있습니다.

첫 번째 미리보기 예제에 `--expert-term-limit 1`을 추가하면 후보 세 개 중 하나를
고르는 `D2b` 단계가 생깁니다. 깊이 2에서 기획까지 최소 7회, 보정이 필요하면
총 9회를 호출합니다. 미리보기는 후보와 예상 단계까지만 보여 줍니다.

`planning-brief`에서도 깊이 2~4와 양의 정수 상한을 함께 지정합니다.
상한을 생략하거나 후보 수가 상한 이하면 선별 호출은 없습니다. 후보는 기본 설정에서 최대
세 개입니다. 기획 SDK는 `expert_term_limit`, 공통 검토 SDK는 `term_limit`을 받습니다.
호스트는 `D2b`에서 `{"terms": ["Point-in-Time Analysis"]}`처럼 후보 이름을
원래 철자로 한 개 이상, 상한 이내에서 중복 없이 반환합니다. 이후 단계에는
처음 고른 순서대로 선별한 기법과 `D2`에서 받은 뜻을 전달합니다.

`receipt.terms`에는 처음 찾은 후보가 남습니다. 상한을 둔 검토의 최종 선택은
기획 실행과 재검증 결과의 `reviewed_terms`에서 확인합니다. 선별 단계가 있었다면
저장한 기획 파일의 `expert_candidates`에 전체 후보가, `expert_prompt.techniques`에
초안과 수정에 전달한 기법이 있습니다. 상한이 바뀌면 처음부터 검토합니다.
깊이 2에서 `D2b`를 거쳤다면 첫 평가 파일은 `05-D6.json`입니다.

### 실패한 호출까지 제한하기

`--max-calls`는 저장된 검토 단계와 기획 초안·수정에 필요한 호출을 셉니다.
재시작 전의 실패도 포함하려면 시도 한도를 별도로 만드세요. 아래 두 명령은
모델을 호출하지 않습니다. 첫 명령은 새 파일을 만들고 두 번째는 잔여 횟수를 읽습니다.

```sh
python3 -m palamedes attempt-budget --file attempts.jsonl --create 7
python3 -m palamedes attempt-budget --file attempts.jsonl
```

기획을 실행할 때 `planning-brief`에 `--attempt-budget attempts.jsonl`을 추가합니다.
재개할 때도 같은 파일을 지정하세요. 검토 4단계와 기획 2단계가 필요하고 D2에서
통신이 끊겼다면 첫 실행에서 두 번을 썼습니다. D1을 재사용하고 D2부터 다시
호출하면 다섯 번이 더 필요합니다. 수정 검토가 추가되면 D7과 D6b, 기획 두 단계의
잔여 횟수를 확인한 뒤 D7을 시작합니다.

수집·Quant에서 같은 파일을 사용하면 기획과 한도를 공유합니다. 아래 예제에서
`module`, `request`, `invoke`, `preview`는 해당 호스트에서 준비합니다.

```python
from palamedes_sdk.attempt_budget import open_attempt_budget
from palamedes_sdk.review_usage import prepare_metered_review

with open_attempt_budget("attempts.jsonl") as reserve:
    result = prepare_metered_review(
        module, request, invoke, expected_preview=preview, reserve_attempt=reserve,
    )
```

- `prepare_module_prompt`, `run_prompt_review`, `generate_planning_brief`도
  `reserve_attempt`를 받습니다. 저장된 응답을 재사용할 때는 차감하지 않습니다.
- 새 호출 직전에 한 번씩 기록합니다. 응답 오류나 체크포인트 저장 거절로 중단돼도
  기록은 남습니다. 기록 직후 프로세스가 종료되면 공급자가 요청을 받지 않았을 수도
  있습니다. 실제 과금과 공급자 내부 재시도는 공급자 기록에서 확인하세요.
- 호스트가 관리하는 로컬 파일을 쓰세요. 파일을 열어 둔 동안 다른 실행은 접근할
  수 없습니다. 수동 편집이나 이전 사본으로의 복원은 잔여 횟수를 바꿀 수 있습니다.
  시도 번호, 모듈명, 단계와 필요 횟수만 기록합니다. 파일은 실행 승인에 쓰지 않습니다.
- 여러 서버에서 공유하려면 호스트 저장소에 동기 함수로 구현하세요. 함수는
  `domain`, `stage`, `minimum_calls`가 담긴 객체를 받습니다. 현재 시도와 남은 필수
  단계, 예약 호출을 합친 `minimum_calls` 이상 남아 있는지 검사하고 **한 번만**
  차감하는 작업을 한 트랜잭션으로 처리합니다. 성공하면 `True` 또는 `None`을,
  거부하면 `False`를 반환합니다.

### 중단된 기획 검토 이어서 실행하기

검토 단계를 저장하려면 `planning-brief`에 `--review-checkpoints <새 디렉터리>`와
`--expert-depth 2`, `3`, `4` 중 하나를 지정합니다. 요청에 맞는 기법이 있어야 합니다.
예를 들어 깊이 2에서 첫 평가까지 마쳤다면 같은 입력과 모델로
`--resume-review <디렉터리>/04-D6.json`을 지정하세요. 이후 단계도 저장하려면
`--review-checkpoints`에 다른 새 디렉터리를 지정합니다.

각 파일에는 그 시점까지 검증한 응답과 사용량이 들어 있습니다. 응답에 미션 내용이
포함될 수 있으므로 비공개로 보관하세요. 미션, 문맥, 근거, 기획 단계와 규모, 모델,
선택한 기법 또는 검토 지시가 달라지면 새로 실행합니다. 초안과 수정은 항상 새로
생성합니다. 전체 `call_count`에는 이전 호출도 포함됩니다. 재개한 실행에서는
`review_resume.reused_calls`와 `review_resume.new_calls`를 확인하세요.
응답을 받지 못했거나 형식 오류로 저장하지 못한 호출의 과금은 제공자 기록으로 확인합니다.

먼저 `prompt-preview`에 같은 검토 파일을 넘기면 남은 호출 수를 확인할 수 있습니다.
아래 예제는 기본 모델 설정으로 깊이 2에서 첫 평가(D6)까지 진행한 경우입니다.
공급자나 모델을 지정했다면 `--provider`, `--model`과 접속 설정도 같은 값으로 맞추세요.

```sh
python3 -m palamedes prompt-preview --mission mission.json --expert-depth 2 \
  --resume-review review/04-D6.json --max-calls 7
```

| D6 결과 | 재사용 | 남은 검토 | 기획 포함 새 호출 | 전체 최소 호출 | 한도 7회에서 재개 |
| --- | ---: | --- | ---: | ---: | --- |
| 통과 | 4 | 없음 | 2 | 6 | 가능 |
| 보정 필요 | 4 | D7, D6b | 4 | 8 | 불가 |

`calls.minimum`과 `calls.with_repair`는 재사용한 단계를 포함합니다.
`review_resume`에 재사용할 단계(`reused_stages`), 남은 필수 단계(`pending_stages`),
첫 평가 결과에 따라 추가할 단계(`optional_stages`)가 표시됩니다. 기획 초안과 수정은
`minimum_new_calls`와 `maximum_new_calls`에 포함됩니다. 이 값은 한도를 늘리기 전에
확인할 수 있습니다. 한도를 바꿨다면 새 한도로 다시 미리보세요.

미리보기 JSON을 `planning-brief --expect-preview`에 넘길 때 같은 `--resume-review`
파일을 지정합니다. 다른 검토 기록을 넣거나 파일을 생략하면 실행이 중단됩니다.
처음부터 실행할 때 만든 미리보기는 재개할 파일을 지정하지 않습니다.
Python에서는 `preview_planning_prompt`에 `resume_review`와 `provider`를 함께 넘기세요.
미리보기는 공급자 설정을 대조하고 저장된 단계만 재검사합니다.

### 다른 모듈에서 전문 기법 검토하기

수집, Quant, 사용자 모듈의 새 검토에 사용할 버전을 정했다면 미리보기에
`--module-version`을 지정하세요. 아래 예제에서 Quant 3은 저장 파일을 검사합니다.
선별한 행만 전달하면 Quant 2를 사용합니다.

```sh
python3 -m palamedes prompt-preview --module quant --module-version 3 --expert-depth 2 --request-file request.txt
```

명령은 호스트에 접속하지 않고 지정한 버전을 `module_version`에 기록합니다.
검토를 시작할 때와 결과를 적용할 때 이 미리보기를 `expected_preview`로 넘기세요.
호스트가 다른 버전이면 검토 호출 전에 멈춥니다. 버전을 지정하지 않은 기존 미리보기도
그대로 사용할 수 있습니다. Planning에 들어오는 근거의 버전은 `--evidence-from`으로 지정합니다.

검토를 재개할 때는 `--resume-review`와 원래 모듈의 `--module-version`이 모두 필요합니다.
SDK에서는 `preview_module_prompt(module, request, depth=2, resume=saved[-1])`로
확인합니다. 재개용 미리보기는 기존대로 중단 기록을 통해 버전을 확인합니다.
요청 파일의 마지막 줄바꿈도 원문에 포함됩니다.

호스트가 공유해도 되는 요청문과 `invoke(stage, payload)` 함수를 준비합니다. 함수는
각 단계에 새 문맥을 사용하고 JSON 객체를 반환합니다. `verify_link`, `capture`,
`artifact`는 수집 호스트의 검증 함수와 입력입니다.

```python
from palamedes_sdk.evidence_modules import collection_module
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt, verify_module_prompt
from palamedes_sdk.modules import run_module

module = collection_module(verify_link)
request = "Check the Source Capture."
saved, receipts = [], []
preview = preview_module_prompt(module, request, depth=2, max_calls=6, module_version="1")
packet = prepare_module_prompt(module, request, invoke, depth=2, max_calls=6,
                               expected_preview=preview, checkpoint=saved.append)
outcome = run_module(module, request, {"capture": capture, "artifact": artifact},
                     record=receipts.append, prepared_prompt=packet, expected_preview=preview)
verify_module_prompt(module, request, packet, expected_preview=preview, outcome=outcome)
```

수집과 Quant 호스트는 실행 전에 합의한 미리보기를 별도로 보관합니다.
`prepare_module_prompt`는 검토 전에 요청, 기법과 호출 한도를 대조합니다.
후속 호출을 예약했다면 미리보기와 검토에 같은 `reserved_calls`를 지정하세요.

`run_module`에 `expected_preview`를 넘기면 검토본이 필요합니다. 호스트의 입력 검사나
원본 읽기에 앞서 검토 단계와 응답을 재검사합니다. 검토 4회와 예약 2회로 한도 6회를
채웠다면 보정과 재검사까지 거친 검토본은 거절합니다. 재개용 미리보기는 해당
체크포인트까지의 입력과 응답도 일치해야 합니다. 이 검사는 재시도 비용이나 실제
재개 시각을 확인하지 않습니다.

검사를 통과하면 실행 기록에 미리보기 지문 `module_preview_id`가 남습니다.
이 필드를 허용하는 버전으로 수신 측 SDK를 먼저 갱신하세요. 기존 기록은 미리보기
없이 계속 확인할 수 있습니다. `verify_module_prompt`나 `summarize_module_prompt`에
미리보기만 넘기면 검토본과의 일치를 확인합니다. `outcome`까지 넘기면 실행 기록의
두 지문도 확인합니다. 요약에서는 `preview_checked`와 `outcome_checked`를 함께 보세요.

기법이 일치하지 않거나 깊이가 0이면 검토 호출 없이 `None`을 반환합니다.
검토를 생략하기로 한 요청은 `run_module`에서 검토본과 미리보기를 둘 다 생략합니다.
로컬 기법도 끄려면 `enabled=False`를 지정합니다. 검토 입력에는 요청문과 기법,
필요한 앞 단계 응답만 들어갑니다. 수집과 Quant의 검증 기준은 그대로 적용됩니다.
단계별 기록을 보존한 호스트는 같은 검토에 `resume=saved[-1]`을 사용할 수 있습니다.
`review_call_budget(guidance, depth=2)`의 `minimum`과 `with_repair`는 각각
최소 호출 수와 한 차례 보정까지 포함한 호출 수입니다.

### 검토 기록 확인하기

기획 모듈 버전 2는 모델의 단계별 응답을 `expert_stages`에, 각 단계의 입출력 지문을
`expert_review.calls`에 저장합니다. 공통 원문의 지문은 `expert_review.request_id`에
있습니다. 원문까지 대조하려면 `--mission`을 지정하세요. 후보별 누락 용어는
`expert_review.candidates`에, 채택된 지시문을 만든 단계는 `selected`에 표시합니다.
버전 1 기록도 읽을 수 있지만 단계별 지문은 없습니다. 원어가 남아 있는지만으로는
기획안이 해당 기법을 올바르게 적용했는지 판단할 수 없습니다.

기획 입력을 다시 검증하면서 검토 과정을 보려면 다음처럼 실행하세요.

```bash
python3 palamedes.py planning-verify --generation generation.json \
  --receipt receipt.json --mission mission.json --review-summary
```

`review_summary`에는 최종 프롬프트와 평가 의견의 원문을 담지 않습니다.

* `candidate_terms`는 처음 찾은 기법, `selected_terms`는 지시문에 남긴 기법입니다.
  `omitted_terms`는 선별에서 뺀 기법입니다. 후보를 작성하다 빠뜨린 원어는
  `candidates.D5.missing_terms`와 수정한 경우 `candidates.D7.missing_terms`에서 보세요.
  평가가 통과해도 원어가 빠지면 수정을 거칩니다. `selected_stage`는 채택한 단계입니다.
* `calls`는 검토부터 기획 초안과 수정까지 실행 순서대로 표시합니다. 예를 들어
  `call_count`가 9이고 `reused.calls`가 7이면 이번에 호출한 횟수는 `new.calls`의 2입니다.
  `reviewed`가 거짓이면 기법을 로컬에서 골랐더라도 모델 검토를 거치지 않았습니다.
* `new`와 `reused`의 `known_tokens`는 합계를 아는 호출의 소계입니다.
  제공자가 합계를 생략하면 같은 호출의 입력과 출력이 모두 있을 때만 더합니다.
  합계를 모르는 호출 수는 `unreported_calls`에 표시합니다. 한 건이라도 있으면
  해당 그룹의 `total_tokens`는 `null`입니다. 응답 없이 끝난 시도는 여기서 제외합니다.
* 입력이나 출력 한쪽만 보고한 호출이 있으면 `token_bounds.new`와
  `token_bounds.reused`에서 각 그룹의 최소 사용량을 확인할 수 있습니다.
  `partial_calls`는 한쪽만 확인한 호출 수이고 `missing_calls`는 어느 쪽도 모르는
  호출 수입니다. 두 값의 합은 해당 그룹의 `unreported_calls`와 같습니다.
  `lower_bound_tokens`에는 한쪽만 확인한 수량도 더합니다. 호출이 없으면 0,
  호출은 있지만 확인한 수량이 전혀 없으면 `null`입니다.

예를 들어 네 호출의 보고가 각각 합계 7, 입력 3, 출력 4, 미보고라면
`known_tokens`는 7이고 `lower_bound_tokens`는 14입니다. 다른 호출의 입력과
출력을 합쳐 한 호출의 합계를 만들 수 없으므로 `total_tokens`는 `null`입니다.

기획 결과와 검토 중단점에 저장하는 사용량은 `input_tokens`, `output_tokens`,
`cached_input_tokens`, `total_tokens` 네 항목입니다. 0을 포함한 음이 아닌 정수만
인정합니다. 입력과 출력은 각각 `prompt_tokens`와 `completion_tokens`로도 받을 수
있습니다. 공급자가 보고한 합계를 우선하고, 합계가 빠진 경우에만 입력과 출력을
더합니다. 캐시 적중분은 다시 더하지 않습니다. 재개할 때는 먼저 원본의 지문을
확인한 뒤 새 기록에서만 사용량의 부가 필드를 뺍니다. 기존 파일과 응답 본문에는
민감한 정보가 남아 있을 수 있으므로 비공개로 보관하세요.

`watch`는 각 호출에서 확인한 수량만 누적합니다. 합계를 알 수 없는 호출이
있으면 그 횟수를 `execution.incomplete_token_calls`에 기록하고 해당 실행의
`execution.token_usage.total_tokens`를 생략합니다.

다른 모듈에서는 `palamedes_sdk.review_summary`의
`summarize_module_prompt(module, request, packet, outcome=result)`로 검토와 실행 결과의
연결을 확인하세요. `outcome`을 생략하면 프롬프트만 검증합니다. 모듈의 검토 기록에는
호출별 사용량과 재개 여부가 없어 검토 단계만 표시합니다.

### 수집과 Quant에서 검토 사용량 확인하기

호스트가 검토 단계와 사용량을 함께 받으면 다음처럼 따로 기록하세요. `provider`는
단계의 응답과 사용량을 반환합니다. `save_checkpoint`는 중단점과 그 지문을
비공개로 저장하고 성공하면 `None`이나 `True`를 반환하는 동기 함수입니다.

```python
from palamedes_observe import fingerprint
from palamedes_sdk.expert_review import preview_module_prompt
from palamedes_sdk.review_usage import (
    ReviewResponse, prepare_metered_review, summarize_metered_review,
)

def invoke_with_usage(stage, inputs):
    output, counts = provider(stage, inputs)
    return ReviewResponse(output, counts)

preview = preview_module_prompt(module, request, depth=2, max_calls=6)
item = prepare_metered_review(
    module, request, invoke_with_usage, expected_preview=preview, checkpoint=save_checkpoint,
)
usage_id = fingerprint(item.usage)
summary = summarize_metered_review(module, item, expected_usage_id=usage_id)
```

수집에는 `collection_review=item.review`, Quant에는 `quant_review=item.review`를
각 호스트에서 넘기세요. `outcome`도 요약 함수에 넘기면 실행 결과와 대조합니다.
나중에 확인하려면 `usage_id`를 신뢰할 수 있는 곳에 따로 보관하세요.
지문으로 기록의 변경은 확인할 수 있지만 제공자의 과금 내역은 확인할 수 없습니다.

저장한 `state`로 재개할 때는 미리보기에 `resume=state["checkpoint"]`를 지정하고,
검토 함수에 `resume=state, expected_resume_id=saved_id`를 추가합니다.
`saved_id`는 저장 시점의 `fingerprint(state)`입니다. 기존 형식의 중단점만 있으면
두 함수 모두 `resume`에 그 중단점을 그대로 넘기고 `expected_resume_id`는 생략하세요.

`new`와 `reused`는 검토를 통과한 단계별 응답을 셉니다. 기존 중단점에서 가져오거나
사용량 없이 응답만 받은 단계도 횟수에는 포함하며, 토큰 수는 미확인으로 둡니다.
한 번 검토한 요청을 여러 행에 적용해도 사용량은 한 번만 집계하세요.

호스트의 비공개 사용량 기록과 중단점은 입력이나 출력 한쪽만 있는 호출을
처음 저장할 때 각각 `palamedes-review-usage/2`와
`palamedes-review-usage-checkpoint/2`를 사용합니다. 그 호출에는
`total_tokens: null`과 함께 `input_tokens` 또는 `output_tokens` 한 항목만
남깁니다. 나머지 기록은 버전 1을 유지합니다. 이전 기록에서 생략한 수량은
복원할 수 없습니다. 버전 2를 읽거나 재개하는 호스트는 먼저 SDK를 갱신하세요.
모듈 간에 전달하는 검토 결과에는 이 비공개 기록을 넣지 않습니다.

### 저장소 대조 결과를 기획 근거로 쓰기

DataGround의 수집 호스트에서 `airflow/dags/utils`를 Python 경로에 추가하고 실제
파일 목록과 등록 내역을 대조합니다. 아래 코드에는 같은 실행에서 얻은 목록, 출처 ID,
실행 ID와 시간대가 있는 검사 시각을 넘기세요. [연동 검사](../tests/integration_storage_reconciliation.py)는
임시 파일로 이 과정을 재현합니다.

```python
from pathlib import Path
from storage_contract import assess_storage_reconciliation
from palamedes_sdk.local_files import write_new_json
from palamedes_sdk.storage_reconciliation import storage_snapshot

assessment = assess_storage_reconciliation(
    inventory, delivered_manifest_ids=delivered, known_record_ids=known,
    corrupt_manifest_ids=corrupt, partial_file_count=partial,
)
snapshot = storage_snapshot(assessment, source_id=source_id, run_id=run_id, checked_at=checked_at)
write_new_json(Path("storage.json"), snapshot)
```

`storage.json`은 호스트에 보관합니다. 파일 경로나 이상 사례 표본은 저장하지 않습니다.
모니터링 화면의 요약에는 전체 대조에 필요한 항목이 빠질 수 있습니다. 예를 들어
`orphan_delivered_manifest_count`가 없을 때 표본 수나 0으로 채우면 안 됩니다.

첫 명령은 합계와 상태의 일치 여부, 기준 시각까지 검사 결과가 나왔는지 확인합니다.
집계 공유를 승인한 경우에만 다음 명령으로 인용을 내보내세요. 재검증할 때는 원래의
스냅샷과 기준 시각을 사용합니다.

```bash
cutoff=2026-01-03T00:00:00Z
python3 -m palamedes storage-verify --input storage.json --cutoff "$cutoff"
python3 -m palamedes storage-verify --input storage.json --cutoff "$cutoff" \
  --export-evidence counts.json
python3 -m palamedes storage-verify --input storage.json --cutoff "$cutoff" \
  --evidence counts.json
python3 -m palamedes prompt-preview --mission mission.json --expert-domain collection \
  --evidence counts.json --evidence-from collection storage-reconciliation/1
```

파일 등록이 진행 중이면 상태는 `reconciling`입니다. 이때도 누락, 손상과 중복 수를
따로 확인하세요. `counts_checked`는 합계와 상태가 일치한다는 뜻입니다. 파일 내용과
호스트 신원은 별도로 확인해야 합니다. 기획에 Quant의 행 관찰도 인용하려면
`--evidence observation.json --evidence-from quant 2`를 추가합니다.
저장 파일 검증을 거친 Quant의 버전은 3입니다. 집계는 개별 행의 출처를 증명하지 않습니다.

다음 명령은 두 출처를 모두 요구합니다. `planning-brief`와 `planning-verify`에도
같은 허용 버전과 필수 분야를 지정할 수 있습니다.

```sh
python3 -m palamedes prompt-preview --mission mission.json \
  --evidence counts.json --evidence observation.json \
  --evidence-from collection storage-reconciliation/1 --evidence-from quant 2 \
  --require-evidence-domain collection --require-evidence-domain quant
```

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

판독 결과가 검증을 통과하지 못하면 `StoredArtifactCheck`는 `ValueError`를 상속한
[`StoredArtifactError`](../palamedes_sdk/dataground_artifacts.py)를 발생시킵니다.
호스트에서는 예외의 `reason`을 읽을 수 있습니다. Quant의 거절 기록에는
`error_type`으로 예외 클래스 이름만 남습니다.

| 예외 | 확인할 항목 |
| --- | --- |
| `StoredFileMissing` | 등록된 파일이 원래 위치에 있는지 확인합니다. |
| `StorageUnavailable` | 저장소 연결과 접근 허용 범위를 확인합니다. |
| `StoredReadLimitExceeded` | 남은 읽기 시간과 바이트 수, JSON 크기 한도를 확인합니다. |
| `StoredBytesMismatch` | 전달 기록과 파일의 크기·체크섬, 읽는 동안의 변경 여부를 대조합니다. |
| `StoredJSONUnavailable` | 등록된 행 번호와 판독 환경을 확인합니다. `resource_limits_unavailable`이면 판독기에 필요한 자원 제한을 설정할 수 없었습니다. |
| `StoredJSONMismatch` | `json_field_missing`은 필드 누락, `json_value_mismatch`는 값 불일치입니다. |
| `InvalidStoredReport` | 메타데이터 누락, 지원하지 않는 상태, 필드 순서 등 판독기 응답을 확인합니다. |

파일 검증 직후 시간을 소진하면 `verified`가 참이어도 JSON 검증이 끝나지 않을 수 있습니다.
이 경우 변환을 중단합니다. 원인을 해결한 뒤 같은 참조나 묶음을 다시 제출하면
이용 권한과 파일, 등록 필드를 다시 확인합니다.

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

### 여러 행에 적용한 검토의 호출 수 집계하기

앞의 사용량 예제에서 정의한 `invoke_with_usage`와 묶음 예제의 수집 항목 `item`을
씁니다. 호스트의 비공개 실행 기록에 `(batch_id, usage_id)`를 함께 보관하세요.
나중에 검증할 때는 그 기록에서 두 값을 읽습니다.

```python
from palamedes_sdk.capture_batch import capture_batch_id, summarize_capture_review
from palamedes_sdk.evidence_modules import collection_module

collector = collection_module(verify_capture_artifact_link)
request = "Source Capture"
preview = preview_module_prompt(collector, request, depth=2, max_calls=6)
review = prepare_metered_review(collector, request, invoke_with_usage, expected_preview=preview)
usage_id = fingerprint(review.usage)
batch = capture_batch_to_quant(
    [item, item], cutoff=decision_time, verify_link=verify_capture_artifact_link,
    from_capture=DataGroundEvidenceAdapter.from_capture, record=receipts.append,
    stored_artifact=check, collection_review=review.review,
)
batch_id = capture_batch_id(batch)
report = summarize_capture_review(
    collector, review, batch, expected_batch_id=batch_id, expected_usage_id=usage_id,
)
assert (report["submissions"], report["unique_results"]) == (2, 1)
```

묶음 ID에는 재시도를 포함한 입력 순서와 고유 결과별 영수증 이력이 반영됩니다.
요약 함수는 Quant 결과를 검사하고 해당 모듈의 영수증을 검토본과 미리보기에 대조합니다.
묶음에는 수집 결과 원문 없이 영수증만 남으므로 수집 요약은 `outcome_checked=False`입니다.
Quant 검토본은 `quant_review`로 전달한 뒤 Quant 모듈과 해당 사용량 ID로 확인합니다.

실행마다 영수증이 같아도 사용량 기록은 다를 수 있습니다. 어떤 기록이 한 쌍인지는
호스트가 관리합니다. 재검증만으로 현재 파일 접근 권한이나 이용권 유효성, 실제 청구액을
확인할 수 없습니다. 같은 검토본을 여러 묶음에 써도 `new`는 한 번만 더합니다.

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

### 조회표 없이 원장에서 관측값 복원하기

수집 기록과 Quant 변환 기록을 호스트의 비공개 `InvestmentLedger`에 함께 보관할 수
있습니다. 새 근거 ID로 관측값을 처음 등록할 때 세 항목을 한 번에 추가합니다.
원장 쓰기 권한과 동시 수정 충돌은 호스트에서 관리합니다.

```python
from palamedes_sdk.quant_research import MetricSample, metric_ledger_records, metric_samples_from_ledger

sample = MetricSample(point.to_dict(), quant_outcome, collection_receipt)
records = metric_ledger_records(sample)
ledger.append_many(records, expected_fingerprint=expected_head)

# 다른 프로세스에서 같은 원장을 열어 조회합니다.
query = dict(metric="stock", subject="COPPER", baseline_at="2026-01-01T00:00:00Z",
             current_at="2026-01-02T00:00:00Z", cutoff="2026-01-03T00:00:00Z")
samples = metric_samples_from_ledger(ledger, use_recorded_receipts=True, **query)
```

등록 시각은 호스트가 정하므로 `recorded_at`은 비워 둡니다. 추가되는
`palamedes.metric.receipt`에는 두 처리 기록과 관측값의 지문을 담습니다.
원래의 `evidence.registered`에는 비공개 저장 경로가 들어갈 수 있어 Quant 호스트에
보관합니다. 모듈이 인용을 허용한 관측만 등록할 수 있습니다. 이용권이 필요한 자료는
거절합니다. 자료를 사용할 때마다 현재 권한도 확인하세요.

조회 대상인 각 관측에는 기준 시각까지 등록된 처리 기록이 필요합니다.
정정본의 기록이 빠졌거나 늦게 등록됐다면 이전 값이 있어도 비교를 중단합니다.
세 항목 중 마지막 등록 시각이 관측값의 사용 가능 시각입니다. 다시 연 원장에서 확인하는
범위는 원래의 처리 기록과 값입니다. 파일의 현재 상태는 수집 모듈에서 다시 확인하세요.
정정과 중복 등록 예시는 [호스트 시험](../tests/integration_metric_receipts.py)에 있습니다.

### 두 시점의 관측값 비교

[Quant 비교 모듈](../palamedes_sdk/quant_research.py)은 한 대상과 지표의 수정 이력을
사용합니다. 원장과 별도로 처리 기록을 보관한다면 근거 ID로 원래의
`(quant_outcome, collection_receipt)` 쌍을 반환하는 `resolve(evidence_id)`를
제공합니다. 처리 기록의 출처는 하나만 지정합니다. 조회에 실패하면 다른 출처로
전환하지 않습니다. 아래 날짜는 [연동 시험](../tests/integration_quant_research.py)의 예시와 같습니다.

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

원장을 열기 전에 대상과 지표, 비교 기간을 확인합니다. 원장 기록의 일관성과
두 등록 시각을 확인한 뒤 첫 `resolve` 호출 전에 비교 대상인 모든 지표를 등록된
근거와 대조합니다. 발생·공개·수집 시각, 관측값, 단위, 수정본, 대상, 근거 ID 중
하나라도 다르면 조회를 중단합니다. 지표의 날짜만 바꿔도 기준 시각에 볼 수 있었던
근거와의 불일치를 감지합니다. 조회한 결과는 등록된 근거와 수집 기록에 다시 대조합니다.

원장을 쓰지 않는 호스트는 `MetricSample(point.to_dict(), quant_outcome,
collection_receipt)` 목록을 직접 전달할 수 있습니다. 두 날짜의 수정본을 모두 전달하세요.
최신 값만 조회하면 판단 시점에 실제로 사용할 수 있었던 이전 값이 빠질 수 있습니다.

기준 시각까지 공개와 수집이 모두 끝난 수정본만 선택합니다. 두 관측값의 출처와 단위,
통화가 일치해야 합니다. `result.output`에는 두 관측값을 담고, 현재 값에서 기준값을 뺀
차이를 원래 단위의 십진수 문자열로 표시합니다. 두 근거 ID는 `result.receipt`에 따로
기록합니다. 비교 결과를 직접 관찰한 사실로 내보낼 수 없습니다. 전달받은 이력만
비교하므로 원본 자료에 누락이 없는지는 확인할 수 없습니다.

계측값과 근거를 대조하고 차이와 방향을 계산할 때는 전달받은 수의 십진 표기를
사용합니다. 예를 들어 `1e23`과 정수 `100000000000000000000000`은 같은 값입니다.
이 실수를 먼저 `int(1e23)`로 바꾸면 값이 달라져 대조에 실패합니다. 정확한 정숫값은
처음부터 정수로 전달하세요. 입력을 읽을 때 이미 반올림된 자릿수는 복원할 수 없습니다.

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

`planning-brief --evidence pair.json`은 원문 묶음만 전달합니다. 저장된
기획은 `planning-verify`에 기획 결과와 실행 기록, `--evidence pair.json`을 함께
지정하면 원문과 인용 순서까지 대조합니다. 서로 다른 기준 시각에 같은 원문이 선택될
수 있으므로 기준 시각을 확인하려면 Quant 입력과 비교 결과도 보관하세요. 출력에는
항상 새 경로를 사용합니다. 같은 키를 중복해서 쓴 JSON은 읽지 않습니다.

### 기획에 비교 시각과 계산값 함께 전달하기

같은 두 원문을 인용해도 기준 시각이 달라지면 별도 비교로 구분해야 할 때가 있습니다.
아래 예제는 원문 외에 지표와 대상, 단위와 통화, 두 시점과 값, 근거 ID, 기준 시각,
차이와 방향, 비교 기록 ID와 해석의 한계까지 기획 모델에 전달해도 되는 경우에 씁니다.
비공개 입력과 비교 보고서는 Quant 호스트에 두세요.

Quant 호스트에서 비교를 다시 실행하고 원문 두 건과 순서를 확인한 뒤 계산 파일을
만듭니다. 두 번째 명령은 그 파일을 재검증하고 `context_binding`을 출력합니다.
이 값은 계산 파일의 텍스트와 기획에 직접 인용할 Quant 기록의 순서를 함께 식별합니다.

```sh
palamedes quant-verify --input input.json --report report.json --evidence pair.json \
  --export-context calculation.json
palamedes quant-verify --input input.json --report report.json --evidence pair.json \
  --context-file calculation.json > quant-check.json
```

기획 호스트에 `pair.json`과 `calculation.json`을 전달하세요. `quant-check.json`은
출처를 신뢰할 수 있는 경로로 받아야 합니다. 세 파일을 모두 바꿀 수 있다면 이 대조만으로
교체를 알아낼 수 없습니다. 아래처럼 대조값을 읽어 첫 미리보기부터 지정하세요.

```sh
binding="$(python3 -c 'import json, sys; print(json.load(sys.stdin)["context_binding"])' < quant-check.json)"
```

```sh
palamedes prompt-preview --mission mission.json --evidence pair.json --context-file calculation.json \
  --expect-context-binding "$binding" --expert-domain quant --expert-depth 2 --planning-stage direction > preview.json
```

아래 첫 명령은 모델을 호출합니다. 미리보기 후에 파일이나 옵션이 바뀌면 호출 전에
중단합니다. 기획 검증은 전달한 원문과 맥락이 그대로 쓰였는지 확인합니다.
계산을 다시 확인하려면 Quant 호스트에서 위의 두 번째 명령을 실행하세요.

```sh
palamedes planning-brief --mission mission.json --evidence pair.json --context-file calculation.json \
  --expect-context-binding "$binding" --expert-domain quant --expert-depth 2 --planning-stage direction \
  --expect-preview preview.json --output generation.json > receipt.json
palamedes planning-verify --mission mission.json --generation generation.json --receipt receipt.json \
  --evidence pair.json --context-file calculation.json --expect-context-binding "$binding"
```

`context_binding_checked`가 참이면 생산 모듈에서 받은 값과 일치합니다. 재검증에는
원래 미션과 맥락이 필요합니다. 같은 모듈의 관찰 추가·누락·순서 변경은 거부합니다.
DataGround 수집처럼 다른 모듈이 직접 제공하는 근거는 함께 쓸 수 있습니다.
그 근거의 허용 버전과 필수 여부는 출처 정책으로, 전체 입력은 미리보기로 확인하세요.
검토를 재개할 때도 같은 대조값을 지정합니다.

SDK를 쓰는 생산 모듈에서는 계산을 확인한 뒤
`palamedes_sdk.context_binding.context_binding("quant", context, pair)`로 값을
얻습니다. 기획 미리보기·생성·검증에는 이 값을 `expected_context_binding`으로 넘깁니다.

Python에서는 `palamedes_sdk.quant_planning.comparison_context(result, samples,
evidence=pair, **query)`의 반환값을 기획 미리보기와 생성, 검증의 `context`로 쓰고
`pair`를 근거로 유지합니다. 수치는 십진수 문자열입니다. 맥락이 50,000자를 넘으면
내보내기를 중단합니다. 기획 검증에서 `inputs_checked`와 `context_checked`를
모두 확인하세요. 계산값은 `observed`에 인용하지 않습니다.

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
