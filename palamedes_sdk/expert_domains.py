"""Starter profiles. Hosts can supply their own techniques without changing the core."""

from .expert_prompt import Technique

PLANNING = (
    Technique("planning", "Interface Contract", "연결 모듈|모듈 연결|모듈 계약|module interface",
              "Define the inputs, outputs, authority and evidence each module owns.",
              "Replay a successful handoff and reject a failed or incompatible upstream result.",
              "palamedes_sdk/modules.py#run_module"),
    Technique("planning", "Decision Gate", "의사결정|승인 조건|중단 조건|go/no-go",
              "Define the decision, evidence required and outcomes for both branches.",
              "Check that failure can stop or revise the plan before commitment.",
              "palamedes_planning_brief.py#decision_gates"),
    Technique("planning", "Validation Probe", "가설|불확실성|검증 계획|assumption|hypothesis",
              "Separate observations from assumptions and propose a probe for each unknown.",
              "Check that each probe can disconfirm its assumption.",
              "palamedes_planning_brief.py#knowledge_ledger"),
    Technique("planning", "Dependency Mapping", "의존성|선행 조건|dependencies",
              "Map each requirement to a provider or an external dependency.",
              "Identify unresolved requirements before scheduling dependent phases.",
              "palamedes_planning_brief.py#components"),
)

QUANT = (
    Technique("quant", "Point-in-Time Analysis", "백테스트|backtest|시점 편향|미래 정보|판단 시점",
              "Separate event_time, known_at and collected_at at the decision cutoff.",
              "Exclude information unavailable at the cutoff and rerun the comparison.",
              "investment_intelligence/adapters/dataground.py#DataGroundEvidenceAdapter"),
    Technique("quant", "Brier Score", "확률 예측|예측 확률|probability forecast",
              "Pair each probability forecast with its resolved binary outcome.",
              "Report mean squared error over resolved forecasts and count pending outcomes.",
              "Palamedes Investment Intelligence README / Prediction Ledger"),
)

COLLECTION = (
    Technique("collection", "Source Capture", "수집 체계|원본 수집|출처 추적|데이터 수집|수집 이력",
              "Retain the original artifact with source ID, capture ID and collection time.",
              "Trace a curated record to the original capture and verify replay.",
              "DataGround docs/multimodal-dw-architecture.md"),
    Technique("collection", "Data Lineage", "데이터 계보|변환 이력|재처리|replay",
              "Link raw, staging and curated records through each transformation.",
              "Compare replayed records and locate the first divergent transformation.",
              "DataGround docs/multimodal-dw-architecture.md"),
)


def planning_techniques(domains=(), catalog=()):
    """Combine built-ins with only the catalog domains explicitly selected by the host."""
    allowed = {"planning", *domains}
    return tuple(item for item in (*PLANNING, *QUANT, *COLLECTION, *catalog) if item.domain in allowed)
