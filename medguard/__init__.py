import logging
import os

from dotenv import load_dotenv
from flask import Flask
from flask_migrate import Migrate
from sqlalchemy import event, text

from . import audit_chain  # Register the audit append hook.
from .config import environment_config, validate_config
from .models import db


def create_app(config: dict | None = None) -> Flask:
    app = Flask(__name__, instance_relative_config=True)
    load_dotenv(dotenv_path=".env")
    app.config.from_mapping(environment_config())
    if config:
        app.config.update(config)
    validate_config(app.config)
    app.logger.setLevel(logging.INFO)
    os.makedirs(app.instance_path, exist_ok=True)
    db.init_app(app)
    with app.app_context():
        @event.listens_for(db.engine, "connect")
        def sqlite_settings(connection, _record):
            connection.execute("PRAGMA foreign_keys = ON")

    Migrate(app, db)
    from .access_views import access
    from .analytics import analytics
    from .experiments import experiments
    from .reports import reports
    from .auth import auth
    from .dataset_views import datasets
    from .quarantine import quarantine
    from .case_views import cases
    from .commands import create_user, setup
    from .errors import register_error_handlers
    from .inventory import inventory
    from .mllp import receiver_command
    from .monitor_views import monitors
    from .network import network
    from .simulator import monitor_worker
    from .tamper import tamper
    from .telemetry import telemetry
    from .views import views

    app.register_blueprint(auth)
    app.register_blueprint(datasets)
    app.register_blueprint(access)
    app.register_blueprint(analytics)
    app.register_blueprint(experiments)
    app.register_blueprint(reports)
    app.register_blueprint(quarantine)
    app.register_blueprint(cases)
    app.register_blueprint(telemetry)
    app.register_blueprint(tamper)
    app.register_blueprint(views)
    app.register_blueprint(monitors)
    app.register_blueprint(network)
    app.register_blueprint(inventory)
    app.cli.add_command(create_user)
    app.cli.add_command(setup)
    app.cli.add_command(monitor_worker)
    app.cli.add_command(receiver_command)
    register_error_handlers(app)

    @app.get("/health")
    def health():
        db.session.execute(text("SELECT position FROM audit_head WHERE id = 1")).scalar_one()
        return {"status": "ready"}

    @app.after_request
    def response_headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        return response

    return app
