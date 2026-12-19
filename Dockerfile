FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 INVOICE_DB=/data/invoices.db

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY invoice_agent ./invoice_agent
COPY samples ./samples

RUN useradd --create-home appuser && mkdir -p /data && chown appuser /data
USER appuser
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"
CMD ["uvicorn", "--factory", "invoice_agent.api:create_app", "--host", "0.0.0.0", "--port", "8000"]
