import io

import pytest

from app.core.monitoring import configure_logging, logger


@pytest.fixture
def capture():
    """Everything the service writes to its log."""
    configure_logging()
    stream = io.StringIO()
    previous = logger.handlers[0].setStream(stream)
    yield stream
    logger.handlers[0].setStream(previous)
