from app.storage.notifications import NotificationInbox
from fastapi.testclient import TestClient
from app.main import app
from app import state
from conftest import auth_headers


def test_inbox_restart_and_ownership(tmp_path):
    path = str(tmp_path / 'inbox.db')
    inbox = NotificationInbox(path)
    inbox.publish(['a','a','b'], 'cancel', 'Updated plan')
    event = inbox.list('a')['items'][0]['id']
    assert inbox.list('a')['unread'] == 1
    assert not inbox.acknowledge('b', event)
    assert inbox.acknowledge('a', event)
    inbox.db.close()
    restored = NotificationInbox(path)
    assert restored.list('a')['unread'] == 0
    assert restored.list('b')['unread'] == 1
    restored.db.close()


def test_inbox_api_auth():
    state.reset()
    state.current.notifications.publish(['a'], 'cancel', 'Updated plan')
    client = TestClient(app)
    assert client.get('/notifications').status_code == 401
    event = client.get('/notifications', headers=auth_headers('a')).json()['items'][0]['id']
    assert client.post(f'/notifications/{event}/ack', headers=auth_headers('b')).status_code == 404
    assert client.post(f'/notifications/{event}/ack', headers=auth_headers('a')).status_code == 200
    assert client.get('/notifications', headers=auth_headers('a')).json()['unread'] == 0


def test_active_booking_is_account_scoped():
    from test_shared_routing import book, C
    from test_stabilization import service
    state.reset()
    state.current.rides = service()
    svc = state.current.rides
    result = book(svc, 'a', C)
    svc.user_of_rider.put('a', 'owner')
    client = TestClient(app)
    assert client.get('/me/active-booking', headers=auth_headers('other')).json() is None
    data = client.get('/me/active-booking', headers=auth_headers('owner')).json()
    assert data['rider_id'] == 'a' and data['room']['room_id'] == result.room_id
