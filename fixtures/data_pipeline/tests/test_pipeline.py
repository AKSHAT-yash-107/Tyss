"""Public reproducible tests for the data_pipeline fixture."""

import unittest
from datetime import UTC, date, datetime
from decimal import Decimal

from data_pipeline import EventRecord, IncrementalMetricsPipeline


class TestIncrementalPipeline(unittest.TestCase):
    def test_basic_incremental_aggregation(self) -> None:
        pipeline = IncrementalMetricsPipeline()
        t1 = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
        t2 = datetime(2026, 11, 1, 11, 0, tzinfo=UTC)

        report = pipeline.process_batch(
            [
                EventRecord("e1", "acme", t1, Decimal("12.50")),
                EventRecord("e2", "acme", t2, Decimal("7.25")),
            ]
        )

        self.assertEqual(report.accepted_count, 2)
        self.assertEqual(report.skipped_duplicate_count, 0)
        self.assertEqual(report.skipped_late_count, 0)
        self.assertEqual(report.new_watermark, t2)
        bucket = pipeline.get_bucket("acme", date(2026, 11, 1))
        self.assertIsNotNone(bucket)
        assert bucket is not None
        self.assertEqual(bucket.event_count, 2)
        self.assertEqual(bucket.total_amount, Decimal("19.75"))

    def test_same_timestamp_boundary_across_batches_accepted(self) -> None:
        pipeline = IncrementalMetricsPipeline()
        boundary = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)

        r1 = pipeline.process_batch([EventRecord("e1", "acme", boundary, Decimal("5.00"))])
        r2 = pipeline.process_batch([EventRecord("e2", "acme", boundary, Decimal("3.00"))])

        self.assertEqual(r1.accepted_count, 1)
        self.assertEqual(r2.accepted_count, 1)
        self.assertEqual(r2.skipped_late_count, 0)
        bucket = pipeline.get_bucket("acme", date(2026, 11, 1))
        assert bucket is not None
        self.assertEqual(bucket.event_count, 2)
        self.assertEqual(bucket.total_amount, Decimal("8.00"))

    def test_repeated_execution_is_idempotent(self) -> None:
        pipeline = IncrementalMetricsPipeline()
        t1 = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
        batch = [
            EventRecord("e1", "acme", t1, Decimal("4.00")),
            EventRecord("e1", "acme", t1, Decimal("4.00")),
        ]

        first = pipeline.process_batch(batch)
        second = pipeline.process_batch(batch)

        self.assertEqual(first.accepted_count, 1)
        self.assertEqual(first.skipped_duplicate_count, 1)
        self.assertEqual(second.accepted_count, 0)
        self.assertEqual(second.skipped_duplicate_count, 2)
        bucket = pipeline.get_bucket("acme", date(2026, 11, 1))
        assert bucket is not None
        self.assertEqual(bucket.event_count, 1)
        self.assertEqual(bucket.total_amount, Decimal("4.00"))


if __name__ == "__main__":
    unittest.main()
