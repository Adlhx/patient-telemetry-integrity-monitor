import os

from sqlalchemy.engine import make_url


def environment_config() -> dict:
    return {
        "RESEARCH_MODE": os.environ.get("MEDGUARD_RESEARCH_MODE", "1") == "1",
        "CONTAINER_GATEWAY": os.environ.get("MEDGUARD_CONTAINER_GATEWAY") == "1",
        "MANAGEMENT_ONLY": os.environ.get("MEDGUARD_MANAGEMENT_ONLY") == "1",
        "SECRET_KEY": os.environ.get("MEDGUARD_SESSION_KEY"),
        "HMAC_KEY": os.environ.get("MEDGUARD_HMAC_KEY"),
        "SQLALCHEMY_DATABASE_URI": os.environ.get("MEDGUARD_DATABASE") or "sqlite:///medguard.sqlite",
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Strict",
        "SESSION_COOKIE_SECURE": os.environ.get("MEDGUARD_SECURE_COOKIE") == "1",
        "SESSION_TTL_SECONDS": os.environ.get("MEDGUARD_SESSION_TTL", "1800"),
        "MAX_CONTENT_LENGTH": 8192,
        "TRUSTED_HOSTS": ["127.0.0.1", "localhost"],
    }


def validate_config(config: dict) -> None:
    keys = [config["SECRET_KEY"], config["HMAC_KEY"]]
    if any(not isinstance(key, str) or len(key) < 32 for key in keys) or keys[0] == keys[1]:
        raise RuntimeError("Set distinct MEDGUARD_SESSION_KEY and MEDGUARD_HMAC_KEY secrets of at least 32 characters.")
    if make_url(config["SQLALCHEMY_DATABASE_URI"]).get_backend_name() != "sqlite":
        raise RuntimeError("MEDGUARD_DATABASE must be a SQLite URL.")
    try:
        ttl = int(config["SESSION_TTL_SECONDS"])
        if not 60 <= ttl <= 86400:
            raise ValueError
    except (ValueError, TypeError) as error:
        raise RuntimeError("MEDGUARD_SESSION_TTL must be an integer from 60 to 86400 seconds.") from error
    config["SESSION_TTL_SECONDS"] = ttl
