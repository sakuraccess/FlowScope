# syntax=docker/dockerfile:1
# check=skip=InvalidBaseImagePlatform
# FlowScope study image: one frozen benchmark instance, pinned Claude Code, the
# instrument (hooks + output style), the bridge and the built participant UI.
# Built by `./flowscope.sh prepare`. BASE_IMAGE is the instance's SWE-bench-Live
# image (meta.json `base_image`), which provides /testbed at the pre-fix commit
# with all dependencies installed. meta.json itself never enters the image
# (.dockerignore whitelists TASK.md only).

ARG BASE_IMAGE=ubuntu:22.04
FROM ${BASE_IMAGE}
ARG INSTANCE_ID
ARG CLAUDE_CODE_VERSION=2.1.212
ARG GIT_COMMIT=unknown
USER root

# A frozen image must not silently update Claude Code between sessions.
ENV DISABLE_UPDATES=1 \
    FLOWSCOPE_INSTANCE=${INSTANCE_ID} \
    FLOWSCOPE_APP_DATA=/flowscope/data

# Node 22 (required by the pinned Claude Code) and basic editors.
RUN apt-get update && apt-get install -y --no-install-recommends \
        curl ca-certificates git nano less \
    && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y nodejs \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
    && claude --version

# One participant baseline without upstream history, so the solution commit is
# not reachable from inside the task.
RUN cd /testbed && rm -rf .git && git init -q \
    && git config user.email "study@flowscope.local" \
    && git config user.name "FlowScope Study" \
    && git add -A && git commit -qm baseline

# Claude Code runs as dev. Login state stays inside this Part's container;
# /flowscope/data receives the bridge's records. No shared login volume is used.
RUN if ! id -u dev >/dev/null 2>&1; then useradd -m -s /bin/bash dev; fi \
    && mkdir -p /flowscope/app /flowscope/data \
    && chown -R "dev:$(id -gn dev)" /home/dev /testbed /flowscope
USER dev
WORKDIR /testbed

# Checks share 60 seconds. A cold mypy cache alone can take most of that on
# Haystack, so the image carries a warm cache, kept outside /testbed and the patch.
ENV MYPY_CACHE_DIR=/home/dev/.cache/mypy
RUN if command -v mypy >/dev/null 2>&1; then \
        mkdir -p "$MYPY_CACHE_DIR"; \
        packages=$(find . -mindepth 2 -maxdepth 2 -name __init__.py \
                   -not -path './test*' -not -path './e2e/*' -not -path './docs/*' -not -path './examples/*' \
                   -not -path './.*' | cut -d/ -f2 | sort -u); \
        if [ -n "$packages" ]; then timeout 1500 mypy --cache-dir "$MYPY_CACHE_DIR" $packages >/dev/null 2>&1 || true; fi; \
    fi

COPY --chown=dev:dev instrument /testbed/.claude
COPY --chown=dev:dev datasets/instances/${INSTANCE_ID}/TASK.md /testbed/TASK.md
COPY --chown=dev:dev app/server.py /flowscope/app/server.py
COPY --chown=dev:dev app/dist /flowscope/app/dist

# `study-start` is the immutable reference the participant patch is diffed
# against (moved to the handoff commit when the researcher hands over).
RUN git add -A && git commit -qm flowscope-setup && git tag study-start

LABEL org.opencontainers.image.title="FlowScope study image" \
      flowscope.instance-id="${INSTANCE_ID}" \
      flowscope.claude-code-version="${CLAUDE_CODE_VERSION}" \
      flowscope.commit="${GIT_COMMIT}"
EXPOSE 8765
CMD ["python3", "/flowscope/app/server.py", "--host", "0.0.0.0", "--port", "8765"]
