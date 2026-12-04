FROM python:3.13-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLBACKEND=Agg \
    MPLCONFIGDIR=/tmp/matplotlib

RUN pip install --no-cache-dir \
    numpy \
    pillow \
    matplotlib

WORKDIR /sandbox
COPY server.py /sandbox/server.py

RUN useradd -m -u 1001 sandboxuser && \
    chown -R sandboxuser:sandboxuser /sandbox

USER sandboxuser

EXPOSE 8090

CMD ["python3", "/sandbox/server.py"]
