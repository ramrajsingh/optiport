from datetime import datetime

import pytest

from optiport.booking.store import Store
from optiport.config import IST, Settings
from optiport.orchestrator import Orchestrator


@pytest.fixture
def settings() -> Settings:
    return Settings(geocoder="offline", router="offline", db_path=":memory:", _env_file=None)


@pytest.fixture
def store() -> Store:
    return Store(":memory:")


@pytest.fixture
def orch(settings, store) -> Orchestrator:
    return Orchestrator(settings, calibration=store.calibration)


@pytest.fixture
def weekday_evening() -> datetime:
    return datetime(2026, 12, 31, 18, 30, tzinfo=IST)  # Thursday, peak


@pytest.fixture
def sunday_noon() -> datetime:
    return datetime(2027, 1, 3, 12, 0, tzinfo=IST)
