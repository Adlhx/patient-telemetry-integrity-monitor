from time import time

import click
from flask.cli import with_appcontext
from flask_migrate import upgrade
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from werkzeug.security import generate_password_hash

from .catalogue import ROLES
from .models import Account, AuditRecord, db


def credentials(username: str) -> tuple[str, str]:
    username = username.strip().lower()
    if not 1 <= len(username) <= 64 or not username.isascii() or not all(
        character.isalnum() or character in "._-" for character in username
    ):
        raise click.ClickException("Use 1–64 letters, numbers, dots, underscores or hyphens.")
    password = click.prompt("Password", hide_input=True, confirmation_prompt=True)
    if not 12 <= len(password) <= 128:
        raise click.ClickException("Use a password between 12 and 128 characters.")
    return username, generate_password_hash(password)


def provision(username: str, password_hash: str, role: str, action: str) -> None:
    account = Account(username=username, password_hash=password_hash, role=role)
    db.session.add(account)
    try:
        db.session.flush()
        db.session.add(AuditRecord(actor_id=None, action=action, occurred_at=int(time())))
        db.session.commit()
    except IntegrityError as error:
        db.session.rollback()
        raise click.ClickException("Could not create the account. Check that the username is unique and the database is upgraded.") from error
    click.echo(f"Created {username} ({ROLES[role]}).")


@click.command("setup")
@click.option("--username", prompt=True)
@with_appcontext
def setup(username: str) -> None:
    """Upgrade the SQLite database and create its first administrator."""
    username, password_hash = credentials(username)
    upgrade()
    db.session.execute(text("BEGIN IMMEDIATE"))
    if db.session.scalar(db.select(Account.id).filter_by(role="administrator").limit(1)) is not None:
        db.session.rollback()
        raise click.ClickException("An administrator already exists. Setup did not change any accounts.")
    provision(username, password_hash, "administrator", "setup.account_created")


@click.command("create-user")
@click.argument("username")
@click.option("--role", type=click.Choice(ROLES), default="clinical-viewer", show_default=True)
@with_appcontext
def create_user(username: str, role: str) -> None:
    """Create a local account in an initialized database."""
    username, password_hash = credentials(username)
    provision(username, password_hash, role, "cli.account_created")
