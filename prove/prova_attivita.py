"""Attività dall'orologio: il telefono legge il .FIT (anche dentro lo .zip di Garmin), il .GPX e il .TCX,
tiene solo i minuti in campo e calcola chilometri, velocità massima, scatti e battito giusti; il battito resta
privato finché non lo si mostra; la mappa termica, la mappa delle squadre, il campo da sistemare, le classifiche.

Le attività di prova sono scritte qui: un giocatore che gira attorno al campo di Le Giraffe della demo
(stesso centro e stessa direzione) con velocità note, più il tragitto prima e dopo, che non deve contare."""
import base64
import io
import math
import re
import struct
import zipfile

from playwright.async_api import async_playwright
from comune import check, console_errors, open_demo, open_match, out, run

FIT_EPOCH = 631065600  # 31 dicembre 1989 in secondi Unix: lo zero dei tempi nei .FIT
GEO = dict(c=(44.11342, 9.80819), a=38.0, L=56.0, W=34.0)  # il campo di Le Giraffe nella demo (m_demo_p1)
R_EARTH = 6371008.8


# ---------- un'attività finta: 50 minuti in campo, tragitto prima e dopo ----------
def world(u, s, nx=0.0, ny=0.0):
    """dal campo (u lungo il campo dalla porta 0, s di traverso) a lat/lng"""
    lat0, lon0 = GEO['c']
    a = math.radians(GEO['a'])
    dx, dy = math.sin(a), math.cos(a)
    L, W = GEO['L'], GEO['W']
    px = (u - L / 2) * dx - (s - W / 2) * dy + nx
    py = (u - L / 2) * dy + (s - W / 2) * dx + ny
    ky = R_EARTH * math.pi / 180
    kx = ky * math.cos(math.radians(lat0))
    return lat0 + py / ky, lon0 + px / kx


LOOP = [(6, 6), (50, 6), (50, 28), (6, 28)]


def on_loop(d):
    """punto a distanza d lungo il giro attorno al campo (a 6 metri dalle linee)"""
    per = sum(math.dist(LOOP[i], LOOP[(i + 1) % 4]) for i in range(4))
    d %= per
    for i in range(4):
        a, b = LOOP[i], LOOP[(i + 1) % 4]
        seg = math.dist(a, b)
        if d <= seg:
            k = d / seg
            return a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k
        d -= seg
    return LOOP[0]


def speed_at(t):
    """ogni minuto: 40 s di corsa a 3 m/s, 12 s camminando, uno scatto di 4 s a 7 m/s, 4 s fermo"""
    k = t % 60
    return 3.0 if k < 40 else 1.2 if k < 52 else 7.0 if k < 56 else 0.0


def activity(start_ms, minutes=50):
    """i punti (t in ms, lat, lng, battito, velocità) e i numeri veri"""
    recs = []
    t0 = start_ms + 2 * 60000
    # prima: 6 minuti a piedi verso il campo, da mezzo chilometro (lungo il lato lungo)
    for i in range(360):
        la, lo = world(-30 - 1.3 * (360 - i), GEO['W'] / 2)
        recs.append(dict(t=t0 - (360 - i) * 1000, la=la, lo=lo, hr=96, sp=1.3))
    d = 0.0
    km = 0.0
    for t in range(minutes * 60 + 1):
        v = speed_at(t)
        u, s = on_loop(d)
        la, lo = world(u, s, 0.8 * math.sin(t / 7), 0.8 * math.cos(t / 11))
        recs.append(dict(t=t0 + t * 1000, la=la, lo=lo, hr=round(150 + 12 * math.sin(2 * math.pi * t / 300)), sp=v))
        if t < minutes * 60:
            d += v
            km += v
    t1 = t0 + minutes * 60000
    # dopo: altri 6 minuti a piedi, via dal campo
    for i in range(1, 361):
        la, lo = world(GEO['L'] + 30 + 1.3 * i, GEO['W'] / 2)
        recs.append(dict(t=t1 + i * 1000, la=la, lo=lo, hr=100, sp=1.3))
    return recs, dict(km=km / 1000, vmax=25.2, spr=minutes, hr=150, min=minutes, kmAll=(km + 2 * 468) / 1000)


