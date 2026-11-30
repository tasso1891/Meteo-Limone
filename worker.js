// Inoltro per l'app Meteo Limone (Cloudflare Worker, piano gratuito).
// 1) Legge i siti di Arpa Piemonte, della Riserva Bianca e la centralina SimoMarco (simolimo.com).
// 2) Con ?allerta=Limone%20Piemonte restituisce l'allerta meteo di oggi e domani
//    (bollettino ufficiale di criticità/allerta, Protezione Civile + Centri Funzionali regionali, dati aperti CC-BY-4.0).

// >>> INCOLLA QUI DENTRO LE VIRGOLETTE IL TUO TOKEN GITHUB (vedi istruzioni). Senza, l'allerta può non caricarsi.
const GH_TOKEN = '';

// >>> SwitchBot (termometro in giardino). Incolla token e chiave segreta presi dall'app SwitchBot
//     (tocca 10 volte la versione dell'app -> Opzioni sviluppatore -> Get Token). Lascia SB_DEVICE
//     vuoto: il worker trova il termometro da solo. Senza credenziali, la parte giardino resta spenta.
const SB_TOKEN = '';
const SB_SECRET = '';
const SB_DEVICE = '';   // opzionale: l'id di uno specifico termometro

const PERMESSI = ['utility.arpa.piemonte.it', 'staticm3r.arpa.piemonte.it', 'riservabianca.it', 'www.riservabianca.it', 'simolimo.com', 'www.simolimo.com', 'static.avalanche.report'];
const DPC = 'pcm-dpc/DPC-Bollettini-Criticita-Idrogeologica-Idraulica';
const CORS = { 'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Methods': 'GET, OPTIONS' };

