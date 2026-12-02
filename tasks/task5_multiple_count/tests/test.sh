#!/usr/bin/env bash
set -uo pipefail

REWARD_FILE="/logs/verifier/reward.txt"
mkdir -p /logs/verifier
chown root:root /logs/verifier
chmod 755 /logs/verifier
echo "0" > "$REWARD_FILE"

TMP_RUN="$(mktemp -d)"
TMP_INDEX="$TMP_RUN/git-index"
PYTEST_WORK="$(mktemp -d)"
PYTEST_REPORT_DIR="$PYTEST_WORK/report"
PYTEST_CACHE_DIR="$PYTEST_WORK/cache"
PYTEST_FEATURE_CACHE_DIR="$PYTEST_WORK/feature-cache"
PYTEST_BASETEMP="$PYTEST_WORK/basetemp"
PYTEST_TMPDIR="$PYTEST_WORK/tmp"
EXPECTED_FEATURE_FILE="$PYTEST_WORK/expected-feature-tests.json"

cleanup() {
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
    --output '$EXPECTED_FEATURE_FILE'"; then
    rm -f /opt/click-clean/tests/test_task5_multiple_count.py
    echo "0" > "$REWARD_FILE"
    exit 0
fi
rm -f /opt/click-clean/tests/test_task5_multiple_count.py

if ! python /tests/verify_helpers.py apply-src \
    --workspace /workspace \
    --clean-repo /opt/click-clean \
    --base-commit cf19179e8e2fd54c601378cec9e0d21bb12b6fb1 \
    --temp-index "$TMP_INDEX"; then
    echo "0" > "$REWARD_FILE"
    exit 0
fi

mkdir -p "$(dirname /opt/click-clean/tests/test_task5_multiple_count.py)"
cp /tests/feature_test.py /opt/click-clean/tests/test_task5_multiple_count.py
chmod 644 /opt/click-clean/tests/test_task5_multiple_count.py
chmod -R a+rX,go-w /opt/click-clean

set +e
su -s /bin/sh verifier -c "cd /opt/click-clean \
    && PYTHONDONTWRITEBYTECODE=1 TMPDIR='$PYTEST_TMPDIR' \
    pytest -c /opt/click-clean/pyproject.toml --rootdir=/opt/click-clean \
    -o 'cache_dir=$PYTEST_CACHE_DIR' --basetemp='$PYTEST_BASETEMP' \
    --junitxml='$PYTEST_REPORT_DIR/junit.xml' /opt/click-clean/tests"
PYTEST_EC=$?
set -e

if [ -f "$PYTEST_REPORT_DIR/junit.xml" ] && [ ! -L "$PYTEST_REPORT_DIR/junit.xml" ]; then
    cp "$PYTEST_REPORT_DIR/junit.xml" /logs/verifier/junit.xml
    chown root:root /logs/verifier/junit.xml
    chmod 644 /logs/verifier/junit.xml
fi

if python /tests/verify_helpers.py verify-report \
    --pytest-exit-code "$PYTEST_EC" \
    --baseline-junit /opt/baseline-junit.xml \
    --expected-feature "$EXPECTED_FEATURE_FILE" \
    --actual-junit "$PYTEST_REPORT_DIR/junit.xml"; then
    echo "1" > "$REWARD_FILE"
else
    echo "0" > "$REWARD_FILE"
fi
