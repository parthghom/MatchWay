// Shared frame for the rider and driver profile pages.
// Top row: back arrow, "Profile", "Notification" and "Settings" tabs. Profile shows the page given as children,
// Notification shows the list below (unread count as a badge), Settings is empty for now.
import React, { useState } from 'react';
import { View, Text, ScrollView, TouchableOpacity, StyleSheet, StatusBar } from 'react-native';
import { C } from '../theme';
import { BackArrow } from './icons';
import NotificationList, { useNotifications } from './NotificationInbox';

const TOP = (StatusBar.currentHeight || 24) + 10;

export default function ProfileTabs({ onBack, children }) {
  const [tab, setTab] = useState('profile');
  const { data, error, ack } = useNotifications();

  return (
    <View style={s.screen}>
      <View style={s.bar}>
        <TouchableOpacity onPress={onBack} style={s.back} hitSlop={{ top: 12, bottom: 12, left: 12, right: 12 }}>
          <BackArrow />
        </TouchableOpacity>
        <TouchableOpacity style={[s.tab, tab === 'profile' && s.tabOn]} onPress={() => setTab('profile')} activeOpacity={0.8}>
          <Text style={[s.tabText, tab === 'profile' && s.tabTextOn]}>Profile</Text>
        </TouchableOpacity>
        <TouchableOpacity style={[s.tab, tab === 'notifications' && s.tabOn]} onPress={() => setTab('notifications')} activeOpacity={0.8}>
          <Text style={[s.tabText, tab === 'notifications' && s.tabTextOn]} numberOfLines={1}>Notification</Text>
          {data.unread > 0 && <View style={s.badge}><Text style={s.badgeText}>{data.unread}</Text></View>}
        </TouchableOpacity>
        <TouchableOpacity style={[s.tab, tab === 'settings' && s.tabOn]} onPress={() => setTab('settings')} activeOpacity={0.8}>
          <Text style={[s.tabText, tab === 'settings' && s.tabTextOn]} numberOfLines={1}>Settings</Text>
        </TouchableOpacity>
      </View>

      {tab === 'profile' && children}
      {tab === 'notifications' && (
        <ScrollView contentContainerStyle={s.body}><NotificationList data={data} error={error} ack={ack} /></ScrollView>
      )}
      {tab === 'settings' && <View style={s.body} />}   {/* empty for now */}
    </View>
  );
}

const s = StyleSheet.create({
  screen: { flex: 1, backgroundColor: C.bg, paddingTop: TOP },
  bar: { flexDirection: 'row', alignItems: 'center', paddingHorizontal: 12, height: 48, borderBottomWidth: 1, borderBottomColor: C.line },
  back: { width: 36, justifyContent: 'center' },
  tab: { flexDirection: 'row', alignItems: 'center', paddingHorizontal: 10, height: 48, borderBottomWidth: 3, borderBottomColor: 'transparent' },
  tabOn: { borderBottomColor: C.yellow },
  tabText: { color: C.muted, fontSize: 16, fontWeight: '700' },
  tabTextOn: { color: C.text },
  badge: { marginLeft: 6, minWidth: 20, height: 20, borderRadius: 10, backgroundColor: C.yellow, alignItems: 'center', justifyContent: 'center', paddingHorizontal: 5 },
  badgeText: { color: C.black, fontSize: 12, fontWeight: '800' },
  body: { padding: 16, paddingBottom: 40 },
});