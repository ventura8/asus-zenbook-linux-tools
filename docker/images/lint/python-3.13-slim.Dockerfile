FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

ARG TARGETARCH
ARG DEBIAN_FRONTEND=noninteractive
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash=* \
        build-essential=* \
        ca-certificates=* \
        curl=* \
        gettext=* \
        git=* \
        gnupg=* \
        libdbus-1-dev=* \
        gir1.2-adw-1=* \
        gir1.2-gtk-4.0=* \
        libglib2.0-dev=* \
        linux-libc-dev=* \
        pkg-config=* \
        python3-gi=* \
        shellcheck=* \
        systemd=* \
    && install -d -m 0755 /etc/apt/keyrings \
    && curl -fsSL --proto '=https' --tlsv1.2 \
        https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key -o /tmp/nodesource.asc \
    && gpg --batch --show-keys --with-fingerprint --with-colons /tmp/nodesource.asc | grep -Fqx 'fpr:::::::::6F71F525282841EEDAF851B42F59B5F99B1BE0B4:' \
    && gpg --batch --dearmor -o /etc/apt/keyrings/nodesource.gpg /tmp/nodesource.asc \
    && echo 'deb [signed-by=/etc/apt/keyrings/nodesource.gpg] https://deb.nodesource.com/node_24.x nodistro main' > /etc/apt/sources.list.d/nodesource.list \
    && rm -f /tmp/nodesource.asc \
    && apt-get update \
    && apt-get install -y --no-install-recommends nodejs=* \
    && npm install -g --ignore-scripts npm@12.2.3 markdownlint-cli@0.50.1 \
    && rm -rf /root/.npm \
    && rm -rf /var/lib/apt/lists/* \
    && case "${TARGETARCH}" in \
        amd64) \
            hadolint_arch=x86_64; \
            hadolint_sha256=5b4c1223c8490760ac79cc6993233a265c6f939ebd76c6abe86b4780b4753c68; \
            ;; \
        arm64) \
            hadolint_arch=arm64; \
            hadolint_sha256=61f3c19cecbc4f68966210e2af62add08648b7d321ef60e92f3710b8834cce3f; \
            ;; \
        *) echo "unsupported TARGETARCH for hadolint: ${TARGETARCH}" >&2; exit 1 ;; \
    esac \
    && curl -fsSL --proto '=https' --tlsv1.2 \
        "https://github.com/hadolint/hadolint/releases/download/v2.18.0/hadolint-linux-${hadolint_arch}" \
        -o /usr/local/bin/hadolint \
    && echo "${hadolint_sha256}  /usr/local/bin/hadolint" | sha256sum -c - \
    && chmod +x /usr/local/bin/hadolint

COPY docker/images/tests/scripts/install-poetry-deps.sh /tmp/
COPY VERSION pyproject.toml poetry.lock /opt/asus-zenbook-deps/
# Debian's PyGObject is built for the same Python 3.13; let pylint read the real bindings.
RUN echo /usr/lib/python3/dist-packages > /usr/local/lib/python3.13/site-packages/debian.pth \
    && python -c 'import gi' \
    && chmod +x /tmp/install-poetry-deps.sh \
    && PYTHON_BIN=python /tmp/install-poetry-deps.sh \
    && rm -f /tmp/install-poetry-deps.sh
ENV PATH="/opt/asus-zenbook-deps/.venv/bin:/opt/poetry-venv/bin:${PATH}"

WORKDIR /workspace
CMD ["/bin/bash"]
