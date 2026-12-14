ARG BASE_IMAGE
FROM ${BASE_IMAGE}

ARG ORIGINAL_USER=dev

USER root

RUN npm install -g @openai/codex@0.172.0 \
    && codex --version

USER ${ORIGINAL_USER}
