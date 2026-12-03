FROM python:3.11-slim

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    RAG_V2_DEVICE=cpu \
    RAG_V2_HOST=0.0.0.0 \
    RAG_V2_PORT=8899

WORKDIR /app

RUN pip install --no-cache-dir -i ${PIP_INDEX_URL} \
    --extra-index-url https://download.pytorch.org/whl/cpu \
    torch==2.6.0+cpu

COPY deploy/requirements-linux-cpu.txt /tmp/requirements-linux-cpu.txt
RUN pip install --no-cache-dir -i ${PIP_INDEX_URL} -r /tmp/requirements-linux-cpu.txt \
    && rm -f /tmp/requirements-linux-cpu.txt

COPY . /app/rag_v2

EXPOSE 8899

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8899/health', timeout=3)" || exit 1

CMD ["uvicorn", "rag_v2.server:app", "--host", "0.0.0.0", "--port", "8899", "--workers", "1", "--no-proxy-headers"]
