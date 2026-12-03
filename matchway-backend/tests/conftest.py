import os
os.environ["MATCHWAY_STORAGE"] = "memory"

import pytest

@pytest.fixture(autouse=True)
def isolate_shared_route_cache(monkeypatch):
    from app.services import route_cache
    monkeypatch.setattr(route_cache, '_shared_route_cache', route_cache.RouteCache())
