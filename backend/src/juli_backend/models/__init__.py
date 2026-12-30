"""SQLAlchemy ORM models."""

from juli_backend.models import agent_chat as agent_chat  # Juli tab tables (migration 137)
from juli_backend.models.agent_tables import (  # ETL-G4 (170)
    BasketMixDaily,
    OrderValueBandDaily,
    PackPriceDaily,
    ProductPairDaily,
    SalesByHourDaily,
)
from juli_backend.models.bottleneck_signals import BottleneckSignal
from juli_backend.models.businesses import Business, BusinessInvite, BusinessMember
from juli_backend.models.card_content_specs import CardContentSpec
from juli_backend.models.card_events import CardEvent
from juli_backend.models.card_groups import CardGroup, CardGroupMember
from juli_backend.models.consent import DataUseConsent, PooledContributorSet
from juli_backend.models.content_analysis import ContentAnalysis
from juli_backend.models.decision_cards import (  # ETL-R5 (migration 169)
    DecisionCard,
    DecisionPlan,
    DecisionPlanCard,
    DecisionReadSwitch,
)
from juli_backend.models.decision_reasons import DecisionReason
from juli_backend.models.history import (
    ExternalChange,
    ProductSnapshot,
    PromotionActivity,
    PromotionActivityProduct,
    RunBaseline,
)
from juli_backend.models.ingest import (
    IngestDatasetStatus,
    IngestPairingCode,
    IngestRawPayload,
    IngestToken,
    PlatformDailyMetric,
)
from juli_backend.models.ingestion import ShopIngestionState
from juli_backend.models.kpi_contracts import (
    KpiAdjustment,
    KpiContract,
    KpiExclusion,
    KpiForecast,
    KpiTarget,
    LeverPlan,
)
from juli_backend.models.lever_flows import (
    LeverCalibration,
    RunLeverFlow,
    RunLeverPhoto,
    RunMeasurementFinal,
)
from juli_backend.models.llm_call_log import LLMCallLog
from juli_backend.models.market import (
    MarketKeywordMetric,
    MarketKeywordSnapshot,
    MarketListingSnapshot,
)
from juli_backend.models.metric_windows import MetricBaseline, MetricWindow
from juli_backend.models.models import *  # noqa: F403
from juli_backend.models.ops import (
    OpsAuditLog,
    OpsReviewerAccount,
    OpsShopDailySummary,
    OpsShopInvite,
    OpsShopSettings,
    OpsSimScenario,
    OpsStaff,
    OpsSystemSetting,
)
from juli_backend.models.order_costs import (
    OrderCostFetch,
    OrderFinanceTransaction,
    OrderPriceDetail,
)
from juli_backend.models.planned_changes import PlannedChangeImport, PlannedChangeRef
from juli_backend.models.platform_data import (
    PlatformItem,
    PlatformPeriodMetric,
    PlatformProductFlag,
    PlatformPromotion,
)
from juli_backend.models.pseudonym_keys import ShopPseudonymKey
from juli_backend.models.run_changes import (
    RunRevertQuestion,
    RunWriteValue,
    ShopRule,
    ShopRuleVersion,
)
from juli_backend.models.sale_calendar import SaleCalendarEntry
from juli_backend.models.sc_advisor import (
    ScCompetitorFact,
    ScCompetitorMatch,
    ScCompetitorProduct,
    ScKeywordSnapshot,
    ScReadLog,
)
from juli_backend.models.shop_diagnosis import (
    ShopDailyProduct,
    ShopDailyStream,
    ShopDiagnosisReport,
    ShopMetricRanking,
)
from juli_backend.models.shop_keywords import ShopKeywordSeed
from juli_backend.models.shop_proposals import (
    ShopProposal,
    ShopProposalApproval,
    ShopProposalCodeCounter,
    ShopProposalExecution,
    ShopProposalResult,
)
from juli_backend.models.shopee_connector import (
    ShopeeConnectorCommand,
    ShopeeConnectorState,
    ShopeeConnectorTokenState,
)
from juli_backend.models.shopee_credentials import ShopeeCredential
from juli_backend.models.shopee_fill import ShopeeFillJob
from juli_backend.models.shopee_metrics import (
    CampaignMetricsDaily,
    ProductChannelMetricsDaily,
    ShopChannelMetricsDaily,
    ShopeePlanBaseSnapshot,
    ShopeeProductMetricsDaily,
    ShopeeShopMetricsDaily,
    ShopeeSourceMetricsDaily,
    ShopFactsStatus,
)
from juli_backend.models.shopee_opportunities import ShopeeOpportunity
from juli_backend.models.shopee_plans import (
    ShopRecoChangeSet,
    ShopRecoPlan,
    ShopRecoPlanCard,
    ShopRecoPlanCounter,
    ShopRecoPlanGroup,
    ShopRecoPlanGroupMember,
)
from juli_backend.models.shopee_profit import (
    AdCampaignPurpose,
    AdsChangeLog,
    PlatformFeeFormula,
    PlatformItemSnapshot,
    ProductImageAsset,
    ShopeeAffiliateLine,
    ShopeeOrderIncome,
    ShopeeOrderLine,
    ShopHealthDaily,
)
from juli_backend.models.shopee_recommendations import ShopeeRecoCalibration, ShopeeSimPriorRun
from juli_backend.models.sku_keyword_daily import (
    AdsKeywordMetricsDaily,
    AdsKeywordSetting,
    SkuMetricsDaily,
)
from juli_backend.models.stock_alert import (
    ShopeeSkuTracking,
    ShopeeStockAlertSend,
    ShopeeStockAlertUnsubscribe,
    ShopeeStockHistory,
)
from juli_backend.models.subscriptions import ShopSubscriptionPeriod
from juli_backend.models.tiktok_business import (
    TikTokAdsCampaign,
    TikTokAdsLink,
    TikTokBusinessGrant,
)
from juli_backend.models.trial_signups import TrialSignup

