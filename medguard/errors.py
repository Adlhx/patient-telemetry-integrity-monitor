from time import time

from flask import Flask, g, render_template, request
from sqlalchemy.exc import OperationalError
from werkzeug.exceptions import HTTPException, InternalServerError, ServiceUnavailable

from .models import AuditRecord, db

MESSAGES = {
    400: ("Invalid request", "Reload the page and try again."),
    403: ("Access denied", "Your account does not have permission to open this page."),
    404: ("Page unavailable", "Check the address or return to the overview."),
    405: ("Method unavailable", "This address does not support that action."),
    413: ("Request too large", "Reduce the request size and try again."),
    500: ("Application error", "Try again or check the local application log."),
    503: ("Database unavailable", "Check that the local database has been initialized and is accessible."),
}


def register_error_handlers(app: Flask) -> None:
    def render_error(error: HTTPException):
        status = error.code or 500
        title, detail = MESSAGES.get(status, ("Request failed", "Check the request and try again."))
        if status == 403 and getattr(g, "account", None):
            actor_id = g.account.id
            db.session.rollback()
            db.session.add(AuditRecord(actor_id=actor_id, action="auth.access_denied", occurred_at=int(time()),
                                       details={"endpoint": request.endpoint, "method": request.method}))
            db.session.commit()
        response = error.get_response()
        if request.path.startswith("/fhir/"):
            response.content_type = "application/fhir+json"
            response.set_data(app.json.dumps({
                "resourceType": "OperationOutcome",
                "issue": [{"severity": "error", "code": "processing", "diagnostics": title}],
            }))
        else:
            if status >= 500:
                g.account = None
            response.set_data(render_template("error.html", status=status, title=title, detail=detail))
        return response

    @app.errorhandler(OperationalError)
    def database_unavailable(error):
        db.session.rollback()
        app.logger.error("database outcome=unavailable error_type=%s", type(error.orig).__name__)
        return render_error(ServiceUnavailable())

    @app.errorhandler(InternalServerError)
    def internal_error(error):
        db.session.rollback()
        return render_error(error)

    app.register_error_handler(HTTPException, render_error)
