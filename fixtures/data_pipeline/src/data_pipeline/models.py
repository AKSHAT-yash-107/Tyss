"""Domain data structures for the incremental ETL pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal


@dataclass(frozen=True)
class EventRecord:
    """Single immutable usage event ingested by the pipeline."""

    event_id: str
    tenant_id: str
    occurred_at: datetime
    amount: Decimal


@dataclass(frozen=True)
class MetricBucket:
    """Aggregated daily UTC metrics for a single tenant."""

    tenant_id: str
    bucket_date: date
    event_count: int
    total_amount: Decimal


@dataclass
class WatermarkState:
    """Mutable checkpoint state persisted across incremental batches."""

    last_watermark: datetime | None = None
    processed_event_ids: set[str] = field(default_factory=set)
    buckets: dict[tuple[str, date], MetricBucket] = field(default_factory=dict)


@dataclass(frozen=True)
class BatchReport:
    """Execution summary for a single incremental batch run."""

    accepted_count: int
    skipped_duplicate_count: int
    skipped_late_count: int
    new_watermark: datetime | None
