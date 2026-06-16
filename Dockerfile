# ─────────────────────────────────────────────────────────────
# Online Compiler API — Render-compatible Docker image
#
# All runtimes are installed directly inside this image.
# No Docker socket / Docker-in-Docker required.
# Deploy on Render as a Web Service → Docker environment.
# ─────────────────────────────────────────────────────────────
FROM python:3.11-alpine

# Install language runtimes + build tools in one layer
RUN apk add --no-cache \
    build-base \
    g++ \
    openjdk17-jdk \
    php83 \
    bash

# Put Java binaries on PATH
ENV JAVA_HOME=/usr/lib/jvm/default-jvm
ENV PATH="${PATH}:${JAVA_HOME}/bin"

# Verify every runtime is available at build time (fails fast if missing)
RUN echo "=== Runtime versions ===" && \
    python3  --version            && \
    g++      --version | head -1  && \
    javac    -version             && \
    (php83 -v || php -v)          && \
    echo "=== All checks done ==="

# App setup
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py .

# Temp execution directory (chmod 777 so subprocess can write)
RUN mkdir -p /tmp/compiler_exec && chmod 777 /tmp/compiler_exec

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]