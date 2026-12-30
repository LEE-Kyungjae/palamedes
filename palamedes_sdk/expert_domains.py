"""Starter profiles. Hosts can supply their own techniques without changing the core."""

from .expert_prompt import SelectionContext, Technique, expert_prompt, merge_techniques
from .term_matching import DEFAULT_CANDIDATE_LIMIT


def _verification_cues(*targets: tuple[str, str]) -> str:
    """Export both Korean noun phrases and object forms as ordinary literal TSV cues."""
    return "|".join(f"{noun}{suffix} {verb}" for noun, particle in targets
                    for suffix in ("", particle) for verb in ("검증", "대조"))


_GATE = Technique(
    "planning", "Decision Gate", "의사결정|승인 조건|중단 조건|통과 기준|go/no-go|stop condition|approval criteria",
    "Define the decision, evidence required and outcomes for both branches.",
    "Check that failure can stop or revise the plan before commitment.",
    "palamedes_mission/_17_scale_adaptive_plan.py#decision_gates",
)
_PROBE = Technique(
    "planning", "Validation Probe",
    "가설|불확실성|검증 계획|반증 조건|반증 기준|assumption|hypothesis|hypotheses|test whether|falsification criteria",
    "Separate observations from assumptions and propose a probe for each unknown.",
    "Check that each probe can disconfirm its assumption.",
    "palamedes_mission/_17_scale_adaptive_plan.py#knowledge_ledger",
)

PLANNING = (
    Technique("planning", "Interface Contract",
              "연결 모듈|모듈 연결|모듈 계약|입출력 계약|인터페이스 계약|모듈 연동|모듈 간 연동|모듈 경계|"
              "module interface|input/output contract|module integration|module boundary|module boundaries|"
              "module handoff|module handoffs",
              "Define the inputs, outputs, authority and evidence each module owns.",
              "Replay a successful handoff and reject a failed or incompatible upstream result.",
              "palamedes_sdk/modules.py#run_module"),
    _GATE,
    _PROBE,
    Technique("planning", "Dependency Mapping", "의존성|선행 조건|dependencies|dependency|prerequisite|prerequisites",
              "Map each requirement to a provider or an external dependency.",
              "Identify unresolved requirements before scheduling dependent phases.",
              "palamedes_mission/_17_scale_adaptive_plan.py#components"),
    Technique("planning", "Decision Analysis",
              "대안 비교|해결책 비교|전략 선택|대안 선택|상충 관계|compare alternatives|compare the alternatives|trade-off analysis",
              "필수 조건을 적용한 뒤 비용과 위험, 복구 가능성을 같은 기준으로 비교한다",
              "선택한 근거와 결론이 바뀌는 조건을 기록한다",
              "https://www.nasa.gov/reference/6-8-decision-analysis/"),
    Technique("planning", "Citation Verification",
              _verification_cues(("인용", "을"), ("인용문", "을"), ("인용 근거", "를"),
                                 ("인용 원문", "을"), ("인용 출처", "를"), ("근거 문장", "을"))
              + "|verify citations|verify the citations|verify the citation|verify each citation|"
              "check citations|check the citations|check the citation|check each citation|"
              "citation accuracy|citation sources|verify the cited statements|"
              "cited statements against their original sources",
              "기획에 인용한 문장과 근거 ID를 별도 보관한 원문과 대조하고 직접 인용한 실행 기록의 순서를 확인한다",
              "인용문이 같아도 다른 실행 기록으로 바뀌면 거부한다. 원문과 일치해도 주장의 타당성은 따로 판단한다",
              "palamedes_sdk/modules.py#verify_parent_observations"),
)

