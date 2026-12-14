"""Re-export shim: the tables moved to one file per backend module (split Phase 2, P2-A1).

Every name this module exported before the split is still importable from here,
so ``from juli_backend.models.models import X`` keeps working until Phase 5
(owner D453). Define new tables in the module file, never here.

- ``platform_kernel``: module 1, Platform kernel
- ``data_analytics``: module 3, Data and analytics
- ``recommendations_cards``: module 4, Recommendations and cards
- ``plans_execution``: module 5, Plans, execution and measurement
- ``juli_agent``: module 6, Juli chat and agent
- ``tiktok``: module 11, TikTok
"""

# Names the pre-split module exposed through its own imports (``from ... import *``
# callers may rely on them); kept so the public surface is unchanged.
import uuid  # noqa: F401
from datetime import date, datetime  # noqa: F401
from decimal import Decimal  # noqa: F401
from typing import Any  # noqa: F401

from sqlalchemy import (  # noqa: F401
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship  # noqa: F401

from juli_backend.models.data_analytics import (
    AlertConfig,
    AlertHistory,
    AnalyticsBackfillPartition,
    AnalyticsKpiEnvelope,
    BronzeCtorPerformanceRawPayload,
    BronzeLiveHoursRawPayload,
    BronzeOrderRawPayload,
    BronzeReturnRawPayload,
    GoldKpiEnvelope,
    ImpactReading,
)
from juli_backend.models.juli_agent import (
    WRITE_MODE_LIVE,
    WRITE_MODE_SIMULATED,
    WRITE_MODES,
    RunConfirmation,
    ToolExecution,
    WorkflowOutcomeRecord,
    WorkflowRun,
    WorkflowRunEvent,
)
from juli_backend.models.plans_execution import (
    WRITE_PLATFORM_TIKTOK,
    ProductionWriteAudit,
    ProductionWriteAuthorization,
    ProductionWriteShop,
)
from juli_backend.models.platform_kernel import Shop, ShopMember, User
from juli_backend.models.recommendations_cards import (
    ActionCard,
    ActionCardApproval,
    DecisionEmissionNoveltyLedger,
    DemoExecutionRecord,
    Recommendation,
)
from juli_backend.models.tiktok import (
    AnalyticsPerformanceInterval,
    Campaign,
    Creator,
    GraphEdge,
    InventoryItem,
    Livestream,
    Order,
    OrderItem,
    Product,
    Return,
    Settlement,
    TikTokCredential,
    TikTokSyncState,
    WebhookRawEvent,
    WorkflowWebhookSignal,
)
from juli_backend.orm_base import Base  # noqa: F401

__all__ = [
    "JSON",
    "WRITE_MODES",
    "WRITE_MODE_LIVE",
    "WRITE_MODE_SIMULATED",
    "WRITE_PLATFORM_TIKTOK",
    "ActionCard",
    "ActionCardApproval",
    "AlertConfig",
    "AlertHistory",
    "AnalyticsBackfillPartition",
    "AnalyticsKpiEnvelope",
    "AnalyticsPerformanceInterval",
    "Any",
    "Base",
    "Boolean",
    "BronzeCtorPerformanceRawPayload",
    "BronzeLiveHoursRawPayload",
    "BronzeOrderRawPayload",
    "BronzeReturnRawPayload",
    "Campaign",
    "CheckConstraint",
    "Creator",
    "Date",
    "DateTime",
    "Decimal",
    "DecisionEmissionNoveltyLedger",
    "DemoExecutionRecord",
    "ForeignKey",
    "GoldKpiEnvelope",
    "GraphEdge",
    "ImpactReading",
    "Index",
    "Integer",
    "InventoryItem",
    "Livestream",
    "Mapped",
    "Numeric",
    "Order",
    "OrderItem",
    "ProcessedEvent",
    "Product",
    "ProductionWriteAudit",
    "ProductionWriteAuthorization",
    "ProductionWriteShop",
    "Recommendation",
    "Return",
    "RunConfirmation",
    "Settlement",
    "Shop",
    "ShopMember",
    "String",
    "Text",
    "TikTokCredential",
    "TikTokSyncState",
    "ToolExecution",
    "UniqueConstraint",
    "User",
    "WebhookRawEvent",
    "WorkflowOutcomeRecord",
    "WorkflowRun",
    "WorkflowRunEvent",
    "WorkflowWebhookSignal",
    "date",
    "datetime",
    "func",
    "mapped_column",
    "relationship",
    "text",
    "uuid",
]

from juli_backend.services.etl.persistence.ingest import (  # noqa: E402, F401
    ProcessedEvent,
)
