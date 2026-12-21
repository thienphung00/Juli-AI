"""R3 (D468b): a Connector read window is not a metric window.

The Connector re-reads 30 days of every daily dataset (60 for the long datasets) so late
settlements land; the screens show 7 / 30 / 90-day metric windows. Both used to be spelled
``WINDOW_DAYS``, so a "30" in a review could mean either. The two now have their own names:
``ingest.freshness.CONNECTOR_READ_WINDOW_DAYS`` / ``CONNECTOR_LONG_READ_WINDOW_DAYS`` for the
read windows and ``metrics.window_sum.METRIC_WINDOW_DAYS`` for the metric windows.
"""

from __future__ import annotations

from juli_backend.services.ingest import freshness, read_days
from juli_backend.services.metrics.window_sum import METRIC_WINDOW_DAYS


def test_the_connector_read_windows_are_named_as_read_windows() -> None:
    assert freshness.CONNECTOR_READ_WINDOW_DAYS == read_days.WINDOW_DAYS == 30
    assert freshness.CONNECTOR_LONG_READ_WINDOW_DAYS == read_days.LONG_WINDOW_DAYS == 60


def test_the_metric_windows_are_a_separate_name() -> None:
    assert METRIC_WINDOW_DAYS == {"7d": 7, "30d": 30, "90d": 90}
    assert "CONNECTOR_READ_WINDOW_DAYS" in freshness.__all__
    assert "CONNECTOR_LONG_READ_WINDOW_DAYS" in freshness.__all__
