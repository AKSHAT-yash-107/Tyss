"""Incremental ETL aggregation pipeline with watermark and idempotency bugs."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

from data_pipeline.models import (
    BatchReport,
    EventRecord,
    MetricBucket,
    WatermarkState,
)


def _validate_event(event: EventRecord) -> None:
    """Validate an incoming event record before aggregation."""
    if not event.event_id.strip():
        raise ValueError("event_id must not be empty.")
    if not event.tenant_id.strip():
        raise ValueError("tenant_id must not be empty.")
    if event.occurred_at.tzinfo is None or event.occurred_at.utcoffset() is None:
        raise ValueError("occurred_at must be timezone-aware.")
    if not event.amount.is_finite() or event.amount < Decimal("0"):
        raise ValueError("amount must be a finite non-negative Decimal.")


class IncrementalMetricsPipeline:
    """Processes usage event batches incrementally into daily UTC buckets."""

    def __init__(self, state: WatermarkState | None = None) -> None:
        self._state = state if state is not None else WatermarkState()

    @property
    def state(self) -> WatermarkState:
        """Return current checkpoint state."""
        return self._state

    def get_bucket(self, tenant_id: str, bucket_date: date) -> MetricBucket | None:
        """Return the aggregated bucket for a tenant and UTC date, if present."""
        return self._state.buckets.get((tenant_id, bucket_date))

    def process_batch(self, events: list[EventRecord]) -> BatchReport:
        """Process a batch of events incrementally and return a BatchReport."""
        accepted = 0
        skipped_duplicate = 0
        skipped_late = 0
        batch_seen: set[str] = set()
        max_seen_at: datetime | None = self._state.last_watermark

        for event in events:
            _validate_event(event)

            if event.event_id in batch_seen:
                skipped_duplicate += 1
                continue

            if (
                self._state.last_watermark is not None
                and event.occurred_at <= self._state.last_watermark
            ):
                skipped_late += 1
                continue

            batch_seen.add(event.event_id)
            self._state.processed_event_ids.add(event.event_id)

            bucket_date = event.occurred_at.date()
            key = (event.tenant_id, bucket_date)
            existing = self._state.buckets.get(key)
            if existing is None:
                self._state.buckets[key] = MetricBucket(
                    tenant_id=event.tenant_id,
                    bucket_date=bucket_date,
                    event_count=1,
                    total_amount=event.amount,
                )
            else:
                self._state.buckets[key] = MetricBucket(
                    tenant_id=event.tenant_id,
                    bucket_date=bucket_date,
                    event_count=existing.event_count + 1,
                    total_amount=existing.total_amount + event.amount,
                )

            accepted += 1
            if max_seen_at is None or event.occurred_at > max_seen_at:
                max_seen_at = event.occurred_at

        self._state.last_watermark = max_seen_at
        return BatchReport(
            accepted_count=accepted,
            skipped_duplicate_count=skipped_duplicate,
            skipped_late_count=skipped_late,
            new_watermark=self._state.last_watermark,
        )

    @staticmethod
    def _to_utc(dt: datetime) -> datetime:
        """Convert a timezone-aware datetime to UTC."""
        return dt.astimezone(UTC)
