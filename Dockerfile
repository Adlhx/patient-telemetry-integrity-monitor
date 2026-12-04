FROM python:3.13-slim
WORKDIR /lab
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY medguard medguard
COPY migrations migrations
RUN groupadd --system lab && useradd --system --gid lab --create-home lab && mkdir instance && chown lab:lab instance
USER lab
CMD ["sh", "-c", "flask --app medguard db upgrade && exec waitress-serve --listen=0.0.0.0:8000 --call medguard:create_app"]
