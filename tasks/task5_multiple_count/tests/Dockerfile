FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates less \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 1001 -s /bin/sh verifier

RUN PIP_DISABLE_PIP_VERSION_CHECK=1 pip install --no-cache-dir \
    flit-core==3.12.0 pytest==9.2.0

RUN git clone --depth 1 --branch 8.5.1 https://github.com/pallets/click.git /opt/click-clean \
    && git -C /opt/click-clean rev-parse HEAD | grep -qx cf19179e8e2fd54c601378cec9e0d21bb12b6fb1 \
    && PIP_DISABLE_PIP_VERSION_CHECK=1 pip install --no-cache-dir \
        --no-deps --no-build-isolation -e /opt/click-clean

# Run upstream baseline suite before copying any generated feature tests into the image.
RUN mkdir -p /tmp/baseline-cache \
    && chown verifier:verifier /tmp/baseline-cache \
    && chmod -R a+rX,go-w /opt/click-clean \
    && su -s /bin/sh verifier -c "cd /opt/click-clean && PYTHONDONTWRITEBYTECODE=1 pytest \
        -c /opt/click-clean/pyproject.toml --rootdir=/opt/click-clean \
        --junitxml=/tmp/baseline-junit.xml -o cache_dir=/tmp/baseline-cache -q /opt/click-clean/tests" \
    && mv /tmp/baseline-junit.xml /opt/baseline-junit.xml \
    && rm -rf /tmp/baseline-cache

COPY test_task5_multiple_count.py /tests/feature_test.py
COPY verify_helpers.py /tests/verify_helpers.py
COPY test.sh /tests/test.sh

RUN chown -R root:root /opt/click-clean /tests /opt/baseline-junit.xml \
    && chmod -R a+rX,go-w /opt/click-clean \
    && chmod 755 /tests \
    && chmod 755 /tests/test.sh \
    && chmod 644 /tests/feature_test.py /tests/verify_helpers.py /opt/baseline-junit.xml

WORKDIR /opt/click-clean