#: Imported for their side effect: register `shop_ingestion_state`,
#: `shop_diagnosis_reports`, `shop_metric_rankings`, the P8-C tables, P10-A's
#: `decision_reasons` and the P10-B tables on `Base.metadata`.
_REGISTERED_OUTSIDE_MODELS_PY = (
    ScCompetitorFact,
    ScCompetitorMatch,
    ScCompetitorProduct,
    ScKeywordSnapshot,
    ScReadLog,
    AdsKeywordMetricsDaily,
    AdsKeywordSetting,
    SkuMetricsDaily,
    Business,
    BusinessInvite,
    BusinessMember,
    ShopIngestionState,
    ShopDiagnosisReport,
    ShopMetricRanking,
    RunWriteValue,
    ShopRule,
    RunRevertQuestion,
    DecisionCard,  # ETL-R5 (169)
    DecisionPlan,
    DecisionPlanCard,
    DecisionReadSwitch,
    DecisionReason,
    RunLeverFlow,
    RunLeverPhoto,
    LeverCalibration,
    RunMeasurementFinal,
    OrderPriceDetail,
    OrderFinanceTransaction,
    OrderCostFetch,
    ContentAnalysis,
    OpsStaff,
    OpsAuditLog,
    OpsShopSettings,
    OpsSimScenario,
    OpsShopInvite,
    OpsShopDailySummary,
    ShopDailyStream,
    ShopDailyProduct,
    OpsSystemSetting,
    OpsReviewerAccount,
    ShopSubscriptionPeriod,
    ProductSnapshot,
    PromotionActivity,
    PromotionActivityProduct,
    ExternalChange,
    RunBaseline,
    IngestPairingCode,
    IngestToken,
    IngestRawPayload,
    PlatformDailyMetric,
    IngestDatasetStatus,
    CardGroup,
    CardGroupMember,
    TrialSignup,
    CardEvent,
    CardContentSpec,
    DataUseConsent,
    PooledContributorSet,
    ShopPseudonymKey,
    LLMCallLog,
    PlatformPeriodMetric,
    PlatformItem,
    PlatformProductFlag,
    PlatformPromotion,
    KpiContract,
    KpiTarget,
    KpiAdjustment,
    KpiExclusion,
    LeverPlan,
    KpiForecast,
    MarketListingSnapshot,
    BottleneckSignal,  # ETL-B4 (172)
    MetricWindow,  # ETL-B18 (162)
    MetricBaseline,
    BasketMixDaily,  # ETL-G4 (170)
    OrderValueBandDaily,
    ProductPairDaily,
    SalesByHourDaily,
    PackPriceDaily,
    MarketKeywordSnapshot,
    ShopProposal,
    ShopProposalApproval,
    ShopProposalExecution,
    ShopProposalResult,
    ShopProposalCodeCounter,
    ShopRecoPlan,
    ShopRecoPlanCard,
    ShopRecoPlanCounter,
    ShopRecoPlanGroup,
    ShopRecoPlanGroupMember,
    ShopRecoChangeSet,
    ShopeePlanBaseSnapshot,
    ShopeeProductMetricsDaily,
    ShopeeShopMetricsDaily,
    ShopeeSourceMetricsDaily,
    CampaignMetricsDaily,
    ProductChannelMetricsDaily,
    ShopChannelMetricsDaily,
    ShopFactsStatus,
    ShopeeConnectorCommand,
    ShopeeConnectorState,
    ShopeeConnectorTokenState,
    ShopeeSkuTracking,
    ShopeeStockAlertSend,
    ShopeeStockAlertUnsubscribe,
    ShopeeStockHistory,
    ShopeeFillJob,
    PlannedChangeImport,
    PlannedChangeRef,
    MarketKeywordMetric,
    ShopKeywordSeed,
    ShopRuleVersion,
    PlatformItemSnapshot,
    ProductImageAsset,
    ShopeeOrderIncome,
    ShopeeOrderLine,
    ShopeeAffiliateLine,
    PlatformFeeFormula,
    SaleCalendarEntry,
    AdCampaignPurpose,
    ShopHealthDaily,
    AdsChangeLog,
    ShopeeSimPriorRun,
    ShopeeOpportunity,
    ShopeeRecoCalibration,
    TikTokBusinessGrant,
    TikTokAdsLink,
    TikTokAdsCampaign,
    ShopeeCredential,
)