QUANT = (
    Technique("quant", "Point-in-Time Analysis",
              "백테스트|backtest|시점 편향|미래 정보|판단 시점|기준 시각 이후|기준 시점 이후|미래 데이터 누수|"
              "look-ahead bias|lookahead bias|look ahead bias|point-in-time data",
              "Separate event_time, known_at and collected_at at the decision cutoff.",
              "Exclude information unavailable at the cutoff and rerun the comparison.",
              "investment_intelligence/adapters/dataground.py#DataGroundEvidenceAdapter"),
    Technique("quant", "Brier Score",
              "확률 예측|예측 확률|브라이어 점수|브라이어 스코어|브리어 점수|시나리오 확률|시나리오별 확률|"
              "probability forecast|probability forecasts|brier loss|scenario probability|scenario probabilities",
              "예측 당시의 확률과 확정된 결과를 대조하고 단일 이진 사건의 제곱오차(0~1)와 "
              "전체 시나리오의 제곱오차 합(0~2)을 구분한다",
              "두 시나리오라도 전체 합을 쓰면 두 항을 모두 더한다. "
              "같은 척도의 확정 건만 평균을 내고 미확정 건수는 따로 센다",
              "https://scikit-learn.org/stable/modules/generated/sklearn.metrics.brier_score_loss.html"),
    Technique("quant", "Time Series Cross-Validation",
              "워크포워드 검증|워크포워드 평가|시계열 교차 검증|walk-forward validation|walk forward validation|walk-forward evaluation|rolling forecasting origin|time series cross validation",
              "평가 시점을 순서대로 옮기며 각 시점까지 사용할 수 있던 자료로만 학습한다",
              "구간별 학습 종료 시각과 예측 기간을 대조하고 같은 예측 기간의 오차를 비교한다",
              "https://otexts.com/fpp3/toolbox.html#sec-tscv"),
    Technique("quant", "Decimal Arithmetic",
              "십진수 연산|십진수 비교|수치 정밀도 오류|수치 정밀도 손실|부동소수점 반올림 오차|"
              "정수와 실수 비교|정수 실수 비교|decimal comparison|decimal precision loss|decimal precision error|"
              "numeric precision loss|floating-point rounding error|floating-point rounding errors",
              "입력값의 십진 표기를 기준으로 원자료와의 일치 여부, 차이와 증감 방향을 판정한다",
              "자릿수 차이가 큰 두 수와 값이 1만큼 다른 큰 정수 쌍으로 검산한다. "
              "입력 전에 반올림으로 잃은 자릿수는 복원할 수 없다",
              "https://docs.python.org/3/library/decimal.html"),
    Technique("quant", "Data Vintage",
              "정정 전 값|정정 전 수치|정정 전 지표|정정 후 지표|수정 전 지표|정정본 반영 시점|정정값 반영 시점|"
              "첫 발표값|최초 발표값|당시 발표값|최초 발표치|지표 정정 이력|통계 정정 이력|"
              "data vintages|release vintage|vintage dates|unrevised values|unrevised data|first release values|"
              "latest revision to the first release|revision history for this indicator|"
              "original release with the revised observation",
              "같은 관측 시점의 최초 발표값과 정정값을 구분하고 기준 시각까지 공개·수집된 버전을 고른다",
              "원장을 쓰면 등록 시각도 확인한다. 정정본을 사용할 수 있게 된 직전과 직후를 재현해 선택된 버전과 값을 대조한다",
              "https://fred.stlouisfed.org/docs/api/fred/series_observations.html#vintage_dates"),
)

