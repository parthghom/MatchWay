from fastapi.testclient import TestClient
from app.main import app
from app import state
from conftest import auth_headers, driver_headers
from app.engine.otp import OTPService


def test_otp_attempt_limit():
    otp = OTPService()
    code = otp.generate('ride')
    wrong = '0000' if code != '0000' else '0001'
    for _ in range(5):
        assert not otp.verify('ride', wrong)
    assert not otp.verify('ride', code)


def test_authenticated_ride_ownership_and_otp():
    state.reset()
    c = TestClient(app)
    a, b = auth_headers('alice'), auth_headers('bob')
    d = driver_headers('driver')
    body = {'driver_id':'driver','name':'Driver','vehicle_type':'cab','latitude':18.5,'longitude':73.8}
    assert c.post('/drivers/location', json=body).status_code == 401
    assert c.post('/drivers/location', json=body, headers=b).status_code == 403
    assert c.post('/drivers/location', json=body, headers=d).status_code == 200
    payload = {'rider':{'id':'r1','name':'Alice','gender':'female','preference':'mix'},
               'request':{'id':'q1','rider_id':'r1','flow':'campus_to_destination','destination':'Mall','vehicle_type':'cab','time_window_start':600,'time_window_end':660},
               'route':['Gate','Mall'],'pickup_lat':18.5,'pickup_lon':73.8,'km':5,'user_id':'alice'}
    assert c.post('/rides/request',json=payload,headers=b).status_code == 403
    room = c.post('/rides/request',json=payload,headers=a).json()['room_id']
    assert c.get('/rooms/'+room,headers=b).status_code == 403
    assert c.post('/rides/cancel',json={'rider_id':'r1'},headers=b).status_code == 403
    assert c.post('/rooms/continue',json={'rider_id':'r1'},headers=b).status_code == 403
    assert c.post('/rides/confirm',json={'room_id':room},headers=b).status_code == 403
    c.post('/rides/confirm',json={'room_id':room},headers=a)
    ride = c.get('/drivers/driver/ride',headers=d).json()['ride_id']
    assert c.get('/drivers/driver/ride',headers=b).status_code == 403
    assert c.post('/rides/driver/accept',json={'ride_id':ride,'driver_id':'driver'},headers=b).status_code == 403
    assert c.post('/rides/driver/accept',json={'ride_id':ride,'driver_id':'driver'},headers=d).status_code == 200
    assert c.get('/rides/'+ride).status_code == 401
    assert c.get('/rides/'+ride,headers=b).status_code == 403
    assert c.get('/rides/'+ride,headers=d).status_code == 403
    otp = c.get('/rides/'+ride,headers=a).json()['otp']
    assert 'otp' not in c.get('/drivers/driver/ride',headers=d).json()
    assert c.post('/rides/start',json={'ride_id':ride,'otp':otp},headers=a).status_code == 403
    assert c.post('/rides/start',json={'ride_id':ride,'otp':otp},headers=d).status_code == 200
    assert c.get('/rides/'+ride,headers=a).json()['otp'] is None
    assert c.post('/rides/complete',json={'ride_id':ride},headers=b).status_code == 403
    assert c.post('/rides/complete',json={'ride_id':ride},headers=d).status_code == 200
    assert c.get('/history/rider/alice',headers=b).status_code == 403
    assert len(c.get('/history/rider/alice',headers=a).json()['trips']) == 1
