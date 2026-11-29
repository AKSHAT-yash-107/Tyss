# Data Pipeline Integrity Fixture

## Problem Statement

`IncrementalMetricsPipeline` in `src/data_pipeline/pipeline.py` aggregates tenant usage events incrementally across batches into daily UTC buckets (`MetricBucket`) while tracking a high-watermark timestamp and previously processed event IDs.

Observed defects in production replays:

1. **Boundary drops:** Events arriving with `occurred_at == last_watermark` in a subsequent batch are dropped as late, even when their `event_id` has never been processed. Only events strictly earlier than `last_watermark` (`occurred_at < last_watermark`) should be rejected as late.
2. **Cross-batch duplicate double-counting:** Deduplication only inspects `event_id` values within the current batch instead of checking committed `processed_event_ids`, causing overlapping replays to inflate totals.
3. **Non-atomic batch mutation & UTC bucketing:** Invalid records (e.g., negative amount, naive timestamp, blank IDs) mutate state for earlier records before raising `ValueError`, and buckets are keyed by local `occurred_at.date()` instead of UTC date.

## Running Tests

```bash
pytest -q tests
```
