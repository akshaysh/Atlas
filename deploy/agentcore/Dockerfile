# Hosted Atlas blueprint author for Amazon Bedrock AgentCore Runtime.
#
# Build from the root of the repository:
#   docker buildx build --file deploy/agentcore/Dockerfile --tag atlas-agentcore --load .
#
# AgentCore Runtime runs ARM64 images. Pin the base image to a digest for a release.
FROM --platform=linux/arm64 python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Traces must never hold prompts or blueprints.
ENV OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=false \
    AGENT_OBSERVABILITY_ENABLED=false

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir '.[agentcore]' \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin atlas

USER 10001
EXPOSE 8080

# The configuration of the runtime supplies the ATLAS_* settings, see README.md.
CMD ["python", "-m", "atlas.agentcore_http"]
