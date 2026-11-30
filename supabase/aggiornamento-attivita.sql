-- ============================================================
-- Algor Bomber · aggiornamento "attività dall'orologio" (30 novembre 2026)
-- Da incollare nell'SQL Editor di Supabase ed eseguire una volta (Run).
-- Si può rieseguire senza danni. Non sposta e non cancella dati.
--
-- Chi ha giocato una partita carica l'attività del suo orologio (Garmin e simili: file .FIT, .GPX, .TCX).
-- Il file lo legge il telefono: qui arriva solo il risultato, mai la traccia GPS.
--   1. tabella activities: una riga per partita e persona.
--      data  = chilometri, velocità massima, scatti, minuti in campo e la mappa termica (una griglia di caselle
--              da 2 metri attorno al campo): la vedono i compagni di gruppo;
--      hr    = il battito (media, massimo, zone, andamento): lo vede solo chi l'ha caricato,
--              finché non sceglie di mostrarlo ai compagni (hr_pub).
--      Nessuno legge o scrive la tabella direttamente: solo con le funzioni qui sotto.
--   2. act_set (salva la propria attività di una partita giocata), act_vis (battito visibile o no),
--      act_del (elimina la propria; gli amministratori dell'app anche quelle degli altri),
--      act_list (le attività del gruppo: il battito degli altri solo se l'hanno reso visibile).
--   3. pulizia: eliminando una partita, un profilo o un gruppo spariscono anche le sue attività.
--   4. act_career (30 novembre, seconda parte): per i traguardi della corsa in "tutte le partite", come
--      player_career per gli altri traguardi: di una persona, in tutti i suoi gruppi, solo giorno, ora,
--      chilometri e velocità massima delle partite chiuse. Mai il battito, mai la mappa.
-- La forma del campo e la porta di ogni squadra stanno nel documento della partita (geo), come il resto.
-- ============================================================

-- 1. le attività
create table if not exists public.activities (
  gid        text not null,
  mid        text not null,
  uid        text not null,
  data       jsonb not null,
  hr         jsonb,
  hr_pub     boolean not null default false,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (gid, mid, uid),
  constraint activities_data_ok check (jsonb_typeof(data) = 'object' and pg_column_size(data) < 32768),
  constraint activities_hr_ok check (hr is null or (jsonb_typeof(hr) = 'object' and pg_column_size(hr) < 16384))
);
create index if not exists activities_uid on public.activities (uid);
alter table public.activities enable row level security;
revoke all on public.activities from anon, authenticated;

-- inizio di una partita, ora italiana (senza ora: le 21, come nell'app); null se il giorno non è valido
create or replace function public.act_start(d jsonb) returns timestamptz
language plpgsql stable set search_path = public as $$
begin
  if coalesce(d ->> 'date', '') !~ '^\d{4}-\d{2}-\d{2}$' then return null; end if;
  return ((d ->> 'date') || ' ' || case when coalesce(d ->> 'time', '') ~ '^\d{1,2}:\d{2}$' then d ->> 'time' else '21:00' end)::timestamp
         at time zone 'Europe/Rome';
exception when others then
  return null;
end $$;

-- ha giocato la partita? Chiusa: è nelle squadre finali (o, nelle partite vecchie senza, tra gli iscritti);
-- non ancora chiusa: è iniziata e lui aveva detto "ci sono"
create or replace function public.act_played(d jsonb, p_uid text) returns boolean
language sql stable set search_path = public as $$
  select case
    when jsonb_typeof(d) is distinct from 'object' or p_uid is null then false
    when coalesce(d ->> 'status', '') in ('cancelled', 'poll') then false
    when coalesce(d ->> 'status', '') = 'played' and jsonb_typeof(d #> '{final,ids}') = 'array' then (d #> '{final,ids}') ? p_uid
    else coalesce(public.act_start(d) <= now(), false) and coalesce(d #>> array['rsvp', p_uid, 's'], '') = 'in'
  end;
$$;
revoke execute on function public.act_start(jsonb) from public, anon, authenticated;
revoke execute on function public.act_played(jsonb, text) from public, anon, authenticated;

-- 2. funzioni
-- salva (o sostituisce) la propria attività di una partita giocata
create or replace function public.act_set(p_gid text, p_mid text, p_data jsonb, p_hr jsonb, p_pub boolean) returns void
language plpgsql security definer set search_path = public as $$
declare me text := auth.uid()::text; d jsonb; h jsonb := case when jsonb_typeof(p_hr) = 'object' then p_hr end;
begin
  if me is null then raise exception 'Devi accedere.' using errcode = '42501'; end if;
  if p_gid is null or p_mid is null or not public.is_member(p_gid) then
    raise exception 'Non sei in questo gruppo.' using errcode = '42501';
  end if;
  select data into d from docs where path = 'g/' || p_gid || '/matches/' || p_mid;
  if d is null then raise exception 'La partita non c''è più.' using errcode = '22023'; end if;
  if not public.act_played(d, me) then
    raise exception 'L''attività la carica chi ha giocato la partita.' using errcode = '42501';
  end if;
  -- numeri plausibili: al massimo 40 km e 45 km/h
  if jsonb_typeof(p_data) is distinct from 'object' or jsonb_typeof(p_data -> 'km') is distinct from 'number'
     or coalesce(jsonb_typeof(p_data -> 'vmax'), 'number') <> 'number' then
    raise exception 'Attività non valida.' using errcode = '22023';
  end if;
  if (p_data ->> 'km')::numeric not between 0 and 40 or coalesce((p_data ->> 'vmax')::numeric, 0) not between 0 and 45 then
    raise exception 'Attività non valida.' using errcode = '22023';
  end if;
  if pg_column_size(p_data) > 24000 or (h is not null and pg_column_size(h) > 12000) then
    raise exception 'Attività troppo grande.' using errcode = '22023';
  end if;
  insert into activities (gid, mid, uid, data, hr, hr_pub)
  values (p_gid, p_mid, me, p_data, h, coalesce(p_pub, false) and h is not null)
  on conflict (gid, mid, uid) do update
    set data = excluded.data, hr = excluded.hr, hr_pub = excluded.hr_pub, updated_at = now();
end $$;

-- il proprio battito: visibile ai compagni oppure no
create or replace function public.act_vis(p_gid text, p_mid text, p_pub boolean) returns void
language plpgsql security definer set search_path = public as $$
declare me text := auth.uid()::text;
begin
  if me is null then raise exception 'Devi accedere.' using errcode = '42501'; end if;
  update activities set hr_pub = coalesce(p_pub, false) and hr is not null, updated_at = now()
   where gid = p_gid and mid = p_mid and uid = me;
  if not found then raise exception 'L''attività non c''è più.' using errcode = '22023'; end if;
end $$;

-- elimina la propria attività (gli amministratori dell'app anche quella degli altri)
create or replace function public.act_del(p_gid text, p_mid text, p_uid text default null) returns void
language plpgsql security definer set search_path = public as $$
declare me text := auth.uid()::text; who text := coalesce(nullif(p_uid, ''), auth.uid()::text);
begin
  if me is null then raise exception 'Devi accedere.' using errcode = '42501'; end if;
  if who <> me and not public.is_app_admin() then
    raise exception 'L''attività la elimina chi l''ha caricata.' using errcode = '42501';
  end if;
  delete from activities where gid = p_gid and mid = p_mid and uid = who;
end $$;

-- le attività del gruppo (di una partita sola se c'è p_mid, con la mappa termica e l'andamento del battito;
-- senza, tutte, solo con i numeri). Il battito degli altri solo se l'hanno reso visibile.
create or replace function public.act_list(p_gid text, p_mid text default null) returns jsonb
language plpgsql stable security definer set search_path = public as $$
declare me text := auth.uid()::text;
begin
  if me is null then raise exception 'Devi accedere.' using errcode = '42501'; end if;
  if p_gid is null or not (public.is_member(p_gid) or public.is_app_admin()) then
    raise exception 'Non sei in questo gruppo.' using errcode = '42501';
  end if;
  return coalesce((
    select jsonb_agg(jsonb_build_object(
             'mid', a.mid, 'uid', a.uid,
             'data', case when p_mid is null then a.data - 'g' else a.data end,
             'hr', case when a.uid = me or a.hr_pub then (case when p_mid is null then a.hr - 's' else a.hr end) end,
             'pub', a.hr_pub, 'hasHr', a.hr is not null,
             't', (extract(epoch from a.updated_at) * 1000)::bigint)
           order by a.created_at, a.uid)
      from activities a
     where a.gid = p_gid and (p_mid is null or a.mid = p_mid)), '[]'::jsonb);
end $$;

revoke all on function public.act_set(text, text, jsonb, jsonb, boolean) from public, anon;
revoke all on function public.act_vis(text, text, boolean) from public, anon;
revoke all on function public.act_del(text, text, text) from public, anon;
revoke all on function public.act_list(text, text) from public, anon;
grant execute on function public.act_set(text, text, jsonb, jsonb, boolean) to authenticated;
grant execute on function public.act_vis(text, text, boolean) to authenticated;
grant execute on function public.act_del(text, text, text) to authenticated;
grant execute on function public.act_list(text, text) to authenticated;

-- 3. eliminando una partita, un profilo o un gruppo spariscono anche le sue attività
create or replace function public.act_cleanup() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if old.col = 'matches' and old.gid is not null then
    delete from activities where gid = old.gid and mid = old.id;
  elsif old.col = 'players' and old.gid is null then
    delete from activities where uid = old.id;
  elsif old.col = 'groups' then
    delete from activities where gid = old.id;
  end if;
  return null;
exception when others then
  return null;
end $$;
revoke execute on function public.act_cleanup() from public, anon, authenticated;
drop trigger if exists docs_act_cleanup on public.docs;
create trigger docs_act_cleanup after delete on public.docs
  for each row when (old.col in ('matches', 'players', 'groups')) execute function public.act_cleanup();

-- 4. traguardi della corsa: le attività di una persona nelle partite chiuse, in tutti i suoi gruppi
--    (come player_career: solo i numeri che servono ai traguardi, in ordine di giorno)
create or replace function public.act_career(p_uid text) returns jsonb
language sql stable security definer set search_path = public as $$
  select case when auth.uid() is null or coalesce(p_uid, '') = '' then '[]'::jsonb else coalesce((
    select jsonb_agg(jsonb_build_object('d', d.data ->> 'date', 't', x.t, 'km', a.data -> 'km', 'v', a.data -> 'vmax')
                     order by d.data ->> 'date', x.t)
      from activities a
      join docs d on d.path = 'g/' || a.gid || '/matches/' || a.mid
      cross join lateral (select coalesce(nullif(d.data ->> 'time', ''), '21:00') as t) x
     where a.uid = p_uid and d.data ->> 'status' = 'played'), '[]'::jsonb) end;
$$;
revoke all on function public.act_career(text) from public, anon;
grant execute on function public.act_career(text) to authenticated;

-- l'app vede subito le funzioni nuove
notify pgrst, 'reload schema';

select 'Aggiornamento attività completato' as esito,
       (select count(*) from pg_proc where proname in ('act_set', 'act_vis', 'act_del', 'act_list', 'act_career')) as funzioni,
       (select count(*) from pg_trigger where tgname = 'docs_act_cleanup') as pulizia_attiva;
