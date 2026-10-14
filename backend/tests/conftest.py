import pytest

from app import embed


@pytest.fixture(autouse=True)
def no_embedding_model(monkeypatch):
    """Keep tests offline: semantic recall is off unless a test turns it on with its own fake."""

    async def available(settings):
        return False

    monkeypatch.setattr(embed, "available", available)
