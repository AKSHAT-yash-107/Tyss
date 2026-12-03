#!/usr/bin/env bash
set -uo pipefail

REWARD_FILE="/logs/verifier/reward.txt"
mkdir -p /logs/verifier
chown root:root /logs/verifier
chmod 755 /logs/verifier
echo "0.0" > "$REWARD_FILE"

TMP_RUN="$(mktemp -d)"
chmod 700 "$TMP_RUN"
TMP_INDEX="$TMP_RUN/git-index"
PYTEST_WORK="$(mktemp -d)"
PYTEST_REPORT_DIR="$PYTEST_WORK/report"
PYTEST_CACHE_DIR="$PYTEST_WORK/cache"
PYTEST_FEATURE_CACHE_DIR="$PYTEST_WORK/feature-cache"
PYTEST_BASETEMP="$PYTEST_WORK/basetemp"
PYTEST_TMPDIR="$PYTEST_WORK/tmp"
WORKER_EXPECTED_FILE="$PYTEST_WORK/expected-feature-tests.json"
EXPECTED_FEATURE_FILE="$TMP_RUN/expected-feature-tests.json"
AUTHORITATIVE_JUNIT="$TMP_RUN/junit.xml"
EVENT_LOG_FILE="$TMP_RUN/pytest-events.json"
BASELINE_JUNIT_COPY="$TMP_RUN/baseline-junit.xml"

cleanup() {
    chmod 644 /opt/baseline-junit.xml /tests/feature_test.py 2>/dev/null || true
    rm -rf "$TMP_RUN" "$PYTEST_WORK"
}
trap cleanup EXIT

mkdir -p "$PYTEST_REPORT_DIR" "$PYTEST_CACHE_DIR" "$PYTEST_FEATURE_CACHE_DIR" "$PYTEST_TMPDIR"
chown -R verifier:verifier "$PYTEST_WORK"
chmod 700 "$PYTEST_WORK"

# Collect untrusted feature tests as non-root on clean repo BEFORE applying agent src changes.
mkdir -p "$(dirname /opt/click-clean/tests/test_task5_multiple_count.py)"
cp /tests/feature_test.py /opt/click-clean/tests/test_task5_multiple_count.py
chmod 644 /opt/click-clean/tests/test_task5_multiple_count.py
chmod -R a+rX,go-w /opt/click-clean

if ! su -s /bin/sh verifier -c "cd /opt/click-clean \
    && PYTHONDONTWRITEBYTECODE=1 TMPDIR='$PYTEST_TMPDIR' \
    python /tests/verify_helpers.py record-expected \
    --repo /opt/click-clean \
    --feature-test /opt/click-clean/tests/test_task5_multiple_count.py \
    --cache-dir '$PYTEST_FEATURE_CACHE_DIR' \
    --output '$WORKER_EXPECTED_FILE'"; then
    rm -f /opt/click-clean/tests/test_task5_multiple_count.py
    echo "0.0" > "$REWARD_FILE"
    exit 0
fi
mv "$WORKER_EXPECTED_FILE" "$EXPECTED_FEATURE_FILE"
chown root:root "$EXPECTED_FEATURE_FILE"
chmod 600 "$EXPECTED_FEATURE_FILE"
rm -f /opt/click-clean/tests/test_task5_multiple_count.py

if ! python /tests/verify_helpers.py apply-src \
    --workspace /workspace \
    --clean-repo /opt/click-clean \
    --base-commit cf19179e8e2fd54c601378cec9e0d21bb12b6fb1 \
    --temp-index "$TMP_INDEX"; then
    echo "0.0" > "$REWARD_FILE"
    exit 0
fi

mkdir -p "$(dirname /opt/click-clean/tests/test_task5_multiple_count.py)"
cp /tests/feature_test.py /opt/click-clean/tests/test_task5_multiple_count.py
chmod 644 /opt/click-clean/tests/test_task5_multiple_count.py
chmod -R a+rX,go-w /opt/click-clean

cp /opt/baseline-junit.xml "$BASELINE_JUNIT_COPY"
chown root:root "$BASELINE_JUNIT_COPY"
chmod 600 "$BASELINE_JUNIT_COPY"
chmod 600 /opt/baseline-junit.xml /tests/feature_test.py

set +e
python /tests/verify_helpers.py run-pytest \
    --repo /opt/click-clean \
    --test-suite /opt/click-clean/tests \
    --feature-dest /opt/click-clean/tests/test_task5_multiple_count.py \
    --user verifier \
    --cache-dir "$PYTEST_CACHE_DIR" \
    --basetemp "$PYTEST_BASETEMP" \
    --tmpdir "$PYTEST_TMPDIR" \
    --actual-junit "$PYTEST_REPORT_DIR/junit.xml" \
    --authoritative-junit "$AUTHORITATIVE_JUNIT" \
    --event-log "$EVENT_LOG_FILE"
PYTEST_EC=$?
set -e

if [ -f "$AUTHORITATIVE_JUNIT" ] && [ ! -L "$AUTHORITATIVE_JUNIT" ]; then
    cp "$AUTHORITATIVE_JUNIT" /logs/verifier/junit.xml
    chown root:root /logs/verifier/junit.xml
    chmod 644 /logs/verifier/junit.xml
fi

python /tests/verify_helpers.py verify-report \
    --pytest-exit-code "$PYTEST_EC" \
    --baseline-junit "$BASELINE_JUNIT_COPY" \
    --expected-feature "$EXPECTED_FEATURE_FILE" \
    --actual-junit "$AUTHORITATIVE_JUNIT" \
    --event-log "$EVENT_LOG_FILE" \
    --reward-file "$REWARD_FILE" || true
