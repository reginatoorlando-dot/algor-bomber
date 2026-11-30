// Prove delle attività dall'orologio (supabase/aggiornamento-attivita.sql) su un Postgres in memoria (PGlite).
// Le funzioni di base sono copiate da quelle in produzione (schema.sql, aggiornamento-gruppi.sql);
// lo script delle attività è quello vero. Le chiamate passano dalle funzioni con il ruolo "authenticated", come l'app.
import { PGlite } from '@electric-sql/pglite';
import fs from 'fs';

const db = new PGlite();
const FAIL = [];
const check = (cond, msg) => { console.log((cond ? 'OK   ' : 'FAIL ') + msg); if (!cond) FAIL.push(msg); };

await db.exec(`
create role authenticated nologin;
create role anon nologin;
create schema auth;
create function auth.uid() returns uuid language sql stable as $$ select nullif(current_setting('test.uid', true), '')::uuid $$;
create function auth.jwt() returns jsonb language sql stable as $$ select jsonb_build_object('email', coalesce(current_setting('test.email', true), '')) $$;
grant usage on schema auth to authenticated, anon;

create table public.docs (path text primary key, col text not null, id text not null, data jsonb not null default '{}'::jsonb,
  updated_at timestamptz not null default now(), cpath text, gid text);
grant select, insert, update, delete on public.docs to authenticated;
create table public.app_admins (email text primary key);
grant select on public.app_admins to authenticated;
insert into public.app_admins values ('admin@app.it');

create or replace function public.docs_fill_paths() returns trigger
language plpgsql as $$
begin
  new.cpath := left(new.path, length(new.path) - length(new.id) - 1);
  new.gid := case when new.path like 'g/%' then split_part(new.path, '/', 2) end;
  return new;
end $$;
create trigger docs_fill_paths before insert or update on public.docs for each row execute function public.docs_fill_paths();
create or replace function public.is_app_admin() returns boolean
language sql stable security definer set search_path = public as $$
  select exists (select 1 from public.app_admins where email = lower(coalesce(auth.jwt() ->> 'email', '')));
$$;
create or replace function public.is_member(p_gid text) returns boolean
language sql stable security definer set search_path = public as $$
  select exists (select 1 from public.docs
    where path = 'members/' || p_gid || '~' || auth.uid()::text and data ->> 'status' = 'active');
$$;
`);

// lo script vero (due volte: si può rieseguire)
const script = fs.readFileSync(new URL('../../supabase/aggiornamento-attivita.sql', import.meta.url), 'utf8');
await db.exec(script);
await db.exec(script);
const res = await db.query(script.slice(script.indexOf("select 'Aggiornamento attività completato'")));
check(res.rows[0] && Number(res.rows[0].funzioni) === 5 && Number(res.rows[0].pulizia_attiva) === 1, 'lo script si esegue (anche due volte): 5 funzioni e la pulizia');

