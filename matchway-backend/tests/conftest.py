import os
os.environ["MATCHWAY_STORAGE"] = "memory"

import pytest

@pytest.fixture(autouse=True)
def isolate_shared_route_cache(monkeypatch):
    from app.services import route_cache
    monkeypatch.setattr(route_cache, '_shared_route_cache', route_cache.RouteCache())


def auth_headers(user_id):
    return {'Authorization': 'Bearer test-user:' + user_id}


@pytest.fixture(autouse=True)
def isolated_auth(monkeypatch):
    from app import auth
    def verify(token):
        if token.startswith('test-user:') and token[10:]:
            return auth.AuthUser(token[10:], 'test@example.edu.in')
        raise ValueError('Invalid test token')
    monkeypatch.setattr(auth, 'verifier', verify)
    monkeypatch.setenv('DEMO_AUTO_APPROVE', 'false')


def driver_headers(user_id):
    from app import state
    state.current.profiles.upsert_profile(user_id, {"role": "driver", "status": "approved"})
    return auth_headers(user_id)
