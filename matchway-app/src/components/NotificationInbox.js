import React, { useEffect, useState } from 'react';
import { View, Text, TouchableOpacity, Modal, ScrollView, AppState } from 'react-native';
import { api } from '../api';
import { C } from '../theme';

export default function NotificationInbox() {
  const [data, setData] = useState({items: [], unread: 0});
  const [open, setOpen] = useState(false);
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    let alive = true, running = false;
    async function load() {
      if (!alive || running) return;
      running = true;
      try { const res = await api.get('/notifications'); if (alive) {setData(res.data); setError('');} }
      catch (_) { if (alive) setError('Notifications unavailable. Retrying…'); }
      finally { running = false; }
    }
    load();
    const timer = setInterval(load, 5000);
    const sub = AppState.addEventListener('change', status => { if (status === 'active') load(); });
    return () => {alive = false; clearInterval(timer); sub.remove();};
  }, [refresh]);
  async function ack(id) {
    try { await api.post(`/notifications/${id}/ack`); setRefresh(n => n+1); }
    catch (_) {setError('Could not acknowledge. Try again.');}
  }
  return <View style={{backgroundColor:C.bg,paddingHorizontal:12,paddingVertical:6}}>
    <TouchableOpacity accessibilityRole="button" onPress={() => {setOpen(true);setRefresh(n=>n+1);}}><Text style={{color:C.yellow,fontWeight:'700'}}>Notifications{data.unread ? ` (${data.unread})` : ''}</Text></TouchableOpacity>
    <Modal visible={open} onRequestClose={()=>setOpen(false)} animationType="slide">
      <View style={{flex:1,backgroundColor:C.bg,padding:24,paddingTop:48}}>
        <TouchableOpacity onPress={()=>setOpen(false)}><Text style={{color:C.yellow,fontSize:18}}>Close notifications</Text></TouchableOpacity>
        {!!error && <Text style={{color:C.text,marginTop:12}}>{error}</Text>}
        <ScrollView>{data.items.length === 0 && <Text style={{color:C.muted,marginTop:20}}>No notifications</Text>}
          {data.items.map(item=><View key={item.id} style={{padding:14,marginTop:10,backgroundColor:C.card}}>
            <Text style={{color:C.text}}>{item.message}</Text><Text style={{color:C.muted}}>{new Date(item.created*1000).toLocaleString()}</Text>
            {!item.acknowledged && <TouchableOpacity onPress={()=>ack(item.id)}><Text style={{color:C.yellow,paddingTop:10}}>Mark as read</Text></TouchableOpacity>}
          </View>)}
        </ScrollView>
      </View>
    </Modal>
  </View>;
}
