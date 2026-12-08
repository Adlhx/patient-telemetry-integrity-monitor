import pytest


@pytest.fixture(autouse=True)
def legacy_lab_for_existing_tests(monkeypatch):
    """Existing regression tests explicitly exercise the legacy synthetic lab."""
    monkeypatch.setenv("MEDGUARD_RESEARCH_MODE", "0")
