FROM rust:1-slim-bookworm AS forma-builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
RUN git clone --depth 1 https://github.com/wrong-nebula/forma.git && \
    cd forma && \
    cargo build --release --bin forma

FROM python:3.13-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLBACKEND=Agg \
    MPLCONFIGDIR=/tmp/matplotlib

RUN pip install --no-cache-dir \
    numpy \
    pillow \
    matplotlib

COPY --from=forma-builder /build/forma/target/release/forma /usr/local/bin/forma

WORKDIR /sandbox
COPY server.py /sandbox/server.py

RUN useradd -m -u 1001 sandboxuser && \
    chown -R sandboxuser:sandboxuser /sandbox

USER sandboxuser

EXPOSE 8090

CMD ["python3", "/sandbox/server.py"]
