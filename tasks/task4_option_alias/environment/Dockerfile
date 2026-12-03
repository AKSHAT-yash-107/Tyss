FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates less tmux \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 1000 -s /bin/bash agent

RUN PIP_DISABLE_PIP_VERSION_CHECK=1 pip install --no-cache-dir \
    flit-core==3.12.0 pytest==9.2.0

RUN git clone --depth 1 --branch 8.5.1 https://github.com/pallets/click.git /workspace \
    && git -C /workspace rev-parse HEAD | grep -qx cf19179e8e2fd54c601378cec9e0d21bb12b6fb1 \
    && PIP_DISABLE_PIP_VERSION_CHECK=1 pip install --no-cache-dir \
        --no-deps --no-build-isolation -e /workspace \
    && chown -R agent:agent /workspace

USER agent
WORKDIR /workspace
