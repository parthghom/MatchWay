"""Database-fenced single writer; no automatic takeover of in-memory state."""
import uuid
import json
from app.storage.shared_snapshot import shared_snapshot
from app.engine.fare import segment_payments

class TransactionalStore:
    def __init__(self, client):
        self.client = client
        self.owner = str(uuid.uuid4())
        self.failed = False

    def claim(self):
        if self.failed or not self.client.rpc('mw_claim_writer', {'p_owner': self.owner}).execute().data:
            raise RuntimeError('Ride writer unavailable')

    def commit(self, service, events):
        rooms = []
        for key in service.rooms_by_id.keys():
            room = service.rooms_by_id.get(key)
            ids = room.rider_ids()
            rooms.append({'room_id': key, 'members': ids, 'closed': room.closed,
                          'plan': room.shared_plan.to_dict() if room.shared_plan else None,
                          'approvals': {r: service.votes.get(r) for r in ids if service.votes.contains(r)},
                          'individual_fares': segment_payments(room.vehicle_type, [l.distance_m for l in room.shared_plan.geometry.legs], room.shared_plan.order)[0] if room.shared_plan else None,
                          'plan_version': service._group_key(room), 'replacement_until': room.replacement_until})
        rides = []
        for key in service.rides.keys():
            r = service.rides.get(key)
            rides.append(dict(ride_id=key, room_id=r.room_id, vehicle_type=r.vehicle_type, driver_id=r.driver_id,
                              rider_ids=r.rider_ids, km=r.km, exact_share=r.exact_share, status=r.status,
                              shared_details=shared_snapshot(r)))
        try:
            payload = json.loads(json.dumps({'rooms': rooms, 'rides': rides, 'events': events}, allow_nan=False))
            self.client.rpc('mw_commit_state', {'p_owner': self.owner, 'p_state': payload}).execute()
        except Exception:
            self.failed = True
            raise

class SupabaseInbox:
    def __init__(self, client):
        self.client = client
        self.pending = []

    def publish(self, owners, kind, message):
        self.pending.extend(dict(owner=o, kind=kind, message=message) for o in sorted(set(owners)) if o)

    def list(self, owner):
        q = self.client.table('mw_notifications')
        items = q.select('id,kind,message,created,acknowledged').eq('owner', owner).order('acknowledged').order('id', desc=True).limit(100).execute().data
        count = self.client.table('mw_notifications').select('id', count='exact', head=True).eq('owner', owner).eq('acknowledged', False).execute().count
        return {'items': items, 'unread': count}

    def acknowledge(self, owner, event_id):
        return bool(self.client.table('mw_notifications').update({'acknowledged': True}).eq('owner', owner).eq('id', event_id).execute().data)


def event_state(service):
    return ({k: (service.rides.get(k).status, service.rides.get(k).drop_cursor) for k in service.rides.keys()},
            {k: (tuple(service.rooms_by_id.get(k).rider_ids()), service.rooms_by_id.get(k).closed) for k in service.rooms_by_id.keys()})


def publish_changes(service, inbox, before):
    old_rides, old_rooms = before
    for k in service.rides.keys():
        ride = service.rides.get(k)
        previous = old_rides.get(k)
        owners = [service.identity(r) for r in ride.rider_ids] + [ride.driver_id]
        if previous is None or previous[0] != ride.status:
            inbox.publish(owners, 'ride_' + ride.status, 'Ride status: ' + ride.status.replace('_', ' '))
        if previous and previous[1] != ride.drop_cursor:
            inbox.publish(owners, 'drop_progress', 'A drop-off has been completed.')
    for k in service.rooms_by_id.keys():
        room = service.rooms_by_id.get(k)
        ids = tuple(room.rider_ids())
        previous = old_rooms.get(k)
        if previous and set(ids) - set(previous[0]):
            inbox.publish([service.identity(r) for r in ids], 'passenger_joined', 'A passenger joined. Review the current plan.')
        if room.closed and (not previous or not previous[1]):
            inbox.publish([service.identity(r) for r in ids], 'plan_approved', 'The group approved the ride plan.')
