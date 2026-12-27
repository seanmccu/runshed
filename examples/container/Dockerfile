# runshed in a container, serving Linux jobs: each job still gets its own single-use sbx microVM, which sbx starts
# in here. Built from the clone it's in: docker compose build, in this folder (docs/setup.md, "In a container").

# The base image by tag and digest. Its date is also the date of the Ubuntu packages (SNAPSHOT below), which
# tests/check_repo.py checks.
FROM ubuntu:noble-20261120.1@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391

# uv, the version CI uses (tests/check_repo.py checks), to install runshed from uv.lock
COPY --from=ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f /uv /usr/local/bin/uv

# Ubuntu's packages as they were on the base image's date (snapshot.ubuntu.com), so a build is reproducible. The
# snapshot server is HTTPS only, and the base image has no CA certificates: those come first, without checking the
# server's certificate. apt still checks Ubuntu's signature on the snapshot's index and each package's hash against
# it, so nothing can be swapped in; from then on the certificate is checked too. Then sbx, from its Ubuntu 24.04
# package: the version and sha256 runshed's defaults pin ([linux.sbx]).
ARG SNAPSHOT=20261120T000000Z
COPY src/runshed/defaults/config.toml examples/container/get-sbx.py /tmp/build/
RUN echo "APT::Snapshot \"${SNAPSHOT}\";" > /etc/apt/apt.conf.d/50snapshot \
    && apt-get -o Acquire::https::Verify-Peer=false update \
    && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::https::Verify-Peer=false install -y \
        --no-install-recommends ca-certificates \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends python3 \
    && python3 /tmp/build/get-sbx.py /tmp/build/config.toml /tmp/build/sbx.deb \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends /tmp/build/sbx.deb \
    && rm -rf /var/lib/apt/lists/* /tmp/build

# runshed from this clone, its dependencies exactly as uv.lock pins them, with Ubuntu's Python 3.12
ENV UV_PYTHON_DOWNLOADS=never UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/runshed
WORKDIR /tmp/runshed
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable --no-cache --python /usr/bin/python3 && rm -rf /tmp/runshed

# A normal user, uid 1000 (instead of the image's ubuntu): the container runs as it, never as root
RUN userdel --remove ubuntu && useradd --create-home --uid 1000 --shell /bin/bash runner
COPY examples/container/start.sh /usr/local/bin/runshed-start
ENV PATH=/opt/runshed/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
USER runner
WORKDIR /home/runner
CMD ["runshed-start"]
