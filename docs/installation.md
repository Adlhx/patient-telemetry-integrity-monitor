# Installation guide

MedGuard is a local university research lab using fictional devices, patients and vital signs. Use an isolated lab workstation with Docker Engine or Docker Desktop and the Docker Compose v2 plugin. Python 3.13 and Git are needed for the optional host test suite. Builds need access to the Python base image and dependency packages once. The running application uses bundled frontend assets and local services.

## Build and configure

From the repository root:

```sh
cp -n .env.example .env
python3 -c 'import secrets; print(secrets.token_urlsafe(48)); print(secrets.token_urlsafe(48))'
```

Put the two different generated values in `MEDGUARD_SESSION_KEY` and `MEDGUARD_HMAC_KEY` in `.env`. Keep that file private. The defaults publish management at `http://127.0.0.1:8000`. If the port is already in use, set `MEDGUARD_DASHBOARD_PORT` to an available local port.

```sh
docker compose build
docker compose up -d --no-build --pull never --wait
docker compose ps
docker compose exec medguard flask --app medguard setup
```

Setup prompts for a unique administrator name and a 12–128 character password. On an existing volume, sign in with the existing account. The dashboard runs migrations before serving traffic. Add a separate investigator for independent approval:

```sh
docker compose exec medguard flask --app medguard create-user reviewer --role investigator
```

The existing SQLite file stays in the `lab-data` volume. Wait for all services to report healthy before beginning a demonstration. Use the [operator steps](user-manual.md) to send fixtures and run an experiment.

## Offline operation and shutdown

After building, `docker compose up -d --no-build --pull never --wait` uses the two local images. For a different offline host of the same architecture, transfer an image archive and load it before starting:

```sh
docker image save -o medguard-lab-images.tar medguard-lab-app:local medguard-lab-gateway:local
docker image load -i medguard-lab-images.tar
```

Create separate secrets on the destination. Stop in dependency order with `docker compose down`; it preserves the volume. For a backup, stop the stack before copying the SQLite file or taking a volume backup. Volume removal is reserved for deliberately resetting a disposable lab.

Check `docker compose ps` and `docker compose logs medguard fhir-receiver mllp-receiver` for startup errors. The health endpoints intentionally return minimal status information.

## Host development and verification

```sh
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
flask --app medguard setup
flask --app medguard run --host 127.0.0.1 --port 8000
```

Use separate terminals for `flask --app medguard monitor-worker` and `flask --app medguard mllp-receiver`. In host development, Flask also handles FHIR ingestion on localhost. Use `flask --app medguard db upgrade` for an existing host database. The full test suite needs loopback socket permission.

- [Test plan](test-plan.md)
- [Recorded test results](test-results.md)
- [Docker startup ordering](https://docs.docker.com/compose/how-tos/startup-order/)

## Secondary dataset profile

Research mode is enabled by default. After updating, rebuild the images and restart Compose with `docker compose build` then `docker compose up -d --no-build --pull never --wait`. The dashboard applies the additive migration before serving. For host development, apply `flask --app medguard db upgrade`. Upload the original files through [Secondary Dataset Management](secondary-data.md). The checksum manifest is bundled, so import does not require Internet access after the recording has been downloaded. To run the older synthetic demonstration, set `MEDGUARD_RESEARCH_MODE=0` explicitly alongside the existing demo setting.