COLLECTION = (
    Technique("collection", "Source Capture",
              "수집 체계|원본 수집|수집 원본|출처 추적|데이터 수집|수집 이력|수집 모듈|"
              "raw capture|raw snapshot|collection module",
              "Retain the original artifact with source ID, capture ID and collection time.",
              "Trace a curated record to the original capture and verify replay.",
              "DataGround docs/multimodal-dw-architecture.md"),
    Technique("collection", "Data Lineage",
              "데이터 계보|데이터 리니지|변환 이력|정제 이력|변환 경로|재처리|transformation history|replay",
              "Link raw, staging and curated records through each transformation.",
              "Compare replayed records and locate the first divergent transformation.",
              "DataGround docs/multimodal-dw-architecture.md"),
    Technique("collection", "Fixity Check",
              "원본 무결성|파일 무결성|파일 체크섬|체크섬 검증|체크섬을 검증|file integrity|stored checksum|verify the checksum|checksum verification",
              "저장한 원본의 바이트 수와 체크섬을 처음 기록한 값과 대조한다",
              "같은 크기의 파일에서 일부 바이트를 바꿨을 때도 불일치를 감지하는지 확인한다",
              "https://www.dpconline.org/handbook/technical-solutions-and-tools/fixity-and-checksums"),
    Technique("collection", "Deduplication",
              "중복 수집|중복 적재|중복 레코드|중복 행 제거|중복 데이터 제거|duplicate records|duplicate ingestion|deduplicate rows",
              "출처와 레코드 식별자, 수정 버전을 기준으로 같은 자료의 재전송을 구분한다",
              "같은 버전을 다시 받아도 한 번만 집계하고 정정본은 따로 남는지 확인한다",
              "https://spark.apache.org/docs/latest/streaming/apis-on-dataframes-and-datasets.html#streaming-deduplication"),
    Technique("collection", "Storage Reconciliation",
              "저장소 대조|수집 파일 대조|파일과 DB 대조|파일과 메타데이터 대조|미등록 파일|누락 파일 대조|"
              "archive reconciliation|unmanifested files|orphaned manifests",
              "저장 경로별 파일과 등록 내역을 대조하고 DB의 고유 레코드 수와 파일 수를 구분한다",
              "미등록 파일, 파일이 없는 등록 내역, 누락 레코드, 중복 경로, 부분 파일과 손상을 따로 센다. "
              "개별 자료를 사용할 때는 해당 원본을 다시 확인한다",
              "DataGround airflow/dags/utils/storage_contract.py#assess_storage_reconciliation"),
    Technique("collection", "Row-Level Validation",
              _verification_cues(("원본 행", "을"), ("원본 레코드", "를"), ("적재 행", "을"),
                                 ("적재한 행", "을"), ("적재된 행", "을"))
              + "|등록 필드와 원본 값|원본 필드와 등록값|적재한 행을 원본과 대조|"
              "원본과 적재 행|원본 행과 적재 행|적재 행과 원본 행|row validation|row level validation|"
              "stored row against the raw file|registered fields with the source row|"
              "ingested row against the source|source row against the imported row|"
              "each row against the source|source and target rows",
              "저장한 원본의 레코드 위치에서 등록된 필드만 읽고 적재한 행의 같은 필드와 대조한다",
              "파일이 같아도 다른 행을 가리키거나 필드가 없거나 값이 다르면 거부한다. 파일만 검사했다면 행은 미검증으로 남긴다",
              "palamedes_sdk/dataground_artifacts.py#StoredArtifactCheck"),
)


BUILTIN_TECHNIQUES = PLANNING + QUANT + COLLECTION


def domain_techniques(domain, domains=(), catalog=()):
    """Combine built-ins with only the catalog domains explicitly selected by the host."""
    allowed = {domain, *domains}
    return merge_techniques(item for item in (*BUILTIN_TECHNIQUES, *catalog) if item.domain in allowed)


def planning_techniques(domains=(), catalog=()):
    return domain_techniques("planning", domains, catalog)


def planning_selection(mission: dict, *, candidate_limit: int = DEFAULT_CANDIDATE_LIMIT) -> SelectionContext:
    """Recognize paired fields in selected missions and chat handoffs without scanning evidence."""
    def text(value):
        return isinstance(value, str) and bool(value.strip())

    def restrictions(key):
        value = mission.get(key)
        if isinstance(value, (list, tuple)):
            return tuple(v for v in value if text(v))
        return (value,) if text(value) else ()

    matches = []
    if text(mission.get("consequential_choice")) and text(mission.get("success_signal")):
        matches.append((_GATE, ("consequential_choice", "success_signal")))
    if text(mission.get("next_probe")):
        for key in ("falsifiers", "hypotheses"):
            values = mission.get(key)
            if isinstance(values, (list, tuple)) and values and all(map(text, values)):
                matches.append((_PROBE, ("next_probe", key)))
                break
    return SelectionContext(tuple(matches), restrictions("non_goals"), restrictions("constraints"),
                            candidate_limit=candidate_limit)


def planning_field_advice(mission: dict, request: str) -> tuple[dict, ...]:
    """Replay the built-in advice eligible for attribution to structured mission fields."""
    selection = planning_selection(mission)
    eligible = expert_prompt(request, "planning", (item for item, _ in selection.field_matches),
                             selection=selection)
    return tuple(eligible.get("techniques", ()))
