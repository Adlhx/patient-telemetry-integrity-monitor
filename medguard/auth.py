import hashlib
import secrets
from functools import wraps
from time import time

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, session, url_for
from sqlalchemy import delete
from werkzeug.security import check_password_hash, generate_password_hash

from .catalogue import ROLES
from .models import Account, AuditRecord, LoginSession, db
from .security_events import record_denied_login

auth = Blueprint("auth", __name__)
DUMMY_HASH = generate_password_hash(secrets.token_hex())


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@auth.before_app_request
def load_account():
    g.account = None
    token = session.get("login")
    if token:
        record = db.session.get(LoginSession, digest(token))
        if record and record.expires_at > int(time()):
            g.account = db.session.get(Account, record.account_id)


def require_account(*roles):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if g.account is None:
                return redirect(url_for("auth.login"))
            if roles and g.account.role not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


@auth.app_context_processor
def form_context():
    def csrf_token():
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(32)
        return session["csrf"]
    return {"csrf_token": csrf_token, "roles": ROLES}


def check_csrf():
    expected = session.get("csrf")
    supplied = request.form.get("csrf", "")
    if not expected or not secrets.compare_digest(expected.encode(), supplied.encode()):
        abort(400)


@auth.route("/login", methods=["GET", "POST"])
def login():
    if g.account is not None:
        return redirect(url_for("views.overview"))
    if request.method == "GET":
        return render_template("login.html")
    check_csrf()
    username = request.form.get("username", "").strip().lower()
    password = request.form.get("password", "")
    account = db.session.scalar(db.select(Account).filter_by(username=username))
    if len(password) > 128 or not check_password_hash(account.password_hash if account else DUMMY_HASH, password) or account is None:
        denial = AuditRecord(action="auth.login_denied", occurred_at=int(time()))
        db.session.add(denial)
        record_denied_login(denial, request.remote_addr)
        db.session.commit()
        current_app.logger.info("authentication outcome=denied")
        return render_template("login.html", error="Invalid username or password."), 401
    now = int(time())
    token = secrets.token_urlsafe(32)
    db.session.execute(delete(LoginSession).where(LoginSession.expires_at <= now))
    db.session.add(LoginSession(token_digest=digest(token), account_id=account.id, expires_at=now + current_app.config["SESSION_TTL_SECONDS"]))
    db.session.add(AuditRecord(actor_id=account.id, action="auth.login", occurred_at=now))
    db.session.commit()
    session.clear()
    session["login"] = token
    current_app.logger.info("authentication outcome=accepted account_id=%d", account.id)
    return redirect(url_for("views.overview"))


@auth.post("/logout")
@require_account()
def logout():
    check_csrf()
    from .monitor_access import release_login
    from .simulator import begin_write

    login_digest = digest(session["login"])
    begin_write()
    release_login(login_digest, int(time()))
    db.session.execute(delete(LoginSession).where(LoginSession.token_digest == login_digest))
    db.session.add(AuditRecord(actor_id=g.account.id, action="auth.logout", occurred_at=int(time())))
    db.session.commit()
    session.clear()
    return redirect(url_for("auth.login"))

