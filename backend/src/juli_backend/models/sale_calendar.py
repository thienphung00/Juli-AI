"""The platform sale calendar (D470, migration ``157_r1_sale_calendar``).

One row = one platform campaign span (``start_day`` .. ``end_day``, every day in it counts as a
sale day). Platform reference data, no shop data: ``juli_ops`` writes, ``juli_app`` reads
(``non_tenant``, the ``platform_fee_formulas`` shape). Read through ``facts/calendar.py`` only.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import CheckConstraint, Date, DateTime, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from juli_backend.orm_base import Base

#: the platforms a row may name
SALE_CALENDAR_PLATFORMS: tuple[str, ...] = ("shopee", "tiktok")
#: GLOSSARY "Sale calendar kinds" (D487 Q-C)
SALE_CALENDAR_KINDS: tuple[str, ...] = ("mega", "mid-month", "payday", "tet", "other")


class SaleCalendarEntry(Base):
    __tablename__ = "sale_calendar"
    __table_args__ = (
        UniqueConstraint("platform", "kind", "start_day", name="uq_sale_calendar_key"),
        CheckConstraint("platform IN ('shopee', 'tiktok')", name="ck_sale_calendar_platform"),
        CheckConstraint(
            "kind IN ('mega', 'mid-month', 'payday', 'tet', 'other')", name="ck_sale_calendar_kind"
        ),
        CheckConstraint("end_day >= start_day", name="ck_sale_calendar_span"),
        CheckConstraint(
            "peak_day IS NULL OR (peak_day >= start_day AND peak_day <= end_day)",
            name="ck_sale_calendar_peak",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    platform: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(16))
    start_day: Mapped[date] = mapped_column(Date)
    end_day: Mapped[date] = mapped_column(Date)
    #: informational only (GLOSSARY): every day of the span counts
    peak_day: Mapped[date | None] = mapped_column(Date, nullable=True)
    #: where the dates come from: ``base_rule`` for a seeded row, else the platform's own page
    source: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
