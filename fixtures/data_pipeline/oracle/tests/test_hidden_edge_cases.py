"""Hidden edge-case tests for the data_pipeline fixture."""

import unittest
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

from data_pipeline import EventRecord, IncrementalMetricsPipeline


class TestHiddenPipelineEdgeCases(unittest.TestCase):
    def test_utc_date_bucketing_across_timezone_offsets(self) -> None:
        pipeline = IncrementalMetricsPipeline()
        ist = timezone(timedelta(hours=5, minutes=30))
        # 2026-11-02 01:00+05:30 == 2026-11-01 19:30 UTC
        dt_ist = datetime(2026, 11, 2, 1, 0, tzinfo=ist)

        report = pipeline.process_batch([EventRecord("e-tz", "acme", dt_ist, Decimal("9.99"))])
        self.assertEqual(report.accepted_count, 1)
        self.assertEqual(report.new_watermark, dt_ist.astimezone(UTC))
        self.assertIsNone(pipeline.get_bucket("acme", date(2026, 11, 2)))
        bucket = pipeline.get_bucket("acme", date(2026, 11, 1))
        assert bucket is not None
        self.assertEqual(bucket.total_amount, Decimal("9.99"))

    def test_strictly_late_event_rejected_without_mutating_buckets(self) -> None:
        pipeline = IncrementalMetricsPipeline()
        t2 = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
        t1 = datetime(2026, 11, 1, 11, 59, 59, tzinfo=UTC)

        pipeline.process_batch([EventRecord("e2", "acme", t2, Decimal("10.00"))])
        late_report = pipeline.process_batch([EventRecord("e1", "acme", t1, Decimal("99.00"))])

        self.assertEqual(late_report.accepted_count, 0)
        self.assertEqual(late_report.skipped_late_count, 1)
        bucket = pipeline.get_bucket("acme", date(2026, 11, 1))
        assert bucket is not None
        self.assertEqual(bucket.event_count, 1)
        self.assertEqual(bucket.total_amount, Decimal("10.00"))

    def test_failed_batch_is_atomic_on_retry(self) -> None:
        pipeline = IncrementalMetricsPipeline()
        t1 = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
        t2 = datetime(2026, 11, 1, 10, 5, tzinfo=UTC)

        with self.assertRaises(ValueError):
            pipeline.process_batch(
                [
                    EventRecord("e1", "acme", t1, Decimal("5.00")),
                    EventRecord("e2", "acme", t2, Decimal("-1.00")),
                ]
            )

        self.assertIsNone(pipeline.state.last_watermark)
        self.assertEqual(pipeline.state.processed_event_ids, set())
        self.assertIsNone(pipeline.get_bucket("acme", date(2026, 11, 1)))

        retry_report = pipeline.process_batch([EventRecord("e1", "acme", t1, Decimal("5.00"))])
        self.assertEqual(retry_report.accepted_count, 1)
        bucket = pipeline.get_bucket("acme", date(2026, 11, 1))
        assert bucket is not None
        self.assertEqual(bucket.total_amount, Decimal("5.00"))

    def test_empty_batch_is_noop(self) -> None:
        pipeline = IncrementalMetricsPipeline()
        report = pipeline.process_batch([])
        self.assertEqual(report.accepted_count, 0)
        self.assertEqual(report.skipped_duplicate_count, 0)
        self.assertEqual(report.skipped_late_count, 0)
        self.assertIsNone(report.new_watermark)


if __name__ == "__main__":
    unittest.main()
