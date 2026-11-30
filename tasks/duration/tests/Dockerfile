FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates less \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 1001 -s /bin/sh verifier

RUN pip install --no-cache-dir flit-core==3.12.0 pytest==9.2.0

RUN git clone --depth 1 --branch 8.5.1 https://github.com/pallets/click.git /opt/click-clean \
    && git -C /opt/click-clean rev-parse HEAD | grep -qx "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1" \
    && pip install --no-cache-dir --no-deps --no-build-isolation -e /opt/click-clean

COPY test_duration.py /tests/feature_test.py
COPY verify_helpers.py /tests/verify_helpers.py
COPY test.sh /tests/test.sh

RUN mkdir -p /tmp/baseline-cache /tmp/feature-cache \
    && cd /opt/click-clean \
    && PYTHONDONTWRITEBYTECODE=1 pytest \
        -c /opt/click-clean/pyproject.toml \
        --rootdir=/opt/click-clean \
        --junitxml=/opt/baseline-junit.xml \
        -o cache_dir=/tmp/baseline-cache \
        -q /opt/click-clean/tests \
    && mkdir -p "$(dirname '/opt/click-clean/tests/test_types/test_Duration.py')" \
    && cp /tests/feature_test.py /opt/click-clean/tests/test_types/test_Duration.py \
    && PYTHONDONTWRITEBYTECODE=1 python /tests/verify_helpers.py record-expected \
        --repo /opt/click-clean \
        --feature-test /opt/click-clean/tests/test_types/test_Duration.py \
        --output /opt/expected-feature-tests.json \
    && rm -f /opt/click-clean/tests/test_types/test_Duration.py \
    && rm -rf /tmp/baseline-cache /tmp/feature-cache \
    && chown -R root:root /opt/click-clean /tests \
        /opt/baseline-junit.xml /opt/expected-feature-tests.json \
    && chmod -R a+rX,go-w /opt/click-clean \
    && chmod 755 /tests \
    && chmod 755 /tests/test.sh \
    && chmod 644 /tests/feature_test.py /tests/verify_helpers.py \
        /opt/baseline-junit.xml /opt/expected-feature-tests.json

WORKDIR /opt/click-clean