// persone, gruppi, partite
const U = (n) => '00000000-0000-4000-8000-' + String(n).padStart(12, '0');
const P1 = U(1), P2 = U(2), P3 = U(3), BENCH = U(4), OUT = U(5), AADM = U(6), LATE = U(7);
const now = Date.now();
const DAY = 86400000;
const ymdRome = (t) => new Intl.DateTimeFormat('en-CA', { timeZone: 'Europe/Rome', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date(t));
const put = (path, data) => db.query('insert into docs (path, col, id, data) values ($1, $2, $3, $4)',
  [path, path.split('/').slice(-2)[0], path.split('/').pop(), JSON.stringify(data)]);
for (const u of [P1, P2, P3, BENCH, AADM, LATE]) await put('members/G1~' + u, { status: 'active', role: 'member' });
await put('members/G2~' + OUT, { status: 'active', role: 'member' });
for (const u of [P1, P2, P3, BENCH, OUT, AADM, LATE]) await put('players/' + u, { first: 'X' });
await put('groups/G1', { name: 'Gruppo' });
// giocata e chiusa tre giorni fa: in campo P1, P2, P3; BENCH era iscritto ma è rimasto fuori
await put('g/G1/matches/PL', { date: ymdRome(now - 3 * DAY), time: '21:00', status: 'played', format: 7,
  rsvp: { [P1]: { s: 'in' }, [P2]: { s: 'in' }, [P3]: { s: 'in' }, [BENCH]: { s: 'in' } }, final: { ids: [P1, P2, P3], a: [P1, P2], b: [P3] } });
// passata ma non ancora chiusa: vale chi aveva detto "ci sono"
await put('g/G1/matches/TC', { date: ymdRome(now - DAY), time: '20:00', status: 'open', format: 5, rsvp: { [P1]: { s: 'in' }, [LATE]: { s: 'maybe' } } });
// tra una settimana e annullata
await put('g/G1/matches/FUT', { date: ymdRome(now + 7 * DAY), time: '21:00', status: 'open', format: 5, rsvp: { [P1]: { s: 'in' } } });
await put('g/G1/matches/CAN', { date: ymdRome(now - 2 * DAY), time: '21:00', status: 'cancelled', format: 5, rsvp: { [P1]: { s: 'in' } } });

async function as(uid, email, sql, params) {
  await db.exec(`select set_config('test.uid', '${uid || ''}', false), set_config('test.email', '${email || ''}', false); set role authenticated;`);
  try { return { ok: true, rows: (await db.query(sql, params)).rows }; }
  catch (e) { return { ok: false, msg: e.message, code: e.code }; }
  finally { await db.exec('reset role;'); }
}
const grid = { x: -20, y: -10, w: 3, h: 2, c: 2, k: 1, d: 'AQIDBAUG' };
const DATA = (km, extra) => Object.assign({ v: 1, km, vmax: 24.6, spr: 7, dur: 3300, o: [44.1134, 9.8082], g: grid }, extra || {});
const HR = { avg: 151, max: 183, ref: 190, z: [60, 300, 1200, 1500, 240], s: [120, 140, 150, 160] };
const set = (uid, mid, data, hr, pub, gid) => as(uid, '', 'select act_set($1, $2, $3::jsonb, $4::jsonb, $5)', [gid || 'G1', mid, JSON.stringify(data), hr ? JSON.stringify(hr) : null, !!pub]);
const list = async (uid, mid, gid, email) => {
  const r = await as(uid, email || '', mid ? 'select act_list($1, $2) as l' : 'select act_list($1) as l', mid ? [gid || 'G1', mid] : [gid || 'G1']);
  return r.ok ? r.rows[0].l : r;
};
const ok = (r, msg) => check(r.ok, msg + (r.ok ? '' : ' — ' + r.msg));
const no = (r, msg, txt) => check(!r.ok && (!txt || r.msg.includes(txt)), msg + (r.ok ? ' — passata!' : ' («' + r.msg + '»)'));

// --- chi può caricare
ok(await set(P1, 'PL', DATA(6.2), HR, false), 'chi ha giocato carica la sua attività');
ok(await set(P2, 'PL', DATA(5.1), HR, true), 'un compagno la carica con il battito visibile');
ok(await set(P3, 'PL', DATA(4.4), null, true), 'e uno senza fascia cardio (niente battito)');
no(await set(BENCH, 'PL', DATA(1)), 'chi è rimasto fuori dalle squadre finali no', 'chi ha giocato');
no(await set(OUT, 'PL', DATA(1)), 'chi non è nel gruppo no', 'Non sei in questo gruppo');
no(await set(OUT, 'PL', DATA(1), null, false, 'G2'), 'nemmeno passando dal suo gruppo (la partita lì non c\'è)', 'non c\'è più');
no(await set(null, 'PL', DATA(1)), 'senza accesso no', 'Devi accedere');
ok(await set(P1, 'TC', DATA(3.3)), 'una partita passata e non ancora chiusa: chi aveva detto «ci sono»');
no(await set(LATE, 'TC', DATA(3.3)), 'non chi aveva detto «forse»', 'chi ha giocato');
no(await set(P1, 'FUT', DATA(3)), 'una partita che deve ancora iniziare no');
no(await set(P1, 'CAN', DATA(3)), 'una partita annullata no');
no(await set(P1, 'NOPE', DATA(3)), 'una partita che non c\'è no', 'non c\'è più');
no(await set(P1, 'PL', { v: 1, km: 'tanti' }), 'chilometri che non sono un numero no', 'non valida');
no(await set(P1, 'PL', DATA(55)), 'più di 40 km no', 'non valida');
no(await set(P1, 'PL', DATA(5, { vmax: 80 })), 'più di 45 km/h no', 'non valida');
no(await set(P1, 'PL', DATA(5, { pad: 'x'.repeat(30000) })), 'un\'attività enorme no', 'grande');
let r = await as(P1, '', 'select count(*)::int as n from activities');
no(r, 'la tabella non si legge direttamente', 'permission denied');
r = await as(P1, '', "insert into activities (gid, mid, uid, data) values ('G1', 'PL', $1, '{}')", [P2]);
no(r, 'né ci si scrive direttamente', 'permission denied');

// --- chi vede cosa
let l = await list(P2, 'PL');
const byU = (arr, u) => arr.find((x) => x.uid === u);
check(Array.isArray(l) && l.length === 3, 'un compagno vede le tre attività della partita (' + (Array.isArray(l) ? l.length : l.msg) + ')');
check(byU(l, P1).data.km === 6.2 && byU(l, P1).data.g && byU(l, P1).data.g.d === 'AQIDBAUG', 'con chilometri e mappa termica');
check(byU(l, P1).hr === null && byU(l, P1).hasHr === true && byU(l, P1).pub === false, 'il battito di chi non l\'ha reso visibile non arriva (si sa solo che c\'è)');
check(byU(l, P2).hr && byU(l, P2).hr.avg === 151 && Array.isArray(byU(l, P2).hr.s), 'quello reso visibile sì, con l\'andamento');
check(byU(l, P3).hr === null && byU(l, P3).hasHr === false && byU(l, P3).pub === false, 'senza fascia: niente battito e niente «visibile»');
l = await list(P1, 'PL');
check(byU(l, P1).hr && byU(l, P1).hr.max === 183, 'il proprio battito lo vede sempre chi l\'ha caricato');
l = await list(P2);
check(Array.isArray(l) && l.length === 4, 'senza partita: tutte le attività del gruppo (' + (Array.isArray(l) ? l.length : l.msg) + ')');
check(l.every((x) => !('g' in x.data)), 'solo con i numeri, senza le mappe');
check(byU(l.filter((x) => x.mid === 'PL'), P2).hr && !('s' in byU(l.filter((x) => x.mid === 'PL'), P2).hr), 'e senza l\'andamento del battito');
no(await list(OUT, 'PL'), 'chi non è nel gruppo non le vede', 'Non sei in questo gruppo');
l = await list(OUT, 'PL', 'G1', 'admin@app.it');
check(Array.isArray(l) && l.length === 3, 'un amministratore dell\'app sì (per aiutare)');
check(byU(l, P1).hr === null, 'ma nemmeno lui vede il battito privato');

// --- visibilità del battito
ok(await as(P1, '', 'select act_vis($1, $2, true)', ['G1', 'PL']), 'chi l\'ha caricato rende visibile il battito');
l = await list(P2, 'PL');
check(byU(l, P1).hr && byU(l, P1).hr.avg === 151 && byU(l, P1).pub === true, 'e i compagni lo vedono');
ok(await as(P1, '', 'select act_vis($1, $2, false)', ['G1', 'PL']), 'e lo nasconde di nuovo');
l = await list(P2, 'PL');
check(byU(l, P1).hr === null, 'e non arriva più');
ok(await as(P3, '', 'select act_vis($1, $2, true)', ['G1', 'PL']), 'chi non ha il battito può spuntare «visibile»…');
l = await list(P2, 'PL');
check(byU(l, P3).pub === false, '…ma resta senza niente da mostrare');
no(await as(P2, '', 'select act_vis($1, $2, true)', ['G1', 'TC']), 'non si cambia un\'attività che non c\'è', 'non c\'è più');

// --- sostituire ed eliminare
ok(await set(P1, 'PL', DATA(6.4), HR, true), 'ricaricando il file l\'attività si sostituisce');
l = await list(P2, 'PL');
check(l.length === 3 && byU(l, P1).data.km === 6.4 && byU(l, P1).pub === true, 'sempre una sola per persona, con i numeri nuovi');
no(await as(P2, '', 'select act_del($1, $2, $3)', ['G1', 'PL', P1]), 'quella di un altro non si elimina', 'chi l\'ha caricata');
l = await list(P2, 'PL');
check(!!byU(l, P1), 'e infatti resta');
ok(await as(P2, '', 'select act_del($1, $2)', ['G1', 'PL']), 'ognuno elimina la sua');
l = await list(P1, 'PL');
check(l.length === 2 && !byU(l, P2), 'ed è sparita');
ok(await as(AADM, 'admin@app.it', 'select act_del($1, $2, $3)', ['G1', 'PL', P3]), 'un amministratore dell\'app elimina quella di un altro');
l = await list(P1, 'PL');
check(l.length === 1 && byU(l, P1), 'resta solo la prima');

// --- traguardi: le proprie attività delle partite chiuse, in tutti i propri gruppi
await put('members/G9~' + P1, { status: 'active', role: 'member' });
await put('g/G9/matches/X9', { date: ymdRome(now - 20 * DAY), time: '20:30', status: 'played', format: 5, rsvp: { [P1]: { s: 'in' } }, final: { ids: [P1] } });
ok(await set(P1, 'X9', DATA(4.1, { vmax: 22.5 }), null, false, 'G9'), 'P1 ha un\'attività anche in un altro gruppo');
const career = async (who, of) => { const r = await as(who, '', 'select act_career($1) as c', [of]); return r.ok ? r.rows[0].c : r; };
let c = await career(P1, P1);
check(Array.isArray(c) && c.length === 2 && c[0].km === 4.1 && c[0].v === 22.5 && c[0].t === '20:30' && c[1].km === 6.4,
  'act_career: le attività delle partite chiuse, in tutti i gruppi, in ordine di giorno (' + JSON.stringify(c) + ')');
check(c.every((x) => !('g' in x) && !('hr' in x) && Object.keys(x).length === 4), 'solo giorno, ora, chilometri e velocità: niente battito, niente mappa');
c = await career(P2, P1);
check(Array.isArray(c) && c.length === 2, 'come gli altri traguardi, quelli di P1 li vede anche un compagno');
c = await career(P2, P2);
check(Array.isArray(c) && c.length === 0, 'P2 non ha attività in partite chiuse: niente');
c = await career(null, P1);
check(!Array.isArray(c) || c.length === 0, 'senza accesso: niente');

// --- pulizia
await set(P2, 'PL', DATA(5));
await set(P1, 'TC', DATA(3));
const count = async (where) => Number((await db.query('select count(*)::int as n from activities where ' + where)).rows[0].n);
check(await count("mid = 'TC'") === 1, 'prima della pulizia c\'è l\'attività della partita da chiudere');
await db.query("delete from docs where path = 'g/G1/matches/TC'");
check(await count("mid = 'TC'") === 0, 'eliminando una partita spariscono le sue attività');
check(await count("mid = 'PL'") === 2, 'le altre restano');
await db.query("delete from docs where path = $1", ['players/' + P2]);
check(await count(`uid = '${P2}'`) === 0, 'eliminando un profilo spariscono le sue attività');
await db.query("delete from docs where path = 'groups/G1'");
check(await count("gid = 'G1'") === 0, 'eliminando un gruppo spariscono tutte');

// --- con dati strani non si rompe niente
await put('g/G1/matches/ODD', { date: 'domani', status: 'open', rsvp: 'nessuno' });
no(await set(P1, 'ODD', DATA(2)), 'una partita con dati strani: un rifiuto pulito', 'chi ha giocato');
await put('g/G1/matches/OLDP', { date: ymdRome(now - 9 * DAY), status: 'played', rsvp: { [P1]: { s: 'in' } } });
ok(await set(P1, 'OLDP', DATA(2)), 'una partita vecchia chiusa senza squadre finali: vale chi aveva detto «ci sono»');

console.log('\nFALLITE:', FAIL.length);
FAIL.forEach((f) => console.log(' -', f));
process.exit(FAIL.length ? 1 : 0);
