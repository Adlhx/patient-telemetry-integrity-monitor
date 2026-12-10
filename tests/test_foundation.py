from html import unescape
from time import time

from flask import url_for
from flask_migrate import upgrade
from sqlalchemy import inspect, text
from werkzeug.security import check_password_hash, generate_password_hash

from medguard import create_app
from medguard.models import Account, AuditRecord, IntegrityEvent, LoginSession, db
from medguard.navigation import GROUPS
from medguard.telemetry import ENDPOINT, signed_headers

PASSWORD = "an original lab passphrase"
CONFIG = {
    "SECRET_KEY": "foundation-test-session" * 2,
    "HMAC_KEY": "foundation-test-telemetry" * 2,
    "TESTING": True,
}


def make_app(tmp_path):
    return create_app({**CONFIG, "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'foundation.sqlite'}"})


def sign_in(client, username, password=PASSWORD):
    assert client.get("/login").status_code == 200
    with client.session_transaction() as session:
        csrf = session["csrf"]
    return client.post("/login", data={"username": username, "password": password, "csrf": csrf})


def test_first_run_setup_and_admin_navigation(tmp_path):
    app = make_app(tmp_path)
    runner = app.test_cli_runner()
    setup_input = f"{PASSWORD}\n{PASSWORD}\n"
    created = runner.invoke(args=["setup", "--username", "lab-admin"], input=setup_input)
    assert created.exit_code == 0, created.output
    repeated = runner.invoke(args=["setup", "--username", "second-admin"], input=setup_input)
    assert repeated.exit_code == 1
    assert "already exists" in repeated.output
    with app.app_context():
        account = db.session.scalar(db.select(Account))
        assert account.username == "lab-admin"
        assert account.password_hash != PASSWORD
        assert check_password_hash(account.password_hash, PASSWORD)
        assert set(inspect(db.engine).get_table_names()) >= {
            "account", "role", "login_session", "ward", "synthetic_patient", "virtual_device",
            "transmission", "verified_observation", "integrity_event", "incident",
            "investigation_step", "audit_record", "test_run",
        }

    client = app.test_client()
    assert sign_in(client, "lab-admin").status_code == 302
    dashboard = client.get("/").get_data(as_text=True)
    assert "No verified heart-rate readings" in dashboard
    assert "data-chart=" not in dashboard
    assert 'class="vital"' not in dashboard
    assert "RESEARCH SIMULATION" not in dashboard
    with app.test_request_context():
        pages = [
            (label, page, url_for(page.endpoint, **({"slug": slug} if page.endpoint == "views.planned" else {})))
            for label, group in GROUPS.items() for slug, page in group.items()
        ]
    for label, page, address in pages:
        assert (f'href="{address}"' in dashboard) == (label != "Research")
        response = client.get(address)
        assert response.status_code == 200, address
        html = unescape(response.get_data(as_text=True))
        assert page.title in html or page.endpoint == "views.overview"
        if page.endpoint == "views.planned":
            assert "Planned for a later phase" in html
    assert "Acute Medicine" in client.get("/hospital").get_data(as_text=True)
    assert "SIM-MON-03" in client.get("/monitors").get_data(as_text=True)
    assert "Sign-in accepted" in client.get("/audit").get_data(as_text=True)


def test_old_schema_upgrade_preserves_accounts_sessions_and_rejections(tmp_path):
    app = make_app(tmp_path)
    hashed = generate_password_hash(PASSWORD)
    with app.app_context():
        upgrade(revision="904821a2acd3")
        db.session.execute(text("INSERT INTO account VALUES (1, 'legacy', :hash, 'auditor')"), {"hash": hashed})
        db.session.execute(
            text("INSERT INTO login_session VALUES ('legacy-session', 1, :expires)"),
            {"expires": int(time()) + 3600},
        )
        db.session.execute(text("INSERT INTO transmission VALUES (1, 1700000000, NULL, 'signature')"))
        db.session.commit()
        upgrade()
        assert db.session.get(Account, 1).password_hash == hashed
        assert db.session.get(LoginSession, "legacy-session").account_id == 1
        assert db.session.scalar(db.select(IntegrityEvent)).reason == "signature"
        assert db.session.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
        assert db.session.execute(text("PRAGMA foreign_key_check")).all() == []


def test_viewer_permissions_and_custom_errors(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    assert client.get("/hospital").status_code == 302
    assert client.get("/unknown").status_code == 404
    assert client.post("/login", data={"csrf": "invalid"}).status_code == 400
    with app.app_context():
        upgrade()
        db.session.add(Account(username="viewer", role="clinical-viewer", password_hash=generate_password_hash(PASSWORD)))
        db.session.commit()
    assert sign_in(client, "viewer", "wrong").status_code == 401
    assert sign_in(client, "viewer").status_code == 302
    html = client.get("/").get_data(as_text=True)
    for path in ("/audit", "/roles", "/integrity", "/transmissions", "/modules/tamper"):
        assert f'href="{path}"' not in html
        forbidden = client.get(path)
        assert forbidden.status_code == 403
        assert "Access denied" in forbidden.get_data(as_text=True)
    api_error = client.get("/fhir/r4/Observation/invalid-id")
    assert api_error.status_code == 404
    assert api_error.json["resourceType"] == "OperationOutcome"
    with app.app_context():
        assert db.session.scalar(db.select(AuditRecord).filter_by(action="auth.login_denied"))


def test_chart_and_integrity_page_use_stored_events(tmp_path):
    app = make_app(tmp_path)
    with app.app_context():
        upgrade()
        db.session.add(Account(username="analyst", role="security-analyst", password_hash=generate_password_hash(PASSWORD)))
        db.session.commit()
    client = app.test_client()
    assert sign_in(client, "analyst").status_code == 302
    headers, observation = signed_headers(CONFIG["HMAC_KEY"], "SIM-MON-03", 74)
    assert client.post(ENDPOINT, headers=headers, json=observation).status_code == 201
    headers, observation = signed_headers("different lab fixture key", "SIM-MON-03", 112)
    assert client.post(ENDPOINT, headers=headers, json=observation).status_code == 401
    history = client.get("/?monitor=SIM-MON-03").get_data(as_text=True)
    assert 'data-chart="heart-rate"' in history
    assert "74 bpm" in history
    assert "112 bpm" not in history
    assert 'data-chart="outcomes"' in client.get("/transmissions").get_data(as_text=True)
    assert "HMAC mismatch" in client.get("/integrity").get_data(as_text=True)