function json(o, status, maxage) {
  return new Response(JSON.stringify(o), {
    status: status || 200,
    headers: { ...CORS, 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': maxage ? ('s-maxage=' + maxage + ', max-age=1800') : 'no-store' }
  });
}

async function calcolaAllerta(comune) {
  const H = { 'User-Agent': 'MeteoLimone', 'Accept': 'application/vnd.github+json' };
  if (GH_TOKEN) H['Authorization'] = 'Bearer ' + GH_TOKEN;   // il token alza il limite GitHub da 60 a 5000 richieste/ora
  const cb = '&_=' + Date.now();   // evita risposte vecchie rimaste in cache
  // cerco gli ultimi file geojson aggiunti (i bollettini di oggi), non solo l'ultimissimo commit
  const cr = await fetch('https://api.github.com/repos/' + DPC + '/commits?path=files/geojson&per_page=8' + cb, { headers: H, cf: { cacheTtl: 0 } });
  if (!cr.ok) return json({ errore: 'github ' + cr.status }, 502);
  const c = await cr.json();
  if (!Array.isArray(c) || !c.length) return json({ errore: 'commit non trovato' }, 502);
  // riconosco i file del bollettino con metodi semplici (niente simboli speciali che si perdono nel copia-incolla)
  const ok = n => n.indexOf('/geojson/') >= 0 && (n.endsWith('_today.json') || n.endsWith('_tomorrow.json'));
  let f = null, viste = [];
  for (const cm of c) {   // scorro gli ultimi commit finché trovo un file _today/_tomorrow
    const dr = await fetch('https://api.github.com/repos/' + DPC + '/commits/' + cm.sha + '?_=' + Date.now(), { headers: H, cf: { cacheTtl: 0 } });
    if (!dr.ok) continue;
    const d = await dr.json();
    const names = (d.files || []).map(x => x.filename);
    viste = viste.concat(names);
    f = names.find(ok);
    if (f) break;
  }
  if (!f) return json({ errore: 'bollettino non trovato', viste: viste.slice(0, 12) }, 502);
  const base = f.split('/').pop();      // 20261115_1421_tomorrow.json
  const pre = base.slice(0, 13);        // 20261115_1421
  const out = { bollettino: pre, comune };
  for (const k of ['today', 'tomorrow']) {
    const rr = await fetch('https://raw.githubusercontent.com/' + DPC + '/master/files/geojson/' + pre + '_' + k + '.json', { cf: { cacheTtl: 3600, cacheEverything: true } });
    if (!rr.ok) continue;
    const s = await rr.text();
    const i = s.indexOf('"' + comune + '"');
    if (i < 0) continue;
    const a = s.lastIndexOf('"properties":{', i), b = s.indexOf(',"Comuni"', a);
    if (a < 0 || b < 0) continue;
    try { out[k] = JSON.parse(s.slice(a + 13, b) + '}'); } catch (e) {}
  }
  if (!out.today && !out.tomorrow) return json({ errore: 'comune non trovato' }, 502);
  return json(out, 200, 7200);     // risultato valido: cachato 2 ore
}

// ---- SwitchBot: firma HMAC-SHA256 di ogni richiesta (token + chiave segreta restano qui sul worker) ----
async function sbHeaders() {
  const t = Date.now(), nonce = crypto.randomUUID();
  const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(SB_SECRET), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const sig = await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(SB_TOKEN + t + nonce));
  const sign = btoa(String.fromCharCode(...new Uint8Array(sig))).toUpperCase();
  return { 'Authorization': SB_TOKEN, 'sign': sign, 't': String(t), 'nonce': nonce, 'Content-Type': 'application/json; charset=utf8' };
}
async function switchbot(cmd) {
  if (!SB_TOKEN || !SB_SECRET) return json({ errore: 'switchbot non configurato' }, 400);
  if (cmd === 'list') {   // per trovare l'id del termometro
    const r = await fetch('https://api.switch-bot.com/v1.1/devices', { headers: await sbHeaders() });
    return json(await r.json(), r.ok ? 200 : 502);
  }
  let id = SB_DEVICE;
  if (!id) {   // cerco da solo il termometro: prima quello del giardino (dal nome), poi un termometro qualsiasi
    const r = await fetch('https://api.switch-bot.com/v1.1/devices', { headers: await sbHeaders() });
    const d = await r.json();
    const list = (d.body && d.body.deviceList) || [];
    const term = x => /meter|wois|thermo|hygro/i.test(x.deviceType || '');   // tipi termometro (es. WoIOSensor)
    const m = list.find(x => term(x) && /giardin|garden|outdoor|esterno|orto/i.test(x.deviceName || '')) || list.find(term);
    if (!m) return json({ errore: 'nessun termometro trovato' }, 404);
    id = m.deviceId;
  }
  const s = await fetch('https://api.switch-bot.com/v1.1/devices/' + id + '/status', { headers: await sbHeaders() });
  const js = await s.json(), b = js.body || {};
  if (b.temperature == null) return json({ errore: 'nessuna temperatura', dettaglio: js.message || '' }, 502);
  return json({ temp: b.temperature, hum: b.humidity, id, when: Date.now() }, 200, 120);
}

export default {
  async fetch(req, env, ctx) {
    if (req.method === 'OPTIONS') return new Response(null, { headers: CORS });
    const u = new URL(req.url), q = u.searchParams;

    if (q.get('switchbot')) {
      try { return await switchbot(q.get('switchbot')); }
      catch (e) { return json({ errore: String(e) }, 502); }
    }

    if (q.get('allerta')) {
      const cache = caches.default;
      const hit = await cache.match(req);
      if (hit) return hit;
      let resp;
      try { resp = await calcolaAllerta(q.get('allerta')); }
      catch (e) { return json({ errore: String(e) }, 502); }
      if (resp.status === 200 && ctx) ctx.waitUntil(cache.put(req, resp.clone()));
      return resp;
    }

    let dest;
    try { dest = new URL(q.get('url')); }
    catch (e) { return new Response('Inoltro Meteo Limone attivo', { status: 200, headers: CORS }); }
    if (!PERMESSI.includes(dest.hostname)) return new Response('Sito non permesso', { status: 403, headers: CORS });

    const r = await fetch(dest.toString(), {
      headers: { 'User-Agent': 'Mozilla/5.0 (MeteoLimone)' },
      cf: { cacheTtl: 300, cacheEverything: true }
    });
    const h = new Headers(CORS);
    h.set('Content-Type', r.headers.get('Content-Type') || 'text/plain; charset=utf-8');
    h.set('Cache-Control', 'max-age=300');
    return new Response(r.body, { status: r.status, headers: h });
  }
};
