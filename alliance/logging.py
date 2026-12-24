"""Application-only logging for the server lifespan."""

import logging
from contextlib import contextmanager


@contextmanager
def application_logging(level):
    logger = logging.getLogger("alliance")
    previous_level, previous_propagate = logger.level, logger.propagate
    handler = next((h for h in logger.handlers if h.name == "alliance.stderr"), None)
    owned = handler is None
    if owned:
        handler = logging.StreamHandler()
        handler.name = "alliance.stderr"
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
    try:
        yield
    finally:
        if owned:
            logger.removeHandler(handler)
            handler.close()
        logger.setLevel(previous_level)
        logger.propagate = previous_propagate
