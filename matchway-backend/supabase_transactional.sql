alter table public.rides add column if not exists shared_details jsonb;
-- Run as database owner. Backend must use service_role, never expose it to mobile.
create table if not exists public.mw_writer (id integer primary key check(id=1), owner text not null);
create table if not exists public.mw_state (id integer primary key check(id=1), payload jsonb not null);
create table if not exists public.mw_notifications (id bigint generated always as identity primary key, owner text not null, kind text not null, message text not null, created double precision not null default extract(epoch from now()), acknowledged boolean not null default false);
create index if not exists mw_notifications_owner on public.mw_notifications(owner,id);
alter table public.mw_writer enable row level security;
alter table public.mw_state enable row level security;
alter table public.mw_notifications enable row level security;
revoke all on public.mw_writer, public.mw_state, public.mw_notifications from anon, authenticated;
create or replace function public.mw_claim_writer(p_owner text) returns boolean language plpgsql set search_path = '' as $$
begin
 insert into public.mw_writer values (1,p_owner) on conflict do nothing;
 return exists(select 1 from public.mw_writer where id=1 and owner=p_owner);
end; $$;
create or replace function public.mw_commit_state(p_owner text,p_state jsonb) returns void language plpgsql set search_path = '' as $$
begin
 perform 1 from public.mw_writer where id=1 and owner=p_owner for update;
 if not found then raise exception 'writer fenced'; end if;
 insert into public.mw_state values(1,p_state-'events') on conflict(id) do update set payload=excluded.payload;
 insert into public.rides(ride_id,room_id,vehicle_type,driver_id,rider_ids,km,exact_share,status,shared_details)
 select ride_id,room_id,vehicle_type,driver_id,rider_ids,km,exact_share,status,shared_details from jsonb_populate_recordset(null::public.rides,p_state->'rides')
 on conflict(ride_id) do update set status=excluded.status, shared_details=excluded.shared_details, driver_id=excluded.driver_id,rider_ids=excluded.rider_ids,km=excluded.km,exact_share=excluded.exact_share;
 insert into public.mw_notifications(owner,kind,message) select e->>'owner',e->>'kind',e->>'message' from jsonb_array_elements(p_state->'events') e;
end; $$;
revoke all on function public.mw_claim_writer(text), public.mw_commit_state(text,jsonb) from public, anon, authenticated;
grant execute on function public.mw_claim_writer(text), public.mw_commit_state(text,jsonb) to service_role;
grant select,insert,update on public.mw_writer,public.mw_state,public.mw_notifications to service_role;
grant usage,select on sequence public.mw_notifications_id_seq to service_role;
