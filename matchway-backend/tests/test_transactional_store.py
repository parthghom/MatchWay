from types import SimpleNamespace
import pytest
from app.storage.transactional import TransactionalStore, SupabaseInbox
from app.engine.ride_service import RideService
from app.engine.driver_dispatch import DriverDispatcher

class Fake:
    def __init__(self): self.owner=None; self.payload=None; self.fail=False
    def rpc(self, name, args):
        def execute():
            if name=='mw_claim_writer':
                if self.owner is None: self.owner=args['p_owner']
                return SimpleNamespace(data=self.owner==args['p_owner'])
            if self.fail: raise RuntimeError('database down')
            self.payload=args['p_state']; return SimpleNamespace(data=None)
        return SimpleNamespace(execute=execute)

def test_writer_fencing_and_failure():
    client=Fake(); a=TransactionalStore(client); b=TransactionalStore(client)
    a.claim()
    with pytest.raises(RuntimeError): b.claim()
    client.fail=True
    with pytest.raises(RuntimeError): a.commit(RideService(DriverDispatcher()), [])
    with pytest.raises(RuntimeError): a.claim()

def test_snapshot_and_events_one_rpc():
    client=Fake(); store=TransactionalStore(client); inbox=SupabaseInbox(client)
    store.claim(); inbox.publish(['a','a','b'], 'test','message')
    store.commit(RideService(DriverDispatcher()), inbox.pending)
    assert client.payload=={'rooms':[], 'rides':[], 'events':[{'owner':o,'kind':'test','message':'message'} for o in ['a','b']]}
