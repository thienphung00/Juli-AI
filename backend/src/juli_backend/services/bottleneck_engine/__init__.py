"""Bottleneck engine core (ETL-B1): pure, windows in, ranked signals out. See MODULE.md."""

from .engine import run_engine
from .inputs import (
    CardKey,
    EngineInput,
    EngineParams,
    EngineResult,
    HiddenStrategy,
    ItemSeries,
    MinCounts,
    PeriodSums,
    Signal,
    Skipped,
    Strategy,
)

__all__ = [
    "CardKey",
    "EngineInput",
    "EngineParams",
    "EngineResult",
    "HiddenStrategy",
    "ItemSeries",
    "MinCounts",
    "PeriodSums",
    "Signal",
    "Skipped",
    "Strategy",
    "run_engine",
]
