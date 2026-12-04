FROM python:3.13-slim AS gateway
WORKDIR /gateway
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY medguard/fixture_gateway.py medguard/gateway_service.py ./
USER 65534:65534
CMD ["python", "gateway_service.py"]

FROM python:3.13-slim AS application
WORKDIR /lab
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY medguard medguard
COPY migrations migrations
RUN groupadd --system lab && useradd --system --gid lab --create-home lab && mkdir instance && chown lab:lab instance
USER lab
CMD ["sh", "-c", "flask --app medguard db upgrade && python -m medguard.compose_lab demo-start && exec waitress-serve --listen=0.0.0.0:8000 --call medguard:create_app"]
