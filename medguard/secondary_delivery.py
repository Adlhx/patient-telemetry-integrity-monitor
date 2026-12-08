"""Send the chosen replay row through an actual local protocol listener."""
from time import time, time_ns
from uuid import uuid4

from flask import current_app
from werkzeug.serving import make_server

from .experiments import fhir_round_trip, serve
from .mllp import Receiver, exchange_ack, parse_ack
from .models import Transmission, db
from .secondary import reference
from .tamper import make_signal


def prepare_delivery(device, replay, row):
    identifier = str(uuid4())
    return replay.protocol, identifier, make_signal(
        replay.protocol, device, row.values, int(time()), time_ns(), identifier, reference(row),
    )


def deliver(prepared):
    protocol, identifier, fixture = prepared
    app = current_app._get_current_object()
    if protocol == "FHIR":
        def dispatch(environ, start_response):
            environ["medguard.experiment"] = {"secondary_only": True}
            return app.wsgi_app(environ, start_response)
        with serve(make_server("127.0.0.1", 0, dispatch)) as port:
            fhir_round_trip(port, fixture)
    else:
        with serve(Receiver(app, "127.0.0.1", 0, {})) as port:
            parse_ack(exchange_ack(fixture["body"].encode("ascii"), port), identifier)
    return db.session.scalar(db.select(Transmission.outcome).filter_by(message_id=identifier)
                             .order_by(Transmission.id.desc()).limit(1))
