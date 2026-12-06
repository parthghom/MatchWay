// Notifications for the signed-in rider or driver.
// useNotifications() asks the server every 5 seconds (and when the app comes back to the front);
// NotificationList draws them. Both are used by the Notification tab on the profile page.
import React, { useEffect, useState } from 'react';
import { View, Text, TouchableOpacity, AppState } from 'react-native';
import { api } from '../api';
import { C } from '../theme';

export function useNotifications() {
  const [data, setData] = useState({ items: [], unread: 0 });
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    let alive = true, running = false;
    async function load() {
      if (!alive || running) return;
      running = true;
      try {
        const res = await api.get('/notifications');
        if (alive) { setData(res.data); setError(''); }
      } catch (_) {
        if (alive) setError('Notifications unavailable. Retrying…');
      } finally { running = false; }
    }
    load();
    const timer = setInterval(load, 5000);
    const sub = AppState.addEventListener('change', (status) => { if (status === 'active') load(); });
    return () => { alive = false; clearInterval(timer); sub.remove(); };
  }, [refresh]);

  async function ack(id) {
    try { await api.post(`/notifications/${id}/ack`); setRefresh((n) => n + 1); }
    catch (_) { setError('Could not acknowledge. Try again.'); }
  }

  return { data, error, ack };
}

export default function NotificationList({ data, error, ack }) {
  return (
    <View>
      {!!error && <Text style={{ color: C.text, marginBottom: 12 }}>{error}</Text>}
      {data.items.length === 0 && <Text style={{ color: C.muted, marginTop: 20, textAlign: 'center' }}>No notifications</Text>}
      {data.items.map((item) => (
        <View key={item.id} style={{ padding: 14, marginBottom: 10, backgroundColor: C.card, borderRadius: 14, borderWidth: 1, borderColor: item.acknowledged ? C.line : C.yellow }}>
          <Text style={{ color: C.text, fontSize: 15, fontWeight: item.acknowledged ? '400' : '700' }}>{item.message}</Text>
          <Text style={{ color: C.muted, fontSize: 12, marginTop: 4 }}>{new Date(item.created * 1000).toLocaleString()}</Text>
          {!item.acknowledged && (
            <TouchableOpacity onPress={() => ack(item.id)}>
              <Text style={{ color: C.yellow, paddingTop: 10, fontWeight: '700' }}>Mark as read</Text>
            </TouchableOpacity>
          )}
        </View>
      ))}
    </View>
  );
}