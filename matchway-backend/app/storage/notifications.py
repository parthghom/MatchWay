"""Account-scoped durable in-app inbox (single deployment SQLite volume)."""
import sqlite3
import time
from threading import RLock


class NotificationInbox:
    def __init__(self, path=':memory:'):
        self.lock = RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=10)
        with self.db:
            self.db.execute('CREATE TABLE IF NOT EXISTS notifications (id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, kind TEXT NOT NULL, message TEXT NOT NULL, created REAL NOT NULL, acknowledged INTEGER NOT NULL DEFAULT 0)')
            self.db.execute('CREATE INDEX IF NOT EXISTS notifications_owner ON notifications(owner,id)')

    def publish(self, owners, kind, message):
        with self.lock, self.db:
            self.db.executemany('INSERT INTO notifications(owner,kind,message,created) VALUES(?,?,?,?)', [(owner,kind,message,time.time()) for owner in sorted(set(owners)) if owner])

    def list(self, owner):
        with self.lock:
            rows = self.db.execute('SELECT id,kind,message,created,acknowledged FROM notifications WHERE owner=? ORDER BY acknowledged ASC,id DESC LIMIT 100', (owner,)).fetchall()
            unread = self.db.execute('SELECT COUNT(*) FROM notifications WHERE owner=? AND acknowledged=0', (owner,)).fetchone()[0]
        return {'items':[dict(id=r[0],kind=r[1],message=r[2],created=r[3],acknowledged=bool(r[4])) for r in rows], 'unread':unread}

    def acknowledge(self, owner, event_id):
        with self.lock, self.db:
            return self.db.execute('UPDATE notifications SET acknowledged=1 WHERE owner=? AND id=?', (owner,event_id)).rowcount == 1