def watch_distance(recs):
    """la distanza che conta l'orologio, secondo per secondo (come la mostra Garmin)"""
    out, d = [], 0.0
    for i, r in enumerate(recs):
        if i:
            dt = (r['t'] - recs[i - 1]['t']) / 1000
            if dt <= 10:
                d += recs[i - 1]['sp'] * dt
        out.append(dict(r, di=d))
    return out


def smart_recording(recs):
    """come la registrazione «intelligente» dei Garmin: un punto quando cambia il passo, se no ogni 7 secondi"""
    return [r for i, r in enumerate(recs) if i in (0, len(recs) - 1) or (r['t'] // 1000) % 7 == 0 or r['sp'] != recs[i - 1]['sp']]


# ---------- file .FIT, .GPX, .TCX, .zip ----------
def crc16(data):
    T = [0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401, 0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400]
    crc = 0
    for b in data:
        tmp = T[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ T[b & 0xF]
        tmp = T[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ T[(b >> 4) & 0xF]
    return crc


def semi(deg):
    return int(round(deg * 2147483648 / 180))


def fit_ts(r):
    return int(round(r['t'] / 1000)) - FIT_EPOCH


def fit_wrap(body):
    head = struct.pack('<BBHI4s', 14, 0x20, 2132, len(body), b'.FIT')
    head += struct.pack('<H', crc16(head))
    data = head + bytes(body)
    return data + struct.pack('<H', crc16(data))


def fit_file(recs, dev=False, big=False):
    """file_id, record (tempo, posizione, battito, distanza, velocità), sessione; con un campo «sviluppatore» o in big endian"""
    e = '>' if big else '<'
    b = bytearray()

    def define(local, gnum, fields, devf=None):
        b.append(0x40 | (0x20 if devf else 0) | local)
        b.extend(bytes([0, 1 if big else 0]) + struct.pack(e + 'H', gnum) + bytes([len(fields)]))
        for n, size, bt in fields:
            b.extend(bytes([n, size, bt]))
        if devf:
            b.append(len(devf))
            for n, size, idx in devf:
                b.extend(bytes([n, size, idx]))
    define(0, 0, [(0, 1, 0x00), (1, 2, 0x84), (2, 2, 0x84), (4, 4, 0x86)])
    b.append(0x00)
    b.extend(bytes([4]) + struct.pack(e + 'HHI', 1, 3282, fit_ts(recs[0])))
    define(1, 20, [(253, 4, 0x86), (0, 4, 0x85), (1, 4, 0x85), (3, 1, 0x02), (5, 4, 0x86), (73, 4, 0x86), (6, 2, 0x84)], [(0, 2, 0)] if dev else None)
    dist = 0.0
    for i, r in enumerate(recs):
        if i:
            dt = (r['t'] - recs[i - 1]['t']) / 1000
            if dt <= 10:
                dist += recs[i - 1]['sp'] * dt
        # la distanza e la velocità scritte: quelle dell'orologio se date (r['di'], r['vs']), se no dai punti
        di, vs = r.get('di', dist), r.get('vs', r['sp'])
        b.append(0x01)
        b.extend(struct.pack(e + 'IiiBIIH', fit_ts(r), semi(r['la']), semi(r['lo']), r['hr'] if r['hr'] is not None else 0xFF,
                             int(round(di * 100)), int(round(vs * 1000)), int(round(vs * 1000))))
        if dev:
            b.extend(b'\x00\x00')
    define(3, 18, [(5, 1, 0x00)])
    b.extend(bytes([0x03, 1]))
    return fit_wrap(b)


def fit_compressed(recs):
    """record con le intestazioni compresse: il tempo è uno scarto dall'ultimo (niente velocità)"""
    b = bytearray()
    b.extend(bytes([0x40, 0, 0]) + struct.pack('<H', 20) + bytes([4, 253, 4, 0x86, 0, 4, 0x85, 1, 4, 0x85, 3, 1, 0x02]))
    b.extend(bytes([0x41, 0, 0]) + struct.pack('<H', 20) + bytes([3, 0, 4, 0x85, 1, 4, 0x85, 3, 1, 0x02]))
    last = None
    for r in recs:
        ts = fit_ts(r)
        if last is None or ts - last >= 30 or ts < last:
            b.append(0x00)
            b.extend(struct.pack('<I', ts))
        else:
            b.append(0x80 | (1 << 5) | (ts & 0x1F))
        b.extend(struct.pack('<iiB', semi(r['la']), semi(r['lo']), r['hr']))
        last = ts
    return fit_wrap(b)


def iso(t):
    import datetime
    return datetime.datetime.fromtimestamp(t / 1000, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def gpx_file(recs):
    pts = ''.join(f'<trkpt lat="{r["la"]:.7f}" lon="{r["lo"]:.7f}"><ele>12</ele><time>{iso(r["t"])}</time><extensions>'
                  f'<gpxtpx:TrackPointExtension><gpxtpx:hr>{r["hr"]}</gpxtpx:hr></gpxtpx:TrackPointExtension></extensions></trkpt>' for r in recs)
    return ('<?xml version="1.0" encoding="UTF-8"?><gpx version="1.1" creator="prova" xmlns="http://www.topografix.com/GPX/1/1" '
            'xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1"><trk><name>Calcetto</name><trkseg>' + pts + '</trkseg></trk></gpx>').encode()


def tcx_file(recs):
    # come il .TCX di Garmin Connect: con la distanza dell'orologio (DistanceMeters) se c'è
    pts = ''.join(f'<Trackpoint><Time>{iso(r["t"])}</Time><Position><LatitudeDegrees>{r["la"]:.7f}</LatitudeDegrees><LongitudeDegrees>{r["lo"]:.7f}</LongitudeDegrees></Position>'
                  + (f'<DistanceMeters>{r["di"]:.1f}</DistanceMeters>' if 'di' in r else '')
                  + f'<HeartRateBpm><Value>{r["hr"]}</Value></HeartRateBpm><Extensions><ns3:TPX><ns3:Speed>{r["sp"]:.3f}</ns3:Speed></ns3:TPX></Extensions></Trackpoint>' for r in recs)
    return ('<?xml version="1.0" encoding="UTF-8"?><TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2" '
            'xmlns:ns3="http://www.garmin.com/xmlschemas/ActivityExtension/v2"><Activities><Activity Sport="Running"><Lap><Track>' + pts + '</Track></Lap></Activity></Activities></TrainingCenterDatabase>').encode()


def zipped(name, data):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, data)
    return buf.getvalue()


# ---------- nell'app ----------
def num(txt):
    m = re.search(r'-?\d+(?:,\d+)?', txt)
    return float(m.group(0).replace(',', '.')) if m else None


async def tile(page, label):
    """il numero grande della casella con quella scritta"""
    t = page.locator('.act-tiles .stat', has=page.locator('span', has_text=label)).first
    return num(await t.locator('b').inner_text())


async def upload(page, name, data, mime='application/octet-stream'):
    await page.locator('input.act-file').first.set_input_files(files=[{'name': name, 'mimeType': mime, 'buffer': data}])
    await page.wait_for_timeout(2500)


async def badge_names(loc):
    """i nomi degli stemmi raggiunti (dall'etichetta del pulsante: «Nome: raggiunto»)"""
    return [(await b.get_attribute('aria-label')).rsplit(':', 1)[0] for b in await loc.locator('button.badge.done').all()]


async def back(page):
    await page.get_by_role('button', name='Indietro').first.click()
    await page.wait_for_timeout(700)


async def leave_preview(page):
    """dall'anteprima non salvata: Indietro e «Esci senza salvare»"""
    await back(page)
    await page.locator('.sheet').get_by_role('button', name='Esci senza salvare').click()
    await page.wait_for_timeout(700)


async def sec_rows(page):
    rows = page.locator('section.act-sec button.act-row')
    return [t.replace('\n', ' | ') for t in await rows.all_inner_texts()]


async def main():
    async with async_playwright() as p:
        browser, page, errors = await open_demo(p)
        # inizio della partita di Le Giraffe di 8 giorni fa (m_demo_p1), come lo calcola l'app sul telefono
        start = await page.evaluate("""() => { const d = new Date(); d.setHours(12, 0, 0, 0); d.setDate(d.getDate() - 8);
          const ymd = d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
          return Engine.matchTime({ date: ymd, time: '21:00' }); }""")
        recs, truth = activity(start)
        fit = fit_file(recs)

        # --- i file si leggono (direttamente con Gps, sul telefono)
        async def read(data):
            return await page.evaluate("""async (b64) => {
              const s = atob(b64); const u = new Uint8Array(s.length); for (let i = 0; i < s.length; i++) u[i] = s.charCodeAt(i);
              try { const f = await Gps.readBytes(u, 0); return { n: f.recs.length, src: f.src, t0: f.recs[0].t, t1: f.recs[f.recs.length - 1].t,
                hr: f.recs[400].hr, sp: f.recs[400].sp, la: f.recs[400].la }; } catch (e) { return { err: e.code || String(e) }; } }""", base64.b64encode(data).decode())
        r = await read(fit)
        check(r.get('n') == len(recs) and r['src'] == 'fit' and r['t0'] == recs[0]['t'] and r['hr'] == recs[400]['hr'], f'il .FIT si legge: {r.get("n")} punti su {len(recs)}, tempi e battito giusti')
        check(abs(r['la'] - recs[400]['la']) < 1e-6 and abs(r['sp'] - recs[400]['sp']) < 1e-3, 'posizione e velocità giuste')
        r = await read(fit_file(recs, dev=True))
        check(r.get('n') == len(recs), 'anche con un campo «sviluppatore» in più (si salta)')
        r = await read(fit_file(recs, big=True))
        check(r.get('n') == len(recs) and r['hr'] == recs[400]['hr'], 'anche scritto in big endian')
        irregular = [dict(rr, t=recs[0]['t'] + sum(1000 if k % 3 else 2000 for k in range(i))) for i, rr in enumerate(recs[:900])]
        r = await read(fit_compressed(irregular))
        check(r.get('n') == 900 and r['t1'] == irregular[-1]['t'], 'le intestazioni compresse (tempo a scarti) danno i tempi giusti')
        r = await read(zipped('21012345678_ACTIVITY.fit', fit))
        check(r.get('n') == len(recs) and r['src'] == 'fit', 'lo .zip di Garmin («Esporta file», un tempo «Esporta originale») si apre')
        r = await read(gpx_file(recs))
        check(r.get('n') == len(recs) and r['src'] == 'gpx' and r['hr'] == recs[400]['hr'] and r['sp'] is None, 'il .GPX si legge, con il battito')
        r = await read(tcx_file(recs))
        check(r.get('n') == len(recs) and r['src'] == 'tcx' and abs(r['sp'] - recs[400]['sp']) < 1e-3, 'il .TCX si legge, con la velocità')
        r = await read(b'questo non e\' un file di un orologio')
        check(r.get('err') == 'format', 'un file qualsiasi viene rifiutato')

        # --- la sezione nei Dettagli della partita, con le attività di esempio
        await open_match(page, 4, None)
        await page.wait_for_timeout(1500)
        sec = page.locator('section.act-sec')
        check(await sec.count() == 1, 'nei Dettagli della partita giocata c\'è «Corsa e mappa termica»')
        rows = await sec_rows(page)
        check(len(rows) == 8, f'con le 8 attività di esempio ({len(rows)})')
        check(all(re.search(r'\d,\d\d km · \d+,\d km/h · \d+ scatti', x) for x in rows), 'ognuna con chilometri, velocità massima e scatti: ' + rows[0])
        check(sum(1 for x in rows if re.search(r'\| \d{3}( |$)', x)) == 3, 'il battito si vede solo per i 3 che l\'hanno reso visibile')
        check(await sec.get_by_role('button', name='Carica il file dell\'orologio').count() == 1, 'chi ha giocato e non l\'ha caricata trova «Carica il file dell\'orologio»')

        # --- un'attività di un altro: mappa, numeri, battito privato
        priv = sec.locator('button.act-row', has_text='Stef').first
        await priv.click()
        await page.wait_for_timeout(1200)
        check(await page.locator('h1', has_text='Attività di Stef').count() == 1, 'si apre l\'attività di Stef')
        href = await page.locator('svg.pitch image.heat-img').get_attribute('href')
        check(bool(href) and href.startswith('data:image/png') and len(href) > 2000, 'con la mappa termica disegnata sul campo')
        check(await page.get_by_text('Il battito lo vede solo Stef').count() == 1, 'il battito privato non si vede (lo vede solo lui)')
        check(await page.locator('.hrz').count() == 0, 'niente zone del battito')
        await page.screenshot(path=out('attivita-altro.png'), full_page=True)
        await back(page)
        pubrow = sec.locator('button.act-row', has=page.locator('.chip.hr')).first
        await pubrow.click()
        await page.wait_for_timeout(1200)
        check(await page.locator('.hrz').count() == 1 and await page.get_by_role('heading', name='Battito').count() == 1, 'quello reso visibile sì, con le zone')
        await back(page)

        # --- la mia attività: carico il .FIT
        await upload(page, 'calcetto.fit', fit)
        check(await page.locator('h1', has_text='La tua attività').count() == 1, 'caricato il file si apre l\'anteprima')
        km = await tile(page, 'km in campo')
        check(km is not None and abs(km - truth['km']) / truth['km'] < 0.02, f'chilometri in campo {km} (veri {truth["km"]:.2f}): il tragitto non conta')
        vmax = await tile(page, 'velocità massima')
        check(vmax is not None and abs(vmax - truth['vmax']) < 0.6, f'velocità massima {vmax} km/h (vera {truth["vmax"]})')
        spr = await tile(page, 'sopra i 18 km/h')
        check(spr is not None and abs(spr - truth['spr']) <= 2, f'scatti {spr} (veri {truth["spr"]})')
        mins = await tile(page, 'minuti in campo')
        check(mins is not None and abs(mins - truth['min']) <= 1, f'minuti in campo {mins} (veri {truth["min"]})')
        alltxt = await page.locator('text=tragitto compreso').first.inner_text() if await page.locator('text=tragitto compreso').count() else ''
        kall = num(alltxt.split('registrato')[-1]) if alltxt else None
        check(kall is not None and abs(kall - truth['kmAll']) < 0.1, f'e dice quanti chilometri c\'erano in tutta l\'attività ({kall}, veri {truth["kmAll"]:.2f})')
        when = await page.locator('.act-when').inner_text()
        check(re.search(r'^Contano i 50 minuti in campo, dalle \d\d:\d\d alle \d\d:\d\d\. Il file va dalle \d\d:\d\d alle \d\d:\d\d: ', when) is not None,
              'e da che ora a che ora ha contato i minuti in campo: ' + when)
        check(await page.locator('.act-nodist').count() == 0, 'con il .FIT (dentro c\'è la distanza dell\'orologio) nessun avviso sui chilometri')
        nd = await page.locator('svg.pitch .heat-north').get_attribute('data-deg')
        check(nd is not None and int(nd) in (-38, 142), f'sulla mappa la freccia del nord, girata come il campo di Le Giraffe (lato lungo a 38°): {nd}°')
        hr = num(await page.locator('.stat', has=page.locator('span', has_text='di media')).locator('b').first.inner_text())
        check(hr is not None and abs(hr - truth['hr']) <= 2, f'battito medio {hr} (vero {truth["hr"]})')
        box = page.get_by_label('Fai vedere il battito ai compagni')
        check(await box.count() == 1 and not await box.is_checked(), 'il battito parte privato: «Fai vedere il battito ai compagni» non è spuntato')
        check(await page.locator('.chip', has_text='Lo vedi solo tu').count() == 1, 'e lo dice')
        await page.screenshot(path=out('attivita-anteprima.png'), full_page=True)
        # «Salva» si vede subito, senza scorrere, e dice i chilometri
        save_btn = page.get_by_role('button', name=re.compile('^Salva l\'attività'))
        sb = await save_btn.bounding_box()
        vh = page.viewport_size['height']
        check(sb is not None and 0 < sb['y'] and sb['y'] + sb['height'] <= vh and re.search(r'· \d+,\d\d km$', await save_btn.inner_text()) is not None,
              'il pulsante «' + (await save_btn.inner_text()) + '» si vede subito in fondo allo schermo, senza scorrere')
        # uscire senza salvare: l'app lo chiede
        await back(page)
        check(await page.locator('.sheet', has_text='Esci senza salvare?').count() == 1, 'tornando indietro senza salvare, l\'app chiede se uscire lo stesso')
        await page.locator('.sheet').get_by_role('button', name='Resta').click()
        await page.wait_for_timeout(500)
        check(await page.locator('h1', has_text='La tua attività').count() == 1 and await tile(page, 'km in campo') == km, '«Resta»: l\'anteprima è ancora lì')
        await page.get_by_role('button', name='Salva l\'attività').click()
        await page.wait_for_timeout(1800)
        check(await page.locator('h1', has_text='La tua attività').count() == 1 and await page.locator('svg.pitch image.heat-img').count() == 1, 'salvata, si vede la mia attività con la mappa')
        # i traguardi della corsa raggiunti con questa partita, festeggiati una volta
        won = page.locator('section.act-won')
        won_names = await badge_names(won)
        expect = {'Primi passi', 'Motorino', 'Polmoni d\'acciaio', 'Scattista'}
        check(await won.count() == 1 and expect <= set(won_names) and 'Freccia' not in won_names and 'Fondista' not in won_names,
              'sotto i numeri, i traguardi della corsa raggiunti con questa partita: ' + ', '.join(won_names))
        toast = await page.locator('.toast').all_inner_texts()
        check(any('nuovi traguardi' in x for x in toast), 'con i coriandoli e l\'avviso dei traguardi nuovi: ' + ' / '.join(toast))
        check(await page.locator('.chip', has_text='Lo vedi solo tu').count() == 1, 'il battito è ancora solo mio')
        when = await page.locator('.act-when').inner_text()
        check(re.search(r'^Minuti in campo contati dalle \d\d:\d\d alle \d\d:\d\d; chilometri dell\'orologio\.$', when) is not None and await page.locator('.act-nodist').count() == 0,
              'nella mia attività salvata: ' + when)
        await page.get_by_label('Fai vedere il battito ai compagni').check()
        await page.wait_for_timeout(900)
        check(await page.locator('.chip', has_text='Lo vedono i compagni').count() == 1, 'spuntandolo lo vedono i compagni')
        await page.get_by_label('Fai vedere il battito ai compagni').uncheck()
        await page.wait_for_timeout(900)
        check(await page.locator('.chip', has_text='Lo vedi solo tu').count() == 1, 'e si può togliere')
        await page.screenshot(path=out('attivita-mia.png'), full_page=True)

        # --- lo .zip al posto del .FIT: l'attività si sostituisce, una sola per persona
        await upload(page, '21012345678.zip', zipped('21012345678_ACTIVITY.fit', fit), 'application/zip')
        km2 = await tile(page, 'km in campo')
        check(km2 == km, f'dallo .zip di Garmin escono gli stessi numeri ({km2})')
        await page.get_by_role('button', name='Salva l\'attività').click()
        await page.wait_for_timeout(1800)
        toast = await page.locator('.toast').all_inner_texts()
        check(await page.locator('section.act-won button.badge.done').count() == len(won_names) and not any('traguard' in x for x in toast),
              'ricaricandola, gli stessi traguardi e niente festa doppia: ' + ' / '.join(toast))
        await back(page)
        rows = await sec_rows(page)
        mine = [x for x in rows if 'Tu' in x]
        check(len(rows) == 9 and len(mine) == 1, f'nella partita: 9 attività, la mia una volta sola ({len(rows)}, {len(mine)})')

        # --- i chilometri sono quelli dell'orologio: anche se la sua velocità sbaglia (+0,4 m/s, come il GPS da fermi)
        #     o se i punti sono radi (registrazione «intelligente»), conta la distanza che ha contato lui
        wd = watch_distance(recs)
        for what, fit_x in (('con la velocità che sbaglia', fit_file([dict(r, vs=r['sp'] + 0.4) for r in wd])),
                            ('con la registrazione «intelligente»', fit_file(smart_recording(wd))),
                            ('dal .TCX di Garmin (con la sua distanza), anche con la velocità che sbaglia', tcx_file([dict(r, sp=r['sp'] + 0.4) for r in wd]))):
            await sec.locator('button.act-row', has_text='Tu').first.click()
            await page.wait_for_timeout(1000)
            await upload(page, 'calcetto.tcx' if 'TCX' in what else 'calcetto.fit', fit_x)
            kx, mx = await tile(page, 'km in campo'), await tile(page, 'minuti in campo')
            check(await page.locator('.act-nodist').count() == 0, f'{what}: nessun avviso, la distanza dell\'orologio c\'è')
            check(kx is not None and abs(kx - truth['km']) / truth['km'] < 0.01 and mx is not None and abs(mx - truth['min']) <= 1,
                  f'{what}: {kx} km in {mx} minuti, come l\'orologio ({truth["km"]:.2f} km in {truth["min"]})')
            await leave_preview(page)
            mine = [x for x in await sec_rows(page) if 'Tu' in x]
            check(len(mine) == 1 and (str(km).replace('.', ',') if len(str(km).split('.')[-1]) == 2 else f'{km:.2f}'.replace('.', ',')) in mine[0],
                  'uscendo senza salvare si torna alla partita e resta quella salvata: ' + (mine[0] if mine else '?'))
        check(await page.locator('section.act-sec').get_by_role('button', name='Carica il file dell\'orologio').count() == 0, 'e non chiede più di caricarla')

        # --- il campo: sistemato a mano, poi di nuovo stimato
        await page.locator('section.act-sec button', has_text='Sistema il campo').click()
        await page.wait_for_timeout(1000)
        check(await page.locator('svg.fe-svg .fe-pts rect').count() > 300, 'nella pagina del campo ci sono le macchie di dove avete giocato')
        deg0 = num((await page.locator('.fe-pad .fe-row').nth(1).inner_text()).split('Gira')[-1])
        await page.get_by_role('button', name='Gira di 1 grado a destra').click()
        await page.get_by_role('button', name='Gira di 1 grado a destra').click()
        await page.get_by_role('button', name='Più lungo').click()
        await page.screenshot(path=out('attivita-campo.png'), full_page=True)
        await page.get_by_role('button', name='Salva il campo').click()
        await page.wait_for_timeout(900)
        txt = await page.locator('section.act-sec').inner_text()
        check('Campo sistemato a mano' in txt, 'salvato, la partita dice «Campo sistemato a mano»')
        await page.locator('section.act-sec button', has_text='Sistema il campo').click()
        await page.wait_for_timeout(800)
        deg1 = num((await page.locator('.fe-pad .fe-row').nth(1).inner_text()).split('Gira')[-1])
        check(deg0 is not None and deg1 == (deg0 + 2) % 180, f'girato di 2 gradi (da {deg0} a {deg1})')
        await page.get_by_role('button', name='Torna al campo stimato dalle attività').click()
        await page.wait_for_timeout(900)
        check('Campo sistemato a mano' not in await page.locator('section.act-sec').inner_text(), 'e si torna a quello stimato')

        # --- mappa delle squadre
        await page.locator('section.act-sec button', has_text='Mappa delle squadre').click()
        await page.wait_for_timeout(1200)
        check(await page.locator('svg.pitch image.heat-img').count() == 1, 'la mappa delle squadre si disegna')
        other = page.locator('.seg button').nth(1)
        await other.click()
        await page.wait_for_timeout(900)
        check(await page.locator('svg.pitch image.heat-img').count() == 1 and await page.locator('button.act-row').count() >= 1, 'anche per l\'altra squadra')
        await page.screenshot(path=out('attivita-squadre.png'), full_page=True)
        await back(page)

        # --- porte al contrario, dalla mia attività
        await page.locator('section.act-sec button.act-row', has_text='Tu').click()
        await page.wait_for_timeout(1000)
        before = await page.locator('svg.pitch image.heat-img').get_attribute('href')
        await page.get_by_role('button', name='Porte al contrario? Gira il campo').click()
        await page.wait_for_timeout(400)
        await page.locator('.sheet').get_by_role('button', name='Gira').click()
        await page.wait_for_timeout(1200)
        after = await page.locator('svg.pitch image.heat-img').get_attribute('href')
        check(before and after and before != after, 'girando il campo la mappa si gira')
        await back(page)
        await back(page)

        # --- una partita di un altro giorno: il file non è suo, ma si può usare lo stesso; GPX senza velocità
        await open_match(page, 3, None)
        await page.wait_for_timeout(1200)
        await upload(page, 'calcetto.fit', fit)
        check(await page.get_by_text('Non sembra di questa partita').count() == 1, 'un\'attività di un altro giorno viene segnalata')
        await page.get_by_role('button', name='È questa: usala lo stesso').click()
        await page.wait_for_timeout(2000)
        check(await tile(page, 'km in campo') == km, 'e si può usare lo stesso')
        check(await page.get_by_text('partita precedente su questo campo').count() == 1, 'con il campo di Le Giraffe preso dalla partita precedente')
        await leave_preview(page)
        await upload(page, 'calcetto.gpx', gpx_file(recs), 'application/gpx+xml')
        await page.get_by_role('button', name='È questa: usala lo stesso').click()
        await page.wait_for_timeout(2500)
        kg = await tile(page, 'km in campo')
        check(kg is not None and abs(kg - truth['km']) / truth['km'] < 0.08, f'dal .GPX senza velocità: {kg} km (veri {truth["km"]:.2f})')
        nodist = page.locator('.act-nodist')
        check(await nodist.count() == 1 and 'non c\'è la distanza dell\'orologio' in await nodist.inner_text()
              and await nodist.get_by_role('button', name='Carica lo .zip di Garmin').count() == 1 and '«Esporta file»' in await nodist.inner_text(),
              'con il .GPX l\'app avvisa che i km sono ricostruiti dai punti, e propone lo .zip di «Esporta file»')
        when = await page.locator('.act-when').inner_text()
        check('registrato' not in when, 'e non dice «l\'orologio ha registrato», perché nel .GPX la distanza non c\'è: ' + when)
        vg = await tile(page, 'velocità massima')
        check(vg is not None and abs(vg - truth['vmax']) < 3.5, f'velocità massima dal .GPX {vg} km/h (vera {truth["vmax"]})')
        check(await page.get_by_role('button', name='Gira il campo').count() == 1, 'qui la porta non si sa ancora: c\'è «Gira il campo»')
        await leave_preview(page)
        await upload(page, 'note.txt', b'ciao', 'text/plain')
        check(await page.get_by_text('Questo file non si legge').count() == 1, 'un file qualsiasi: «Questo file non si legge»')
        await back(page)
        await back(page)

        # --- classifiche e profilo
        await page.locator('nav .nav-btn', has_text='Storico').click()
        await page.wait_for_timeout(700)
        await page.locator('.seg button', has_text='Classifiche').click()
        await page.wait_for_timeout(500)
        await page.locator('.seg-scroll .seg button', has_text='Km').click()
        await page.wait_for_timeout(700)
        names = await page.locator('.podium .pod-n').all_inner_texts()
        check(len(names) == 3 and await page.locator('.pod-v', has_text='km').count() == 3, 'classifica dei chilometri con il podio: ' + ', '.join(n.split('\n')[0] for n in names))
        await page.locator('.seg-scroll .seg button', has_text='Velocità').click()
        await page.wait_for_timeout(700)
        check(await page.locator('.pod-v', has_text='km/h').count() == 3, 'e quella della velocità')
        await page.screenshot(path=out('attivita-classifica.png'), full_page=True)
        await page.locator('nav .nav-btn', has_text='Profilo').click()
        await page.wait_for_timeout(900)
        corsa = page.locator('section.sec', has=page.locator('h2', has_text='Corsa'))
        check(await corsa.count() == 1 and 'km' in await corsa.inner_text(), 'nel profilo c\'è la mia corsa')

        # --- i traguardi della corsa: nel gruppo e in tutte le partite
        async def run_badges(where):
            await page.locator('section.sec', has=page.locator('h2', has_text='Traguardi')).get_by_role('button', name='Vedi tutti').click()
            await page.wait_for_timeout(900)
            sec = page.locator('section.sec', has=page.locator('h2', has_text=re.compile(r'^Corsa$')))
            chip = (await sec.locator('.chip').inner_text()) if await sec.count() == 1 else ''
            done = await badge_names(sec)
            check(re.fullmatch(r'\d+/10', chip) is not None and set(done) == set(won_names),
                  f'{where}: tra i Traguardi c\'è la Corsa ({chip}), con quelli raggiunti: ' + ', '.join(done))
            await sec.get_by_role('button', name='Cento chilometri: da raggiungere').click()
            await page.wait_for_timeout(500)
            txt = await page.locator('.sheet').inner_text()
            check(re.search(r'A che punto: \d+,\d km su 100 km\.', txt) is not None and 'Contano le attività caricate dall\'orologio' in txt,
                  f'{where}: la scheda dice a che punto sei, in km: ' + txt.split('\n')[-2:][0])
            await page.locator('.sheet').get_by_role('button', name='Chiudi').click()
            await page.wait_for_timeout(300)
            await page.screenshot(path=out('attivita-traguardi-' + where.replace(' ', '-') + '.png'), full_page=True)
            await back(page)
        await run_badges('nel gruppo')
        await page.locator('.seg button', has_text='Generali').first.click()
        await page.wait_for_timeout(900)
        await run_badges('in tutte le partite')

        bad = console_errors(errors)
        check(not bad, 'nessun errore in console' + ''.join('\n     ' + e for e in bad[:5]))
        await browser.close()


if __name__ == '__main__':
    run(main)
