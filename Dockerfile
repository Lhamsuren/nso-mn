# python:3.13-slim, pinned 2027-01-02
FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src/ src/
COPY deploy/constraints.txt deploy/constraints.txt
RUN pip install --no-cache-dir -c deploy/constraints.txt ".[mcp]"
USER 10001:10001
HEALTHCHECK --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).close()"
CMD ["nso-mn-mcp","--http","--host","0.0.0.0","--port","8000","--allowed-host","mongoldata.cloud"]
