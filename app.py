#!/usr/bin/env python3
"""Palinsesto: film e serie sui servizi di streaming italiani, liste, avvisi
e abbonamenti. Pagina web su :45090, pensata dietro un reverse proxy.

Accesso: un solo utente, password (scrypt) + codice TOTP. Credenziali in
~/.config/palinsesto/utente.json, create con utente.py dal terminale. Dopo
l'accesso, token brevi e niente sessioni sul server (accessi.py).
Le richieste sono accettate solo da localhost, dai reverse proxy fidati e dalle
reti ammesse (config.py): il firewall davanti alla macchina dovrebbe gia'
garantirlo, questa e' la seconda serratura.
Le copertine passano da /img (cache su disco): il telefono non parla mai con
TMDB e la CSP resta 'self'.
"""
import collections, datetime as dt, hashlib, hmac, json, os, pathlib, re, secrets, sys, threading, time

import pyotp, requests
from flask import Flask, abort, g, jsonify, redirect, render_template, request, send_file, url_for

QUI = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(QUI))
import accessi, calendario, cambiamenti, config, db, logica, spesa, tmdb

CONF        = tmdb.CONF
UTENTE      = CONF / "utente.json"
CACHE_IMG   = db.DATI / "img"
PORTA       = int(os.environ.get("PALINSESTO_PORTA", 45090))
PROXY       = config.proxy()          # reverse proxy fidati: di loro si legge X-Real-IP
RETI        = config.reti_ammesse()   # localhost, i proxy e le reti «ammessi» di palinsesto.json
PROVA       = os.environ.get("PALINSESTO_PROVA") == "1"   # solo collaudo: cookie senza Secure
TENTATIVI   = 5
BLOCCO_S    = 15 * 60
ORE_SCHEDA  = 24                      # una scheda aperta piu' vecchia di cosi' si riscarica
MISURE_IMG  = {"w92", "w154", "w185", "w342", "w500", "w780"}


def chiave_token():
    f = CONF / "chiave-token"
    if not f.exists():
        CONF.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, secrets.token_hex(32).encode()); os.close(fd)
    return f.read_text().strip()


CHIAVE      = chiave_token()
COOKIE      = "palinsesto"            # token di accesso (JWT breve)
COOKIE_RIN  = "palinsesto_rinnovo"    # token di rinnovo: il browser lo manda solo a /token
SICURO      = not PROVA and config.solo_https()

app = Flask(__name__)
app.config.update(MAX_CONTENT_LENGTH=64 * 1024)


def log(msg):
    print(msg, flush=True)      # stdout -> journal


def ip_cliente():
    if request.remote_addr in PROXY:
        return request.headers.get("X-Real-IP", request.remote_addr)
    return request.remote_addr


def leggi_utente():
    try:
        return json.loads(UTENTE.read_text())
    except FileNotFoundError:
        return None


def password_giusta(u, pw):
    h = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(u["sale"]),
                       n=u["n"], r=u["r"], p=u["p"], maxmem=128 * 1024 * 1024, dklen=32)
    return hmac.compare_digest(h.hex(), u["hash"])


# Un solo utente: il blocco e' globale, non per indirizzo.
_lock = threading.Lock()
_falliti = []
_ultimo_totp = [0]

def bloccato():
    ora = time.time()
    with _lock:
        _falliti[:] = [t for t in _falliti if ora - t < BLOCCO_S]
        return len(_falliti) >= TENTATIVI


# --- database e TMDB per richiesta --------------------------------------------
def c():
    if "db" not in g:
        g.db = db.apri()
    return g.db


def api():
    if "api" not in g:
        try:
            g.api = tmdb.TMDB()
        except FileNotFoundError:
            g.api = None
    return g.api


@app.teardown_appcontext
def chiudi(_):
    x = g.pop("db", None)
    if x is not None:
        x.close()


def oggi():
    return dt.date.today()


# --- filtri per i modelli -----------------------------------------------------
@app.template_filter("gm")
def f_gm(s):
    if not s:
        return ""
    d = logica.data(s) if isinstance(s, str) else s
    return d.strftime("%d/%m/%Y")


@app.template_filter("epoch")
def f_epoch(x):
    """secondi epoch -> '29/09 alle 16:44'."""
    return dt.datetime.fromtimestamp(x).strftime("%d/%m alle %H:%M") if x else ""


@app.template_filter("fra")
def f_fra(s):
    """'fra 3 giorni', 'oggi', 'ieri'..."""
    if not s:
        return ""
    d = logica.data(s) if isinstance(s, str) else s
    n = (d - oggi()).days
    return {0: "oggi", 1: "domani", -1: "ieri"}.get(n, f"fra {n} giorni" if n > 0 else f"{-n} giorni fa")


@app.template_global()
def img(percorso, misura="w342"):
    return url_for("immagine", misura=misura, nome=percorso.lstrip("/")) if percorso else None


@app.template_global()
def link(tid):
    tipo, n = tid.split(":")
    return url_for("scheda", tipo=tipo, tmdb_id=int(n))


@app.template_filter("ore")
def f_ore(x):
    """4.5 -> '4,5 h', 8.0 -> '8 h'; sotto l'ora in minuti."""
    if x < 1:
        return f"{round(x * 60)} min"
    return f"{x:.1f} h".replace(".0 h", " h").replace(".", ",")


@app.template_filter("euro")
def f_euro(x):
    return f"{x:.2f} €".replace(".", ",") if x is not None else ""


# --- serratura ----------------------------------------------------------------
@app.before_request
def serratura():
    if not config.ammesso(request.remote_addr, RETI):
        abort(403)
    if request.endpoint in ("accesso", "rinnova", "static", "marchio", "manifesto"):
        return
    g.tok = accessi.leggi_accesso(CHIAVE, request.cookies.get(COOKIE), (leggi_utente() or {}).get("gen"))
    if g.tok is None:
        # token scaduto o assente: si prova il rinnovo e si torna qui. Dopo un
        # POST si torna alla pagina, se ne ha una: il modulo va rifatto
        # (palinsesto.js rinnova prima di inviare, quindi succede di rado)
        dopo = request.full_path if request.method == "GET" else pagina_di(request.path)
        return redirect(url_for("rinnova", dopo=dopo), 303)
    if request.method == "POST":
        t = request.headers.get("X-CSRF") or request.form.get("csrf", "")
        if not uguali(t, g.tok["csrf"]):
            abort(400)


def pagina_di(percorso):
    """percorso se risponde anche a GET, altrimenti la casa."""
    try:
        app.url_map.bind("").match(percorso, method="GET")
        return percorso
    except Exception:
        return "/"


def dopo_sicuro(dopo):
    """dopo se e' un percorso di questo sito, altrimenti "". Niente caratteri di controllo: Werkzeug
    toglie i TAB dalla Location, e «/<TAB>/altro.example» diventerebbe un altro sito."""
    if not dopo or not dopo.startswith("/") or dopo.startswith("//") or "\\" in dopo \
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in dopo):
        return ""
    return dopo


def uguali(a, b):
    """compare_digest anche con lettere accentate (fra stringhe non ASCII solleva TypeError)."""
    return hmac.compare_digest(a.encode("utf-8", "replace"), b.encode("utf-8", "replace"))


def metti_cookie(r, d, rinnovo=None):
    """Il token di accesso per il dispositivo d e, se c'e', il nuovo token di rinnovo.
    Lax: il link di una notifica deve aprire la pagina gia' dentro."""
    r.set_cookie(COOKIE, accessi.firma_accesso(CHIAVE, d, (leggi_utente() or {}).get("nome", "")),
                 max_age=accessi.DURATA_ACCESSO, httponly=True, secure=SICURO, samesite="Lax")
    if rinnovo:
        r.set_cookie(COOKIE_RIN, rinnovo, max_age=accessi.DURATA_RINNOVO, path="/token",
                     httponly=True, secure=SICURO, samesite="Lax")
    return r


def togli_cookie(r):
    r.delete_cookie(COOKIE, httponly=True, secure=SICURO, samesite="Lax")
    r.delete_cookie(COOKIE_RIN, path="/token", httponly=True, secure=SICURO, samesite="Lax")
    return r


@app.after_request
def intestazioni(r):
    r.headers["Content-Security-Policy"] = (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; manifest-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "no-referrer"
    r.headers["X-Frame-Options"] = "DENY"
    if request.endpoint not in ("static", "immagine", "marchio", "manifesto"):
        r.headers["Cache-Control"] = "no-store"
    return r


@app.context_processor
def comuni():
    tok = g.get("tok")
    return dict(csrf=tok["csrf"] if tok else "", nome_utente=tok["sub"] if tok else None,
                restano=max(0, tok["exp"] - int(time.time())) if tok else None,
                offerte=logica.OFFERTE, sezione=request.endpoint)


@app.context_processor
def stemma():
    return dict(stemma=file_marchio("logo-scritta.jpg") is not None)


@app.route("/accesso", methods=["GET", "POST"])
def accesso():
    u = leggi_utente()
    if u is None:
        return render_template("accesso.html", errore=None, senza_utente=True)
    dopo = dopo_sicuro(request.values.get("dopo"))
    if request.method == "GET":
        return render_template("accesso.html", errore=None, dopo=dopo)
    ip = ip_cliente()
    if bloccato():
        log(f"accesso RIFIUTATO (bloccato) da {ip}")
        return render_template("accesso.html", errore="Troppi tentativi: riprova fra 15 minuti.", dopo=dopo), 429
    nome = request.form.get("nome", "")
    pw = request.form.get("password", "")
    cod = re.sub(r"\s", "", request.form.get("codice", ""))
    giusto = uguali(nome, u["nome"]) & password_giusta(u, pw)
    totp = pyotp.TOTP(u["totp"])
    passo = None
    for delta in (0, -1, 1):
        n = int(time.time()) // 30 + delta
        if uguali(totp.generate_otp(n), cod):
            passo = n
    with _lock:
        if giusto and passo is not None and passo > _ultimo_totp[0]:
            _ultimo_totp[0] = passo
            ok = True
        else:
            _falliti.append(time.time())
            ok = False
    if not ok:
        log(f"accesso FALLITO da {ip}")
        return render_template("accesso.html", errore="Credenziali o codice non validi.", dopo=dopo), 401
    d, rinnovo = accessi.entra(c(), u["gen"], request.headers.get("User-Agent"), ip)
    log(f"accesso riuscito: {u['nome']} da {ip} ({d['nome']}, dispositivo {d['id'][:6]})")
    return metti_cookie(redirect(dopo or url_for("casa")), d, rinnovo)


@app.route("/token/rinnova", methods=["GET", "POST"])
def rinnova():
    """GET: una pagina aperta col token scaduto passa di qui e torna a `dopo`.
    POST: palinsesto.js, prima che il token scada; risponde con i secondi che restano.
    Il POST chiede un'intestazione che un altro sito non puo' mandare senza
    permesso (CORS): il GET al massimo fa ruotare il token, senza darlo a nessuno."""
    if request.method == "POST" and request.headers.get("X-Palinsesto") != "rinnovo":
        abort(400)
    u = leggi_utente()
    esito, d, nuovo = accessi.rinnova(c(), request.cookies.get(COOKIE_RIN), (u or {}).get("gen"), ip_cliente())
    if esito == "riuso":
        log(f"ATTENZIONE: token di rinnovo gia' usato ripresentato da {ip_cliente()}: dispositivo chiuso")
    if d is None:
        if request.method == "POST":
            return togli_cookie(jsonify(errore="accesso scaduto")), 401
        return togli_cookie(redirect(url_for("accesso", dopo=dopo_sicuro(request.args.get("dopo")) or None)))
    r = jsonify(restano=accessi.DURATA_ACCESSO) if request.method == "POST" else \
        redirect(dopo_sicuro(request.args.get("dopo")) or url_for("casa"))
    return metti_cookie(r, d, nuovo)


@app.route("/esci", methods=["POST"])
def esci():
    accessi.chiudi(c(), g.tok["dsp"])
    log(f"uscita: {g.tok['sub']} da {ip_cliente()} (dispositivo {g.tok['dsp'][:6]})")
    return togli_cookie(redirect(url_for("accesso")))


# --- copertine ----------------------------------------------------------------
# Il marchio: icone neutre in static/icone; una installazione puo' metterne di
# sue in ~/.config/palinsesto/marchio/ con gli stessi nomi (piu' logo-scritta.jpg
# per la pagina di accesso), e vincono loro
MARCHIO = {"icona-32.png", "apple-touch-icon.png", "icona-192.png", "icona-512.png", "logo-scritta.jpg"}


def file_marchio(nome):
    for cartella in (CONF / "marchio", QUI / "static" / "icone"):
        if (cartella / nome).is_file():
            return cartella / nome
    return None


@app.route("/marchio/<nome>")
def marchio(nome):
    f = file_marchio(nome) if nome in MARCHIO else None
    if not f:
        abort(404)
    return send_file(f, max_age=86400)


@app.route("/manifest.webmanifest")
def manifesto():
    r = app.response_class(render_template("manifest.webmanifest"), mimetype="application/manifest+json")
    r.headers["Cache-Control"] = "public, max-age=86400"
    return r


@app.route("/img/<misura>/<nome>")
def immagine(misura, nome):
    if misura not in MISURE_IMG or not re.fullmatch(r"[A-Za-z0-9_-]{5,64}\.(jpg|png|svg)", nome):
        abort(404)
    f = CACHE_IMG / misura / nome
    if not f.exists():
        try:
            r = requests.get(f"{tmdb.IMG}/{misura}/{nome}", timeout=15)
        except requests.RequestException:
            abort(504)
        if r.status_code != 200 or len(r.content) > 2_000_000:
            abort(404)
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_bytes(r.content)
        tmp.replace(f)
    tipo = {"jpg": "image/jpeg", "png": "image/png", "svg": "image/svg+xml"}[nome.rsplit(".", 1)[1]]
    r = send_file(f, mimetype=tipo, max_age=30 * 86400)
    return r


# --- aiuti sui miei titoli ----------------------------------------------------
def mio(tid, crea=False):
    r = c().execute("SELECT * FROM miei WHERE titolo_id=?", (tid,)).fetchone()
    if r is None and crea:
        c().execute("INSERT INTO miei (titolo_id, aggiunto) VALUES (?,?)", (tid, oggi().isoformat()))
        r = c().execute("SELECT * FROM miei WHERE titolo_id=?", (tid,)).fetchone()
    return r


def assicura_scheda(tipo, tmdb_id, forza=False):
    """La scheda completa dal database; se manca o e' vecchia, la riscarica.
    Il confronto vale anche qui: gli eventi non dipendono da chi apre la scheda."""
    tid = f"{tipo}:{tmdb_id}"
    t = c().execute("SELECT * FROM titoli WHERE id=?", (tid,)).fetchone()
    vecchia = not t or not t["dettagli"] or not t["aggiornato"] or \
        dt.datetime.fromisoformat(t["aggiornato"]) < dt.datetime.now() - dt.timedelta(hours=ORE_SCHEDA)
    if (vecchia or forza) and api():
        try:
            logica.salva_scheda(c(), api(), tipo, tmdb_id, oggi())
            c().commit()
        except tmdb.ErroreTMDB as e:
            c().rollback()
            log(f"scheda {tid}: {e}")
        t = c().execute("SELECT * FROM titoli WHERE id=?", (tid,)).fetchone()
    return t


def carica_episodi(tid, tmdb_id):
    """Episodi delle stagioni che non li hanno ancora: una chiamata per stagione,
    una volta sola. Solo per i miei titoli, dove servono per le spunte."""
    if not api():
        return
    mancanti = [r[0] for r in c().execute(
        """SELECT numero FROM stagioni s WHERE titolo_id=? AND numero>0 AND NOT EXISTS
           (SELECT 1 FROM episodi e WHERE e.titolo_id=s.titolo_id AND e.stagione=s.numero)""", (tid,))]
    try:
        for n in mancanti[:40]:
            logica.salva_episodi(c(), tid, n, (api().stagione(tmdb_id, n) or {}).get("episodes", []))
        c().commit()
    except tmdb.ErroreTMDB as e:
        c().rollback()
        log(f"episodi {tid}: {e}")


def disponibilita(tid):
    """[(servizio o None, provider, offerta, dal)] adesso, servizi seguiti prima.
    Un servizio a livelli (pass) diventa una riga per ogni livello che basta."""
    righe = _disponibilita(tid)
    if not any(r["sid"] for r in righe):
        return righe
    serv = {s["id"]: s for s in c().execute("SELECT * FROM servizi")}
    figli = collections.defaultdict(list)
    for s in serv.values():
        if s["livello_di"]:
            figli[s["livello_di"]].append(s)
    if not figli and not any(s["solo_tipo"] for s in serv.values()):
        return righe
    corretti = logica.corretti(c(), tid)
    out = []
    for r in righe:
        if not r["sid"] or (r["sid"] not in figli and not serv[r["sid"]]["solo_tipo"]):
            out.append(r); continue
        validi = logica.livelli(c(), tid, {r["sid"]})
        for s in [serv[r["sid"]]] + figli.get(r["sid"], []):
            if s["id"] in validi:
                out.append(dict(r, sid=s["id"], servizio=s["nome"], stato=s["stato"], fine=s["fine"], seguito=s["seguito"],
                                pausa_fino=s["pausa_fino"], pausa_dal=s["pausa_dal"], corretto=s["id"] in corretti))
    return out


def livelli_del_titolo(tid):
    """Per la scheda: i livelli di un servizio a pass su cui c'e' il titolo, quello
    che basta e se l'ha scelto l'utente. None se il titolo non e' su un servizio a pass."""
    base = {r[0] for r in c().execute("""SELECT DISTINCT p.servizio_id FROM disponibilita d JOIN provider p ON p.id=d.provider_id
                                         WHERE d.titolo_id=? AND d.fino IS NULL AND p.servizio_id IS NOT NULL""", (tid,))}
    for sid in base:
        s = c().execute("SELECT * FROM servizi WHERE id=?", (sid,)).fetchone()
        figli = c().execute("SELECT * FROM servizi WHERE livello_di=? ORDER BY ordine, nome", (sid,)).fetchall()
        if not s["solo_tipo"] or not figli:
            continue
        scelto = c().execute("SELECT servizio_id FROM pass_titoli WHERE titolo_id=?", (tid,)).fetchone()
        scelto = scelto[0] if scelto and scelto[0] in {s["id"]} | {f["id"] for f in figli} else None
        basta = s if sid in logica.livelli(c(), tid, {sid}) else figli[0]
        return dict(leggero=s, pieni=figli, basta=basta, scelto=scelto)
    return None


def _disponibilita(tid):
    return c().execute("""
        SELECT d.offerta, d.dal, p.id AS pid, p.nome AS provider, p.logo AS plogo,
               s.id AS sid, s.nome AS servizio, s.stato, s.fine, s.seguito, s.pausa_fino, s.pausa_dal,
               EXISTS(SELECT 1 FROM correzioni k WHERE k.titolo_id=d.titolo_id AND k.servizio_id=s.id) AS corretto
        FROM disponibilita d JOIN provider p ON p.id=d.provider_id
        LEFT JOIN servizi s ON s.id=p.servizio_id
        WHERE d.titolo_id=? AND d.fino IS NULL
        ORDER BY (s.seguito IS NULL OR s.seguito=0), s.ordine,
                 CASE d.offerta WHEN 'flatrate' THEN 0 WHEN 'free' THEN 1 WHEN 'ads' THEN 2 WHEN 'rent' THEN 3 ELSE 4 END,
                 p.priorita""", (tid,)).fetchall()


def abbonato(s):
    return (s["stato"] == "attivo" and not logica.in_pausa(s, oggi())) or (s["stato"] == "disdetto" and s["fine"] and logica.data(s["fine"]) >= oggi())


def schede_elenco(righe):
    """Arricchisce righe di titoli con servizi disponibili e stato mio, per le griglie."""
    out = []
    for t in righe:
        m = mio(t["id"])
        dove = logica.servizi_disponibili(c(), t["id"])
        out.append(dict(t=t, mio=m, dove=dove))
    return out


def arrivi(sid=None, quanti=None):
    """Cosa arriva sui servizi (tabella in_arrivo): un elemento per titolo, con
    tutti i servizi su cui arriva, i miei segnati, i «non mi interessa» fuori.
    Ognuno ha il suo interesse (logica.interesse): dentro un mese in alto
    quello che mi somiglia. Con `quanti`, i piu' interessanti in ordine di data."""
    q = """SELECT a.*, s.nome AS servizio, t.titolo, t.poster, t.tipo, t.generi_id, t.id,
                  EXISTS(SELECT 1 FROM miei m WHERE m.titolo_id=a.titolo_id) AS mio
           FROM in_arrivo a JOIN servizi s ON s.id=a.servizio_id JOIN titoli t ON t.id=a.titolo_id
           WHERE a.data >= ?
             AND NOT EXISTS (SELECT 1 FROM nascosti n WHERE n.titolo_id=a.titolo_id)
           ORDER BY a.data, t.titolo"""
    out = {}
    righe = c().execute(q, (oggi().isoformat(),)).fetchall()
    for r in righe:
        if fuori_italia(r):
            continue
        dove = dove_arrivo(r)
        if not dove or (sid and sid not in dove):
            continue
        x = out.setdefault(r["titolo_id"], dict(r=r, dove={}))
        x["dove"].update(dove)
    punti = logica.interesse(c(), [x["r"] for x in out.values()], logica.gusti(c(), oggi()))
    for tid, x in out.items():
        x["interesse"], x["motivo"] = punti[tid]
        x["piace"] = x["interesse"] >= logica.INTERESSE_SI and not x["r"]["mio"]
        x["lontano"] = x["interesse"] <= logica.INTERESSE_NO and not x["r"]["mio"]
        x["peso"] = 2 if x["r"]["mio"] else x["interesse"]     # i miei prima di tutto
    v = sorted(out.values(), key=lambda x: (x["r"]["data"][:7], -x["peso"], x["r"]["data"], x["r"]["titolo"] or ""))
    if quanti:
        v = sorted(sorted(v, key=lambda x: -x["peso"])[:quanti], key=lambda x: (x["r"]["data"], x["r"]["titolo"] or ""))
    return v


def dove_arrivo(r):
    """{servizio: nome} di una riga di in_arrivo: i livelli che bastano (pass), seguiti, non corretti."""
    ids = logica.livelli(c(), r["titolo_id"], {r["servizio_id"]})
    corretti = logica.corretti(c(), r["titolo_id"])
    return {s["id"]: s["nome"] for s in c().execute(
        f"SELECT id, nome FROM servizi WHERE seguito=1 AND id IN ({','.join('?' * len(ids))}) ORDER BY ordine, nome", tuple(ids))
        if s["id"] not in corretti} if ids else {}


def fuori_italia(r):
    """Una riga di in_arrivo («Stagione 4», «S04E05») di una stagione segnata
    «non ancora in Italia», con data americana prima dell'arrivo da noi."""
    m = re.match(r"(?:Stagione |S)(\d+)", r["cosa"] or "")
    if not m or r["genere"] not in ("stagione", "episodi"):
        return False
    dal = db.non_in_italia(c(), r["titolo_id"], oggi().isoformat()).get(int(m.group(1)), "")
    return dal is None or r["data"] < dal


def conta_arrivi():
    conta = collections.Counter()
    nomi = {}
    for r in c().execute("""SELECT a.* FROM in_arrivo a JOIN servizi s ON s.id=a.servizio_id
                            WHERE a.data >= ? ORDER BY s.ordine""", (oggi().isoformat(),)).fetchall():
        for k, nome in dove_arrivo(r).items():
            nomi[k] = nome
            conta[k] += 0 if fuori_italia(r) else 1
    return [dict(id=k, nome=v, n=conta[k]) for k, v in nomi.items() if conta[k]]


def consigliati(sid=None, quanti=24):
    """Consigli ricalcolati la notte, per le griglie: dove si vedono e perche'."""
    nomi = {r["id"]: r["nome"] for r in c().execute("SELECT id, nome FROM servizi")}
    out = []
    for r in c().execute("""SELECT t.*, k.motivo, k.servizi FROM consigliati k JOIN titoli t ON t.id=k.titolo_id
                            WHERE NOT EXISTS (SELECT 1 FROM miei m WHERE m.titolo_id=k.titolo_id)
                            ORDER BY k.punteggio DESC"""):
        ids = [int(x) for x in (r["servizi"] or "").split(",") if x]
        if sid and sid not in ids:
            continue
        out.append(dict(t=r, mio=None, motivo=r["motivo"], dove={i: nomi[i] for i in ids if i in nomi}))
    return out[:quanti]


# --- pagine -------------------------------------------------------------------
@app.route("/")
def casa():
    o = oggi()
    logica.scadenze(c(), o); c().commit()
    p = logica.piano_attuale(c(), o)
    consigli = logica.consigli(c(), o, azioni=p["azioni"])
    cam = piano_cambiato(o, p)
    dv = logica.da_vedere(c(), o)
    prossime = []
    for x in dv.values():
        t = x["t"]
        for n, u in x["in_arrivo"]:
            prossime.append((u, t, f"Stagione {n}"))
        for n, f in x["in_corso"]:
            if t["prossimo_ep"]:
                prossime.append((logica.data(t["prossimo_ep"]), t, f"{t['prossimo_ep_sigla']}"))
    prossime = [(q, t, cosa, logica.servizi_disponibili(c(), t["id"])) for q, t, cosa in prossime]
    prossime.sort(key=lambda y: y[0])
    eventi = c().execute("""SELECT e.*, t.poster, t.titolo AS nome FROM eventi e LEFT JOIN titoli t ON t.id=e.titolo_id
                            WHERE e.tipo != 'catalogo' AND e.quando >= ? ORDER BY e.quando DESC, e.id DESC LIMIT 12""",
                         ((o - dt.timedelta(days=14)).isoformat(),)).fetchall()
    return render_template("casa.html", consigli=consigli, cam=cam, da_confermare=spesa.da_confermare(c()), breve=logica.breve, domani=(o + dt.timedelta(days=1)).isoformat(), prossime=prossime[:12], eventi=eventi, consigliati=consigliati(),
                           arrivi=arrivi(quanti=8), conta_arrivi=conta_arrivi(),
                           lista_dv=int(db.meta(c(), "lista_da_vedere") or 0),
                           ultimo_giro=db.meta(c(), "ultimo_giro"), senza_chiave=api() is None, file_tmdb=CONF / "tmdb",
                           vuoto=not c().execute("SELECT 1 FROM miei").fetchone())


@app.route("/cerca")
def cerca():
    q = request.args.get("q", "").strip()[:100]
    risultati, errore = [], None
    if q:
        if not api():
            errore = "Chiave TMDB assente: vedi ~/.config/palinsesto/tmdb."
        else:
            try:
                for x in api().cerca(q):
                    tid = logica.salva_base(c(), x["media_type"], x)
                    risultati.append(c().execute("SELECT * FROM titoli WHERE id=?", (tid,)).fetchone())
                c().commit()
            except tmdb.ErroreTMDB as e:
                errore = f"TMDB non risponde ({e})."
    prima = c().execute("SELECT * FROM liste ORDER BY ordine, nome LIMIT 1").fetchone()
    dentro = {r[0] for r in c().execute("SELECT titolo_id FROM lista_titoli WHERE lista_id=?", (prima["id"],))}
    return render_template("cerca.html", q=q, risultati=schede_elenco(risultati), errore=errore,
                           prima=prima, dentro=dentro)


@app.route("/t/<tipo>/<int:tmdb_id>")
def scheda(tipo, tmdb_id):
    if tipo not in ("movie", "tv"):
        abort(404)
    t = assicura_scheda(tipo, tmdb_id, forza=request.args.get("aggiorna") == "1")
    if not t:
        abort(404)
    tid = t["id"]
    m = mio(tid)
    if tipo == "tv":
        carica_episodi(tid, tmdb_id)     # anche per le serie non mie: la stagione si apre sugli episodi
    stagioni = c().execute("SELECT * FROM stagioni WHERE titolo_id=? ORDER BY numero", (tid,)).fetchall()
    episodi = {}
    for e in c().execute("SELECT * FROM episodi WHERE titolo_id=? ORDER BY stagione, numero", (tid,)):
        episodi.setdefault(e["stagione"], []).append(e)
    liste = c().execute("""SELECT l.*, EXISTS(SELECT 1 FROM lista_titoli x WHERE x.lista_id=l.id AND x.titolo_id=?) AS dentro
                           FROM liste l ORDER BY ordine, nome""", (tid,)).fetchall()
    eventi = c().execute("SELECT * FROM eventi WHERE titolo_id=? ORDER BY quando DESC, id DESC LIMIT 10", (tid,)).fetchall()
    riep = db.riepilogo(c(), tid, m, oggi().isoformat())
    italia = {r[0]: r[1] for r in c().execute("SELECT numero, dal FROM stagioni_italia WHERE titolo_id=?", (tid,))}
    fuori = db.non_in_italia(c(), tid, oggi().isoformat())
    uscite = [s for s in stagioni if s["numero"] > 0 and s["uscita"] and s["uscita"] <= oggi().isoformat()
              and s["numero"] not in fuori]
    # «tutte viste»: ogni stagione uscita e' vista, o in pari (visti tutti gli episodi gia' usciti)
    tutte_viste = bool(uscite) and all(
        riep[s["numero"]]["vista"] or (riep[s["numero"]]["noti"] and riep[s["numero"]]["usciti"] and not riep[s["numero"]]["da_vedere"])
        for s in uscite)
    nascosto = bool(c().execute("SELECT 1 FROM nascosti WHERE titolo_id=?", (tid,)).fetchone())
    return render_template("scheda.html", t=t, m=m, nascosto=nascosto, riep=riep, tutte_viste=tutte_viste, episodi=episodi, stagioni=stagioni, liste=liste,
                           disp=disponibilita(tid), pass_titolo=livelli_del_titolo(tid), eventi=eventi, abbonato=abbonato, o=oggi().isoformat(),
                           italia=italia, fuori=fuori,
                           domani=(oggi() + dt.timedelta(days=1)).isoformat())


# scelte su un titolo che possono cambiare il piano: si dicono in Spesa («perche' e' cambiata»)
AZIONI_PIANO = {"visto": "visto o non visto", "stagione": "stagione segnata", "episodio": "episodio segnato",
                "tutte_viste": "tutto visto", "tutte_da_vedere": "tutto da vedere", "lista": "lista cambiata",
                "rimuovi": "tolto dai tuoi titoli", "italia": "stagione «non ancora in Italia» cambiata", "non_ce": "segnato «non c'è»", "ce_di_nuovo": "segnato «c'è di nuovo»",
                "pass": "pass cambiato"}


@app.route("/t/<tipo>/<int:tmdb_id>", methods=["POST"])
def scheda_azione(tipo, tmdb_id):
    if tipo not in ("movie", "tv"):
        abort(404)
    tid = f"{tipo}:{tmdb_id}"
    if not c().execute("SELECT 1 FROM titoli WHERE id=?", (tid,)).fetchone():
        abort(404)
    az = request.form.get("azione", "")
    ancora = ""
    if az in ("mi_piace", "visto", "avvisi"):
        nuovo = mio(tid) is None
        m = mio(tid, crea=True)
        # un titolo appena diventato mio nasce con gli avvisi accesi: la pagina li
        # mostrava spenti (non era mio), e invertirli li avrebbe spenti davvero
        acceso = 1 if az == "avvisi" and nuovo else (0 if m[az] else 1)
        c().execute(f"UPDATE miei SET {az}=? WHERE titolo_id=?", (acceso, tid))
    elif az == "stagione":
        n = request.form.get("n", type=int)
        m = mio(tid, crea=True)
        r = db.riepilogo(c(), tid, m, oggi().isoformat()).get(n)
        if r is None:
            abort(400)
        if r["vista"] or (r["noti"] and r["usciti"] and not r["da_vedere"]):
            # togliere: prima le scorciatoie diventano spunte, poi via solo questa stagione
            db.materializza(c(), tid, m, oggi().isoformat())
            c().execute("DELETE FROM visti_ep WHERE titolo_id=? AND stagione=?", (tid, n))
            m = mio(tid)
            c().execute("UPDATE miei SET stagioni_viste=? WHERE titolo_id=?",
                        (",".join(str(x) for x in sorted(db.viste(m) - {n})), tid))
        elif r["noti"]:
            c().executemany("INSERT OR IGNORE INTO visti_ep VALUES (?,?,?,?,'mano')",
                            [(tid, n, e[0], oggi().isoformat()) for e in c().execute(
                                "SELECT numero FROM episodi WHERE titolo_id=? AND stagione=? AND uscita<=?",
                                (tid, n, oggi().isoformat()))])
        else:
            c().execute("UPDATE miei SET stagioni_viste=? WHERE titolo_id=?",
                        (",".join(str(x) for x in sorted(db.viste(m) | {n})), tid))
        ancora = f"#s{n}"
    elif az == "episodio":
        n, e = request.form.get("n", type=int), request.form.get("e", type=int)
        if not c().execute("SELECT 1 FROM episodi WHERE titolo_id=? AND stagione=? AND numero=?", (tid, n, e)).fetchone():
            abort(400)
        m = mio(tid, crea=True)
        gia = e in db.episodi_visti(c(), tid, m).get(n, set())
        db.materializza(c(), tid, m, oggi().isoformat())
        if gia:
            c().execute("DELETE FROM visti_ep WHERE titolo_id=? AND stagione=? AND numero=?", (tid, n, e))
        else:
            c().execute("INSERT OR IGNORE INTO visti_ep VALUES (?,?,?,?,'mano')", (tid, n, e, oggi().isoformat()))
        ancora = f"#s{n}"
    elif az == "tutte_viste":
        mio(tid, crea=True)
        # «viste fino a oggi» con le date americane segnerebbe anche una stagione
        # che in Italia non c'e' ancora: ci si ferma al giorno prima della sua uscita
        fino = oggi()
        fuori = db.non_in_italia(c(), tid, oggi().isoformat())
        for n, u in c().execute("SELECT numero, uscita FROM stagioni WHERE titolo_id=? AND uscita IS NOT NULL", (tid,)):
            if n in fuori:
                fino = min(fino, dt.date.fromisoformat(u) - dt.timedelta(days=1))
        c().execute("UPDATE miei SET viste_fino=? WHERE titolo_id=?", (fino.isoformat(), tid))
        ancora = "#stagioni"
    elif az == "tutte_da_vedere":
        # il contrario: via ogni segno di «visto», dalle tre vie
        mio(tid, crea=True)
        c().execute("DELETE FROM visti_ep WHERE titolo_id=?", (tid,))
        c().execute("UPDATE miei SET stagioni_viste='', viste_fino=NULL WHERE titolo_id=?", (tid,))
        ancora = "#stagioni"
    elif az == "italia":
        n = request.form.get("n", type=int)
        if not n or not c().execute("SELECT 1 FROM stagioni WHERE titolo_id=? AND numero=?", (tid, n)).fetchone():
            abort(400)
        if request.form.get("modo") == "togli":
            c().execute("DELETE FROM stagioni_italia WHERE titolo_id=? AND numero=?", (tid, n))
        else:
            dal = request.form.get("dal", "").strip() or None
            if dal:
                try:
                    dal = dt.date.fromisoformat(dal).isoformat()
                except ValueError:
                    abort(400)
            c().execute("""INSERT INTO stagioni_italia VALUES (?,?,?) ON CONFLICT(titolo_id, numero)
                           DO UPDATE SET dal=excluded.dal""", (tid, n, dal))
        ancora = f"#s{n}"
    elif az == "lista":
        lid = request.form.get("lista", type=int)
        if not c().execute("SELECT 1 FROM liste WHERE id=?", (lid,)).fetchone():
            abort(400)
        mio(tid, crea=True)
        if c().execute("DELETE FROM lista_titoli WHERE lista_id=? AND titolo_id=?", (lid, tid)).rowcount == 0:
            c().execute("INSERT INTO lista_titoli VALUES (?,?,?)", (lid, tid, oggi().isoformat()))
            c().commit()
            assicura_scheda(tipo, tmdb_id)     # dalla ricerca arriva solo il minimo: serve la scheda per il consigliere
        ancora = "#liste"
    elif az == "rimuovi":
        c().execute("DELETE FROM lista_titoli WHERE titolo_id=?", (tid,))
        c().execute("DELETE FROM miei WHERE titolo_id=?", (tid,))
    elif az in ("non_ce", "ce_di_nuovo"):
        # TMDB dice che e' su quel servizio, ma non e' vero (succede: la copia di TMDB resta indietro)
        sid = request.form.get("servizio", type=int)
        if sid not in logica.servizi_disponibili(c(), tid, grezzi=True):
            abort(400)
        if az == "non_ce":
            c().execute("INSERT OR IGNORE INTO correzioni VALUES (?,?,?)", (tid, sid, oggi().isoformat()))
        else:
            c().execute("DELETE FROM correzioni WHERE titolo_id=? AND servizio_id=?", (tid, sid))
        ancora = "#dove"
    elif az == "pass":
        # il livello che basta per il titolo, dove TMDB non distingue i pass; vuoto = automatico
        sid = request.form.get("servizio", type=int)
        lv = livelli_del_titolo(tid)
        if not lv:
            abort(400)
        if sid:
            if sid not in {lv["leggero"]["id"]} | {f["id"] for f in lv["pieni"]}:
                abort(400)
            c().execute("INSERT OR REPLACE INTO pass_titoli VALUES (?,?,?)", (tid, sid, oggi().isoformat()))
        else:
            c().execute("DELETE FROM pass_titoli WHERE titolo_id=?", (tid,))
        ancora = "#dove"
    elif az == "nascondi":
        if mio(tid):
            abort(400)          # un mio titolo si toglie con «rimuovi», non si nasconde
        if c().execute("DELETE FROM nascosti WHERE titolo_id=?", (tid,)).rowcount == 0:
            c().execute("INSERT INTO nascosti VALUES (?,?)", (tid, oggi().isoformat()))
            c().execute("DELETE FROM consigliati WHERE titolo_id=?", (tid,))
    else:
        abort(400)
    if az in ("non_ce", "ce_di_nuovo", "pass"):
        if mio(tid):
            logica.sincronizza_da_vedere(c(), oggi(), solo=tid)    # un servizio in meno puo' cambiare cosa c'e' da vedere
    elif az not in ("rimuovi", "nascondi"):
        # qualunque scelta che lo rende mio vince su un «non mi interessa» di prima
        c().execute("DELETE FROM nascosti WHERE titolo_id=?", (tid,))
        if az == "lista":
            c().execute("UPDATE miei SET tolto_auto=NULL WHERE titolo_id=?", (tid,))   # scelta a mano: vince lei
        else:
            logica.sincronizza_da_vedere(c(), oggi(), solo=tid)
    if az in AZIONI_PIANO:
        nome = c().execute("SELECT titolo FROM titoli WHERE id=?", (tid,)).fetchone()[0] or tid
        spesa.causa(c(), f"«{nome}»: {AZIONI_PIANO[az]}")
    c().commit()
    torna = request.form.get("torna", "")
    if dopo_sicuro(torna):
        return redirect(torna)
    return redirect(url_for("scheda", tipo=tipo, tmdb_id=tmdb_id) + ancora)


@app.route("/consigliati", methods=["POST"])
def consigliati_azione():
    tid = request.form.get("titolo", "")
    m = re.fullmatch(r"(movie|tv):(\d+)", tid)
    if not m or not c().execute("SELECT 1 FROM titoli WHERE id=?", (tid,)).fetchone():
        abort(400)
    az = request.form.get("azione")
    if az == "nascondi":
        c().execute("INSERT OR IGNORE INTO nascosti VALUES (?,?)", (tid, oggi().isoformat()))
    elif az == "ripristina":
        c().execute("DELETE FROM nascosti WHERE titolo_id=?", (tid,))
    elif az == "aggiungi":
        lid = int(db.meta(c(), "lista_da_vedere") or 0)
        mio(tid, crea=True)
        c().execute("DELETE FROM nascosti WHERE titolo_id=?", (tid,))
        if lid:
            c().execute("INSERT OR IGNORE INTO lista_titoli VALUES (?,?,?)", (lid, tid, oggi().isoformat()))
        spesa.causa(c(), f"«{c().execute('SELECT titolo FROM titoli WHERE id=?', (tid,)).fetchone()[0] or tid}»: aggiunto dai consigliati")
        c().commit()
        assicura_scheda(m.group(1), int(m.group(2)))
    else:
        abort(400)
    c().execute("DELETE FROM consigliati WHERE titolo_id=?", (tid,))
    c().commit()
    torna = request.form.get("torna", "")
    return redirect(torna if dopo_sicuro(torna) else url_for("casa"))


@app.route("/liste")
def liste():
    righe = c().execute("""SELECT l.*, COUNT(x.titolo_id) AS n FROM liste l LEFT JOIN lista_titoli x ON x.lista_id=l.id
                           GROUP BY l.id ORDER BY l.ordine, l.nome""").fetchall()
    speciali = dict(
        piaciuti=c().execute("SELECT COUNT(*) FROM miei WHERE mi_piace=1").fetchone()[0],
        avvisi=c().execute("SELECT COUNT(*) FROM miei WHERE avvisi=1").fetchone()[0],
        tutti=c().execute("SELECT COUNT(*) FROM miei").fetchone()[0],
        visti=c().execute("SELECT COUNT(*) FROM miei WHERE tolto_auto IS NOT NULL").fetchone()[0])
    return render_template("liste.html", liste=righe, speciali=speciali)


@app.route("/liste", methods=["POST"])
def liste_azione():
    az = request.form.get("azione")
    nome = re.sub(r"[\x00-\x1f\x7f]", "", request.form.get("nome", "")).strip()[:60]
    lid = request.form.get("lista", type=int)
    if az == "nuova" and nome:
        c().execute("INSERT OR IGNORE INTO liste (nome) VALUES (?)", (nome,))
    elif az == "rinomina" and nome and lid:
        c().execute("UPDATE OR IGNORE liste SET nome=? WHERE id=?", (nome, lid))
    elif az == "elimina" and lid:
        # i titoli restano fra i miei (e nelle altre liste): si toglie solo il contenitore
        c().execute("DELETE FROM liste WHERE id=?", (lid,))
    else:
        abort(400)
    c().commit()
    return redirect(url_for("liste"))


@app.route("/liste/<chi>")
def lista(chi):
    filtri = dict(servizio=request.args.get("servizio", type=int),
                  da_vedere=request.args.get("da_vedere") == "1",
                  miei_abb=request.args.get("miei_abb") == "1",
                  tipo=request.args.get("tipo") if request.args.get("tipo") in ("movie", "tv") else None)
    if chi.isdigit():
        l = c().execute("SELECT * FROM liste WHERE id=?", (int(chi),)).fetchone()
        if not l:
            abort(404)
        nome = l["nome"]
        righe = c().execute("""SELECT t.* FROM lista_titoli x JOIN titoli t ON t.id=x.titolo_id
                               WHERE x.lista_id=? ORDER BY x.aggiunto DESC""", (l["id"],)).fetchall()
    elif chi == "visti":
        l, nome = None, "Visti"
        dv = logica.da_vedere(c(), oggi())
        tutti = c().execute("SELECT t.*, m.visto FROM miei m JOIN titoli t ON t.id=m.titolo_id ORDER BY m.aggiunto DESC").fetchall()
        righe = [t for t in tutti if logica.finito(c(), t, oggi(), dv)]
    elif chi in ("piaciuti", "avvisi", "tutti"):
        l = None
        nome = {"piaciuti": "Mi piace", "avvisi": "Con avvisi", "tutti": "Tutti i miei titoli"}[chi]
        cond = {"piaciuti": "m.mi_piace=1", "avvisi": "m.avvisi=1", "tutti": "1"}[chi]
        righe = c().execute(f"SELECT t.* FROM miei m JOIN titoli t ON t.id=m.titolo_id WHERE {cond} "
                            "ORDER BY m.aggiunto DESC").fetchall()
    else:
        abort(404)
    elenco = schede_elenco(righe)
    servizi = c().execute("SELECT * FROM servizi WHERE seguito=1 ORDER BY ordine").fetchall()
    miei_abb = {s["id"] for s in servizi if abbonato(s)}
    dv = logica.da_vedere(c(), oggi())
    for x in elenco:
        x["dv"] = dv.get(x["t"]["id"])
    if filtri["servizio"]:
        elenco = [x for x in elenco if filtri["servizio"] in x["dove"]]
    if filtri["miei_abb"]:
        elenco = [x for x in elenco if x["dove"].keys() & miei_abb]
    if filtri["da_vedere"]:
        elenco = [x for x in elenco if x["dv"] and x["dv"]["pronte"]]
    if filtri["tipo"]:
        elenco = [x for x in elenco if x["t"]["tipo"] == filtri["tipo"]]
    return render_template("lista.html", l=l, chi=chi, nome=nome, elenco=elenco, servizi=servizi, f=filtri)


@app.route("/servizio/<int:sid>")
def servizio(sid):
    s = c().execute("SELECT * FROM servizi WHERE id=?", (sid,)).fetchone()
    if not s:
        abort(404)
    o = oggi()
    logica.scadenze(c(), o); c().commit()
    s = c().execute("SELECT * FROM servizi WHERE id=?", (sid,)).fetchone()
    x = next((v for v in logica.consigli(c(), o) if v["s"]["id"] == sid), None)
    dv = logica.da_vedere(c(), o)
    # tutti i miei titoli che si vedono qui con l'abbonamento, adesso
    miei_qui = [t for t in c().execute("SELECT t.* FROM miei m JOIN titoli t ON t.id=m.titolo_id ORDER BY t.titolo")
                if sid in logica.servizi_disponibili(c(), t["id"])]
    elenco = schede_elenco(miei_qui)
    for y in elenco:
        y["dv"] = dv.get(y["t"]["id"])
    da_vedere_qui = [y for y in elenco if y["dv"] and y["dv"]["pronte"]]
    altri = [y for y in elenco if not (y["dv"] and y["dv"]["pronte"])]
    dal = (o - dt.timedelta(days=30)).isoformat()
    nuovi = c().execute("""SELECT t.*, e.quando FROM eventi e JOIN titoli t ON t.id=e.titolo_id
                           WHERE e.tipo='catalogo' AND e.servizio_id=? AND e.quando>=? ORDER BY e.quando DESC, e.id DESC LIMIT 40""",
                        (sid, dal)).fetchall()
    provider = c().execute("SELECT nome FROM provider WHERE servizio_id=? ORDER BY priorita", (sid,)).fetchall()
    return render_template("servizio.html", s=s, x=x, da_vedere=da_vedere_qui, altri=altri,
                           consigliati=consigliati(sid, 12), lista_dv=int(db.meta(c(), "lista_da_vedere") or 0),
                           arrivi=arrivi(sid, 10), n_arrivi=len(arrivi(sid)),
                           nuovi=schede_elenco(nuovi), provider=[p["nome"] for p in provider], o=o)


@app.route("/in-arrivo")
def in_arrivo():
    sid = request.args.get("servizio", type=int)
    return render_template("in_arrivo.html", arrivi=arrivi(sid), conta=conta_arrivi(), sid=sid,
                           calcolato=c().execute("SELECT MAX(calcolato) FROM in_arrivo").fetchone()[0])


@app.route("/novita")
def novita():
    giorni = 30
    dal = (oggi() - dt.timedelta(days=giorni)).isoformat()
    servizio = request.args.get("servizio", type=int)
    mie = c().execute("""SELECT e.*, t.poster, t.titolo AS nome FROM eventi e LEFT JOIN titoli t ON t.id=e.titolo_id
                         WHERE e.tipo != 'catalogo' AND e.quando >= ? ORDER BY e.quando DESC, e.id DESC""", (dal,)).fetchall()
    q = """SELECT t.*, e.quando, e.servizio_id FROM eventi e JOIN titoli t ON t.id=e.titolo_id
           WHERE e.tipo='catalogo' AND e.quando >= ?""" + (" AND e.servizio_id=?" if servizio else "") + \
        " ORDER BY e.quando DESC, e.id DESC LIMIT 200"
    cat = c().execute(q, (dal, servizio) if servizio else (dal,)).fetchall()
    servizi = c().execute("SELECT * FROM servizi WHERE seguito=1 ORDER BY ordine").fetchall()
    base = {r[0]: r[1] for r in c().execute("SELECT servizio_id, MIN(dal) FROM catalogo GROUP BY servizio_id")}
    return render_template("novita.html", mie=mie, catalogo=schede_elenco(cat), servizi=servizi,
                           servizio=servizio, base=base, giorni=giorni)


def offerte_di():
    out = collections.defaultdict(list)
    for r in c().execute("SELECT * FROM offerte_disponibili ORDER BY attivabile_fino IS NULL, attivabile_fino, id"):
        out[r["servizio_id"]].append(r)
    return out


@app.route("/abbonamenti")
def abbonamenti():
    o = oggi()
    logica.scadenze(c(), o); c().commit()
    consigli = {x["s"]["id"]: x for x in logica.consigli(c(), o)}
    servizi = c().execute("SELECT * FROM servizi ORDER BY seguito DESC, ordine, nome").fetchall()
    mensile = 0.0
    for s in servizi:
        pr = logica.prezzo_al(s, logica.data(s["rinnovo"]) if s["rinnovo"] else o)    # il prossimo addebito
        if s["stato"] == "attivo" and pr and not logica.in_pausa(s, o):
            mensile += pr / (12 if s["ciclo"] == "anno" else 1)
    generali = spesa.promemoria_generali(c())
    avviso_pass = db.meta(c(), "avviso_pass") == "1"
    return render_template("abbonamenti.html", servizi=servizi, consigli=consigli, mensile=mensile, o=o, generali=generali,
                           avviso_pass=avviso_pass, nomi={s["id"]: s["nome"] for s in servizi},
                           offerte_disp=offerte_di(), inizio_offerta=lambda s: logica.inizio_offerta(s, o),
                           non_attivabile=lambda s: logica.offerta_non_valutabile(s, {x["id"]: x for x in servizi}, o),
                           prezzo_al=logica.prezzo_al, primo_pieno=lambda s: logica.primo_pieno(s, o),
                           promemoria_di=lambda s: spesa.leggi_promemoria(s["promemoria"]),
                           correggi=request.args.get("correggi", type=int),
                           in_pausa=lambda s: logica.in_pausa(s, o), programmata=lambda s: logica.pausa_programmata(s, o))


def piano_cambiato(o, p):
    """Il cambiamento del piano da mostrare in pagina, o None. Segna che e' stato
    mostrato: di notte non arriva una notifica per una cosa gia' vista."""
    try:
        cam = cambiamenti.stato(c(), o, p)
    except Exception as e:                         # l'avviso non deve rompere la pagina
        log(f"piano cambiato: {e}")
        return None
    if cam and db.meta(c(), cambiamenti.MOSTRATO) != cam["chiave"]:
        db.meta(c(), cambiamenti.MOSTRATO, cam["chiave"]); c().commit()
    return cam


def torna_a(predefinito):
    torna = request.form.get("torna", "")
    return redirect(torna if dopo_sicuro(torna) else predefinito)


@app.route("/piano/visto", methods=["POST"])
def piano_visto():
    """«Va bene»: il piano di adesso diventa quello approvato."""
    o = oggi()
    cambiamenti.segna_visto(c(), logica.piano_attuale(c(), o))
    return torna_a(url_for("piano"))


@app.route("/rimanda", methods=["POST"])
def rimanda():
    """Rimandare un titolo nel piano: «solo se gratis», «non prima del…», o rimetterlo."""
    tid = request.form.get("titolo", "")
    if not c().execute("SELECT 1 FROM miei WHERE titolo_id=?", (tid,)).fetchone():
        abort(400)
    modo = request.form.get("modo", "")
    if modo == "gratis":
        valore = "gratis"
    elif modo == "data":
        try:
            d = dt.date.fromisoformat(request.form.get("data", ""))
        except ValueError:
            abort(400)
        if not d or d <= oggi() or d > oggi() + dt.timedelta(days=366):
            abort(400)
        valore = d.isoformat()
    elif modo == "no":
        valore = None
    else:
        abort(400)
    c().execute("UPDATE miei SET rimanda=? WHERE titolo_id=?", (valore, tid))
    nome = c().execute("SELECT titolo FROM titoli WHERE id=?", (tid,)).fetchone()[0] or tid
    spesa.causa(c(), f"«{nome}»: " + ("rimandato, solo se gratis" if valore == "gratis" else
                                      f"non prima del {logica.gm(valore)}" if valore else "non più rimandato"))
    c().commit()
    log(f"rimanda {tid}: {valore}")
    return torna_a(url_for("piano"))


@app.route("/abbonamenti/<int:sid>/escluso", methods=["POST"])
def servizio_escluso(sid):
    """«Non attivarlo»: il piano non paga piu' il servizio, ma usa cio' che e' gia'
    pagato; o lo rimette. Il valore e' esplicito: due tocchi non si annullano."""
    s = c().execute("SELECT * FROM servizi WHERE id=?", (sid,)).fetchone()
    if not s:
        abort(404)
    v = request.form.get("valore")
    if v not in ("0", "1"):
        abort(400)
    if int(v) != (s["escluso"] or 0):
        c().execute("UPDATE servizi SET escluso=? WHERE id=?", (int(v), sid))
        spesa.causa(c(), f"{s['nome']}: " + ("escluso dal piano" if v == "1" else "rimesso nel piano"))
        c().commit()
        log(f"servizio {sid}: escluso {v} da {g.tok['sub']}")
        try:
            calendario.aggiorna(c(), oggi())
        except Exception as e:
            log(f"calendario: {e}")
    return torna_a(url_for("piano"))


@app.route("/piano/risparmio")
def piano_risparmio():
    """Sostituita dalla pagina Spesa: i vecchi link ci portano."""
    return redirect(url_for("spesa_pagina"), 301)


@app.route("/piano", methods=["GET", "POST"])
def piano():
    if request.method == "POST":
        if request.form.get("azione") != "calendario":
            ore = request.form.get("ore", type=int)
            if not ore or not 1 <= ore <= 200:
                abort(400)
            if str(ore) != db.meta(c(), "ore_mese"):
                spesa.causa(c(), f"Piano: {ore} ore al mese")
            db.meta(c(), "ore_mese", ore); c().commit()
        try:
            calendario.aggiorna(c(), oggi())         # il calendario segue subito il piano nuovo
        except Exception as e:
            log(f"calendario: {e}")                  # l'esito e' in meta e si vede in pagina
        return redirect(url_for("piano"))
    o = oggi()
    logica.scadenze(c(), o); c().commit()
    p = logica.piano_attuale(c(), o)
    cam = piano_cambiato(o, p)
    rimandati = c().execute("""SELECT t.*, m.rimanda FROM miei m JOIN titoli t ON t.id=m.titolo_id
                               WHERE m.rimanda IS NOT NULL ORDER BY t.titolo""").fetchall()
    cal = json.loads(db.meta(c(), "calendario_esito") or "null") if calendario.conf() else None
    tre_mesi = lambda d: logica.piu_mesi(logica.data(d) if isinstance(d, str) else d, 3).isoformat()
    t0 = time.monotonic()
    offerte = logica.valuta_offerte(c(), o, p)
    if offerte:
        log(f"piano: {len(offerte)} offerte valutate in {time.monotonic() - t0:.2f} s")
    return render_template("piano.html", p=p, breve=logica.breve, o=o, cal=cal, tre_mesi=tre_mesi, cam=cam, rimandati=rimandati, domani=(o + dt.timedelta(days=1)).isoformat(),
                           offerte=offerte, STIME=logica.STIME_OFFERTE,
                           cal_configurato=calendario.conf() is not None)


def campo_data(nome):
    v = request.form.get(nome, "").strip()
    if not v:
        return None
    try:
        return dt.date.fromisoformat(v).isoformat()
    except ValueError:
        abort(400)


@app.route("/abbonamenti/<int:sid>", methods=["POST"])
def abbonamento_salva(sid):
    prima = c().execute("SELECT * FROM servizi WHERE id=?", (sid,)).fetchone()
    if not prima:
        abort(404)
    stato = request.form.get("stato")
    ciclo = request.form.get("ciclo")
    if stato not in ("attivo", "disdetto", "mai", "pausa") or ciclo not in ("mese", "anno"):
        abort(400)
    pausa_fino = pausa_dal = proroghe = None
    if stato == "pausa":
        # la pausa e' un «attivo» che non costa fino a quel giorno, poi riparte e addebita;
        # con «dal» nel futuro e' chiesta per il rinnovo, e fino ad allora si guarda
        pausa_fino, pausa_dal = campo_data("pausa_fino"), campo_data("pausa_dal")
        if not pausa_fino or pausa_fino <= oggi().isoformat() or (pausa_dal and pausa_dal >= pausa_fino):
            abort(400)
        if pausa_dal and pausa_dal <= oggi().isoformat():
            pausa_dal = None                                      # gia' cominciata
        proroghe = request.form.get("pausa_proroghe", type=int)
        proroghe = proroghe if proroghe is not None and 0 <= proroghe < 10 else None    # vuoto = non si sa
        stato = "attivo"
    def euro(k):
        x = request.form.get(k, "").replace(",", ".").strip()
        try:
            x = round(float(x), 2) if x else None
        except ValueError:
            abort(400)
        if x is not None and not 0 <= x < 10000:
            abort(400)
        return x
    prezzo, offerta = euro("prezzo"), euro("prezzo_offerta")
    # offerta: prezzo scontato fino al giorno dell'ultimo addebito scontato, poi il pieno;
    # vincolata = non si disdice prima (il piano conta quei mesi come gia' spesi)
    offerta_fino = campo_data("offerta_fino") if offerta is not None else None
    if offerta is not None and not offerta_fino:
        abort(400)
    vincolo = 1 if offerta is not None and request.form.get("offerta_vincolo") else 0
    fine = campo_data("fine") if stato == "disdetto" else None
    if stato == "disdetto" and not fine and campo_data("rinnovo"):
        # disdetto senza data: resta attivo fino al giorno prima del rinnovo che non avverra'
        fine = (logica.data(campo_data("rinnovo")) - dt.timedelta(days=1)).isoformat()
    conserva = request.form.get("conserva_mesi", type=int)
    pulito = lambda k, n: re.sub(r"[\x00-\x1f\x7f]", " ", request.form.get(k, "")).strip()[:n] or None
    # «30x3» = a passi, poi si proroga (Netflix); «14, 28, 56» = si sceglie all'inizio (Disney+)
    grezze = request.form.get("pausa_durate", "")
    a_passi = re.fullmatch(r"\s*(\d{1,3})\s*[xX]\s*(\d{1,2})\s*", grezze)
    durate = [f"{int(a_passi.group(1))}x{int(a_passi.group(2))}"] if a_passi else \
        sorted({int(x) for x in re.split(r"[,\s]+", grezze) if x.isdigit() and 0 < int(x) <= 366})
    c().execute("""UPDATE servizi SET stato=?, prezzo=?, ciclo=?, rinnovo=?, fine=?, canale=?, conserva_mesi=?, note=?,
                   pausa_fino=?, pausa_dal=?, pausa_proroghe=?, pausa_durate=?,
                   prezzo_offerta=?, offerta_fino=?, offerta_vincolo=? WHERE id=?""",
                (stato, prezzo, ciclo, pausa_fino or campo_data("rinnovo"), fine, pulito("canale", 60),
                 conserva if conserva and 0 < conserva < 120 else None, pulito("note", 300), pausa_fino, pausa_dal, proroghe,
                 ",".join(map(str, durate)) or None, offerta, offerta_fino, vincolo, sid))
    dopo = c().execute("SELECT * FROM servizi WHERE id=?", (sid,)).fetchone()
    o = oggi()
    if spesa.stato_del_giorno(dopo, o) == "attivo" and spesa.stato_del_giorno(prima, o) != "attivo":
        # attivato (o ripreso) da qui: l'addebito e' un ciclo prima del rinnovo segnato
        d = logica.ultimo_addebito(dopo, o)
        if d:
            spesa.registra_addebito(c(), dopo, d, "attivazione" if prima["stato"] != "attivo" else "ripresa", o)
    cambiati = [n for k, n in (("stato", "stato"), ("prezzo", "prezzo"), ("ciclo", "ciclo"), ("rinnovo", "rinnovo"), ("fine", "fine"),
                               ("pausa_fino", "pausa"), ("pausa_dal", "pausa"), ("pausa_durate", "pause concesse"),
                               ("prezzo_offerta", "offerta"), ("offerta_fino", "offerta"), ("offerta_vincolo", "vincolo"))
                if prima[k] != dopo[k]]
    if cambiati:
        spesa.causa(c(), f"Abbonamenti: {dopo['nome']}, cambiato {', '.join(dict.fromkeys(cambiati))}")
    spesa.registra_stati(c(), o)
    c().commit()
    log(f"abbonamento {sid}: stato {stato} da {g.tok['sub']}")
    return redirect(url_for("abbonamenti") + f"#s{sid}")


FATTI = {"disdetto": "segnato disdetto", "pausa": "segnato in pausa", "ripreso": "segnato ripreso",
         "prolungata": "pausa prolungata", "attivato": "segnato attivato"}


@app.route("/abbonamenti/<int:sid>/offerte", methods=["POST"])
def offerte_servizio(sid):
    """Offerte vincolate da valutare: aggiungi, togli, «l'ho attivata oggi».
    Solo servizi mensili che il piano considera (il prezzo dell'offerta e' al mese)."""
    s = c().execute("SELECT * FROM servizi WHERE id=?", (sid,)).fetchone()
    if not s:
        abort(404)
    az, o = request.form.get("azione"), oggi()
    if az != "togli" and (s["ciclo"] != "mese" or not s["nel_piano"] or not s["seguito"]):
        abort(400)
    if az == "aggiungi":
        x = request.form.get("prezzo", "").replace(",", ".").strip()
        try:
            prezzo = round(float(x), 2)
        except ValueError:
            abort(400)
        mesi = request.form.get("mesi", type=int)
        if not 0 <= prezzo < 10000 or not mesi or not 1 <= mesi <= 36:
            abort(400)
        note = re.sub(r"[\x00-\x1f\x7f]", " ", request.form.get("note", "")).strip()[:120] or None
        c().execute("INSERT INTO offerte_disponibili (servizio_id, prezzo, mesi, attivabile_fino, note, creata) VALUES (?,?,?,?,?,?)",
                    (sid, prezzo, mesi, campo_data("attivabile_fino"), note, o.isoformat()))
        spesa.causa(c(), f"{s['nome']}: offerta da valutare aggiunta")
    elif az in ("togli", "attivata"):
        off = c().execute("SELECT * FROM offerte_disponibili WHERE id=? AND servizio_id=?",
                          (request.form.get("offerta", type=int), sid)).fetchone()
        if not off:
            abort(404)
        if az == "attivata":
            serv = {r["id"]: r for r in c().execute("SELECT * FROM servizi")}
            if logica.offerta_non_valutabile(s, serv, o) or (off["attivabile_fino"] and off["attivabile_fino"] < o.isoformat()):
                abort(400)                       # vincolo in corso (anche di un altro pass), pausa, offerta scaduta
            da = logica.inizio_offerta(s, o)
            fino = logica.piu_mesi(da, off["mesi"] - 1).isoformat()   # ultimo addebito scontato
            if da == o:                          # non pagato: attivata adesso, primo addebito oggi
                c().execute("""UPDATE servizi SET stato='attivo', rinnovo=?, fine=NULL, pausa_fino=NULL, pausa_dal=NULL,
                               prezzo_offerta=?, offerta_fino=?, offerta_vincolo=1 WHERE id=?""",
                            (logica.piu_mesi(o, 1).isoformat(), off["prezzo"], fino, sid))
                dopo = c().execute("SELECT * FROM servizi WHERE id=?", (sid,)).fetchone()
                spesa.registra_addebito(c(), dopo, o, "attivazione", o)
            else:                                # gia' pagato fino al rinnovo: l'offerta parte da li'
                c().execute("UPDATE servizi SET prezzo_offerta=?, offerta_fino=?, offerta_vincolo=1 WHERE id=?",
                            (off["prezzo"], fino, sid))
            euro = f"{off['prezzo']:.2f}".replace(".", ",")
            spesa.causa(c(), f"{s['nome']}: offerta attivata, {euro} € per {off['mesi']} mesi dal {da.strftime('%d/%m/%Y')}")
            log(f"abbonamento {sid}: offerta {off['id']} attivata ({off['prezzo']} x {off['mesi']}, dal {da}) da {g.tok['sub']}")
        else:
            spesa.causa(c(), f"{s['nome']}: offerta da valutare tolta")
        c().execute("DELETE FROM offerte_disponibili WHERE id=?", (off["id"],))
    else:
        abort(400)
    spesa.registra_stati(c(), o)
    c().commit()
    if az == "attivata":
        try:
            calendario.aggiorna(c(), o)
        except Exception as e:
            log(f"calendario: {e}")
    torna = request.form.get("torna", "")
    return redirect(torna if dopo_sicuro(torna) else url_for("abbonamenti") + f"#s{sid}")


@app.route("/abbonamenti/avviso-pass", methods=["POST"])
def avviso_pass():
    db.meta(c(), "avviso_pass", 0); c().commit()
    return redirect(url_for("abbonamenti"))


@app.route("/abbonamenti/<int:sid>/fatto", methods=["POST"])
def abbonamento_fatto(sid):
    """Un tocco dal piano: «l'ho disdetto» / «l'ho attivato oggi». Poi il piano e
    il calendario si ricalcolano (il «Disdici» del calendario sparisce da solo)."""
    s = c().execute("SELECT * FROM servizi WHERE id=?", (sid,)).fetchone()
    if not s:
        abort(404)
    az, o = request.form.get("azione"), oggi()
    pausa = logica.in_pausa(s, o)
    programmata = logica.pausa_programmata(s, o)
    fino = campo_data("fino")
    if az == "disdetto" and s["stato"] == "attivo":
        # disdetto durante la pausa: finisce subito (in pausa non si usa comunque);
        # con la pausa solo chiesta, resta pagato fino al giorno prima
        fine = o if pausa else logica.data(s["pausa_dal"]) - dt.timedelta(days=1) if programmata \
            else logica.data(s["rinnovo"]) - dt.timedelta(days=1) if s["rinnovo"] else o
        c().execute("UPDATE servizi SET stato='disdetto', fine=?, pausa_fino=NULL, pausa_dal=NULL WHERE id=?",
                    (max(fine, o).isoformat(), sid))
    elif az == "pausa" and s["stato"] == "attivo" and not logica.pausa_chiesta(s, o):
        # Netflix e Disney+ mettono in pausa dal rinnovo: fino ad allora si guarda
        dal = s["rinnovo"] if s["rinnovo"] and s["rinnovo"] > o.isoformat() else None
        if not fino or fino <= max(o.isoformat(), dal or ""):
            abort(400)
        n = request.form.get("proroghe", type=int)
        c().execute("UPDATE servizi SET pausa_fino=?, pausa_dal=?, rinnovo=?, pausa_proroghe=? WHERE id=?",
                    (fino, dal, fino, n if n is not None and 0 <= n < 10 else None, sid))
    elif az == "ripreso" and programmata:
        # pausa annullata prima che cominci: si rinnova come prima
        c().execute("UPDATE servizi SET rinnovo=pausa_dal, pausa_fino=NULL, pausa_dal=NULL WHERE id=?", (sid,))
    elif az == "prolungata" and (pausa or programmata):
        if not fino or fino <= s["pausa_fino"]:
            abort(400)
        c().execute("UPDATE servizi SET pausa_fino=?, rinnovo=?, pausa_proroghe=CASE WHEN pausa_proroghe IS NULL THEN NULL ELSE MAX(pausa_proroghe - 1, 0) END WHERE id=?",
                    (fino, fino, sid))
    elif az == "ripreso" and pausa:
        rinnovo = logica.piu_mesi(o, 12 if s["ciclo"] == "anno" else 1)
        c().execute("UPDATE servizi SET pausa_fino=NULL, rinnovo=? WHERE id=?", (rinnovo.isoformat(), sid))
    elif az == "attivato" and s["stato"] != "attivo":
        rinnovo = logica.piu_mesi(o, 12 if s["ciclo"] == "anno" else 1)
        c().execute("UPDATE servizi SET stato='attivo', rinnovo=?, fine=NULL WHERE id=?", (rinnovo.isoformat(), sid))
    else:
        abort(400)
    if az in ("attivato", "ripreso") and not programmata:
        dopo = c().execute("SELECT * FROM servizi WHERE id=?", (sid,)).fetchone()
        spesa.registra_addebito(c(), dopo, o, "attivazione" if az == "attivato" else "ripresa", o)
    spesa.causa(c(), f"{s['nome']}: {FATTI.get(az, az)}")
    spesa.registra_stati(c(), o)
    c().commit()
    log(f"abbonamento {sid}: {az} da {g.tok['sub']}")
    try:
        calendario.aggiorna(c(), o)
    except Exception as e:
        log(f"calendario: {e}")
    torna = request.form.get("torna", "")
    return redirect(torna if dopo_sicuro(torna) else url_for("piano"))


@app.route("/impostazioni")
def impostazioni():
    servizi = c().execute("SELECT * FROM servizi ORDER BY seguito DESC, ordine, nome").fetchall()
    provider = c().execute("""SELECT p.*, (SELECT COUNT(DISTINCT titolo_id) FROM disponibilita d WHERE d.provider_id=p.id) AS n
                              FROM provider p ORDER BY p.servizio_id IS NULL, p.priorita, p.nome""").fetchall()
    nascosti = c().execute("""SELECT t.* FROM nascosti n JOIN titoli t ON t.id=n.titolo_id
                              ORDER BY n.quando DESC, t.titolo""").fetchall()
    registro = db.DATI / db.GIRO_LOG
    try:
        righe = registro.read_text(errors="replace").splitlines()[-6:] if registro.exists() else []
        lanciato = dt.datetime.fromtimestamp(registro.stat().st_mtime) if registro.exists() else None
    except OSError:
        righe, lanciato = [], None
    return render_template("impostazioni.html", servizi=servizi, provider=provider, nascosti=nascosti,
                           STIME=logica.STIME_OFFERTE, stima=db.meta(c(), "offerte_stima") or "prudente",
                           promemoria=spesa.promemoria_generali(c()), predefiniti=spesa.leggi_promemoria(db.meta(c(), "promemoria")) is None,
                           ultimo_giro=db.meta(c(), "ultimo_giro"), in_corso=db.giro_in_corso(),
                           registro=righe, lanciato=lanciato,
                           dispositivi=sorted(accessi.elenco(c()), key=lambda d: d["id"] != g.tok["dsp"]), questo=g.tok["dsp"], durata_accesso=accessi.DURATA_ACCESSO // 60)


@app.route("/impostazioni", methods=["POST"])
def impostazioni_salva():
    az = request.form.get("azione")
    if az == "seguito":
        sid = request.form.get("servizio", type=int)
        c().execute("UPDATE servizi SET seguito=1-seguito WHERE id=?", (sid,))
    elif az == "offerte_stima":
        v = request.form.get("stima")
        if v not in logica.STIME_OFFERTE:
            abort(400)
        if v != (db.meta(c(), "offerte_stima") or "prudente"):
            spesa.causa(c(), f"Impostazioni: offerte vincolate, stima {v}")
        db.meta(c(), "offerte_stima", v)
    elif az == "aggiorna":
        # il giro notturno, adesso: in un processo a parte (dura minuti), con
        # l'uscita in un file che la pagina mostra. Il lucchetto in aggiorna.py
        # impedisce due giri insieme
        if not db.giro_in_corso():
            import subprocess
            # l'uscita resta quella della pagina (journal: il giro lanciato da
            # qui deve comparire nei log come quello notturno); in piu' il file
            registro = db.DATI / db.GIRO_LOG
            registro.write_text("")
            subprocess.Popen([sys.executable, "-u", str(pathlib.Path(__file__).resolve().parent / "aggiorna.py")],
                             stdin=subprocess.DEVNULL, start_new_session=True,
                             env=dict(os.environ, PALINSESTO_REGISTRO=str(registro)),
                             cwd=str(pathlib.Path(__file__).resolve().parent))
            log(f"giro lanciato dalla pagina da {g.tok['sub']}")
            time.sleep(1)       # il tempo di prendere il lucchetto: la pagina dopo dice «in corso»
    elif az == "chiudi_dispositivo":
        dsp = request.form.get("dispositivo", "")
        if dsp == g.tok["dsp"]:
            abort(400)          # questo si chiude con «Esci»
        accessi.chiudi(c(), dsp)
        log(f"dispositivo {dsp[:6]} chiuso dalla pagina da {g.tok['sub']}")
        return redirect(url_for("impostazioni") + "#dispositivi")
    elif az == "chiudi_altri":
        for d in accessi.elenco(c()):
            if d["id"] != g.tok["dsp"]:
                accessi.chiudi(c(), d["id"])
        log(f"altri dispositivi chiusi dalla pagina da {g.tok['sub']}")
        return redirect(url_for("impostazioni") + "#dispositivi")
    elif az == "mappa":
        pid = request.form.get("provider", type=int)
        sid = request.form.get("servizio", type=int) or None
        if sid and not c().execute("SELECT 1 FROM servizi WHERE id=?", (sid,)).fetchone():
            abort(400)
        c().execute("UPDATE provider SET servizio_id=? WHERE id=?", (sid, pid))
    elif az == "nuovo":
        # un servizio nuovo nasce da un provider TMDB: ne prende nome e logo
        pid = request.form.get("provider", type=int)
        p = c().execute("SELECT * FROM provider WHERE id=?", (pid,)).fetchone()
        if not p:
            abort(400)
        cur = c().execute("INSERT OR IGNORE INTO servizi (nome, logo, ordine) VALUES (?,?,50)", (p["nome"], p["logo"]))
        sid = cur.lastrowid or c().execute("SELECT id FROM servizi WHERE nome=?", (p["nome"],)).fetchone()[0]
        c().execute("UPDATE provider SET servizio_id=? WHERE id=?", (sid, pid))
    else:
        abort(400)
    c().commit()
    return redirect(url_for("impostazioni") + ("#aggiorna" if az == "aggiorna" else ""))


# --- spesa --------------------------------------------------------------------
def data_param(nome):
    try:
        return dt.date.fromisoformat(request.args.get(nome, ""))
    except ValueError:
        return None


def vista_spesa(o):
    """Intervallo e filtri: dalla richiesta, se ci sono, altrimenti gli ultimi
    scelti (meta «spesa_vista»), altrimenti dal mese corrente ai cinque dopo."""
    salvata = json.loads(db.meta(c(), "spesa_vista") or "{}")
    if "dal" in request.args or "al" in request.args:
        v = dict(dal=request.args.get("dal", ""), al=request.args.get("al", ""),
                 servizi=[int(x) for x in request.args.getlist("servizio") if x.isdigit()],
                 stati=[x for x in request.args.getlist("stato") if x in spesa.STATI],
                 solo_spesa=request.args.get("solo_spesa") == "1",
                 vista=request.args.get("vista") if request.args.get("vista") in ("tutto", "speso", "previsto") else "tutto",
                 scenario=salvata.get("scenario"), modo=salvata.get("modo"))
    else:
        v = dict(salvata)
    # «Col piano | Se non cambi niente» e «Calendario | Tabella»: si cambiano con un tocco e restano
    if request.args.get("scenario") in ("piano", "senza"):
        v["scenario"] = request.args["scenario"]
    if request.args.get("modo") in ("calendario", "tabella"):
        v["modo"] = request.args["modo"]
    try:
        dal, al = dt.date.fromisoformat(v.get("dal", "")), dt.date.fromisoformat(v.get("al", ""))
    except ValueError:
        dal = o.replace(day=1)
        al = spesa.fine_mese(logica.piu_mesi(dal, 5))
    limite = dt.date(o.year - 5, 1, 1), dt.date(o.year + 5, 12, 31)
    dal, al = min(max(dal, limite[0]), limite[1]), min(max(al, limite[0]), limite[1])
    if al < dal:
        dal, al = al, dal
    ultimo = spesa.fine_mese(logica.piu_mesi(dal.replace(day=1), spesa.MESI_MAX - 1))
    troppo = al > ultimo
    al = min(al, ultimo)
    v = dict(v, dal=dal.isoformat(), al=al.isoformat())
    if v != salvata:
        db.meta(c(), "spesa_vista", json.dumps(v)); c().commit()
    filtri = dict(servizi=set(v.get("servizi") or []), stati=set(v.get("stati") or []),
                  solo_spesa=bool(v.get("solo_spesa")), vista=v.get("vista") or "tutto",
                  scenario=v.get("scenario") or "piano", modo=v.get("modo") or "calendario",
                  # per «e' cambiata»: periodo e filtri, non il modo di guardarli
                  chiave=json.dumps({k: x for k, x in v.items() if k not in ("scenario", "modo")}, sort_keys=True))
    return dal, al, filtri, troppo


def cambio_spesa(r, vista):
    """«Perche' e' cambiata»: confronta i totali con l'ultima volta che la pagina
    li ha mostrati per lo STESSO intervallo e gli stessi filtri, e se sono diversi
    registra il cambiamento con le cause annotate nel frattempo. L'ultimo
    cambiamento resta in pagina finche' non ne arriva un altro."""
    adesso = dt.datetime.now().isoformat(timespec="seconds")
    ultima_causa = c().execute("SELECT COALESCE(MAX(id), 0) FROM cause").fetchone()[0]
    ora = dict(vista=vista, piano=r["tot_piano"], senza=r["tot_senza"], speso=r["tot_speso"], quando=adesso, causa=ultima_causa)
    prima = json.loads(db.meta(c(), "spesa_ultima") or "null")
    cambio = json.loads(db.meta(c(), "spesa_cambio") or "null")
    if prima and prima["vista"] == vista and (prima["piano"], prima["senza"], prima["speso"]) != (ora["piano"], ora["senza"], ora["speso"]):
        cause = [dict(quando=x["quando"], testo=x["testo"]) for x in
                 c().execute("SELECT * FROM cause WHERE id > ? ORDER BY id", (prima.get("causa", 0),))]
        delta = lambda k: round(ora[k] - prima[k], 2) if ora[k] is not None and prima[k] is not None else None
        cambio = dict(quando=adesso, da=prima["quando"], cause=cause[-12:], altre=max(0, len(cause) - 12),
                      piano=delta("piano"), senza=delta("senza"), speso=delta("speso"), vista=vista)
        db.meta(c(), "spesa_cambio", json.dumps(cambio))
    db.meta(c(), "spesa_ultima", json.dumps(ora)); c().commit()
    return cambio if cambio and cambio.get("vista") == vista else None


@app.route("/spesa")
def spesa_pagina():
    o = oggi()
    logica.scadenze(c(), o); c().commit()
    p = logica.piano_attuale(c(), o)
    dal, al, filtri, troppo = vista_spesa(o)
    r = spesa.calcola(c(), o, dal, al, p, filtri)
    # un mese toccato: le barre si allargano sui suoi giorni; senza, tutto il periodo
    mese = data_param("mese")
    zoom = bool(mese and any(m["mese"] == mese.replace(day=1) for m in r["mesi"]))
    if zoom:
        mese = mese.replace(day=1)
    else:
        mese = next((m["mese"] for m in r["mesi"] if m["corrente"]), r["mesi"][0]["mese"] if r["mesi"] else None)
    scen = filtri["scenario"]
    if r["mesi"]:
        da, a = (max(mese, r["dal"]), min(spesa.fine_mese(mese), r["al"])) if zoom else (r["mesi"][0]["mese"] if filtri["vista"] != "previsto" else max(r["dal"], r["mesi"][0]["mese"]), r["al"])
        da = max(da, r["dal"])
        if filtri["vista"] == "speso":
            a = min(a, o)
        elif filtri["vista"] == "previsto" and not zoom:
            da = max(da, o)
        lin = spesa.linea(r, scen, da, a)
    else:
        lin = spesa.linea(r, scen, o, o - dt.timedelta(days=1))
    giorni = spesa.giorni_del_mese(c(), o, mese, r, p, scen) if mese else []
    servizi = c().execute("SELECT * FROM servizi ORDER BY seguito DESC, ordine, nome").fetchall()
    return render_template("spesa.html", r=r, p=p, filtri=filtri, troppo=troppo, servizi=servizi, mese=mese, giorni=giorni,
                           lin=lin, zoom=zoom, scen=scen,
                           cambio=cambio_spesa(r, filtri["chiave"]), da_confermare=spesa.da_confermare(c()), STATI=spesa.STATI,
                           MESI=spesa.MESI, ultimo_giro=db.meta(c(), "ultimo_giro"), adesso=dt.datetime.now(),
                           parametri=request.query_string.decode())


@app.route("/spesa/addebito/<int:aid>", methods=["POST"])
def spesa_addebito(aid):
    """Risposta a «L'hai fatto?»: «pagato» lo conferma; «annullato» lo toglie dai
    conti e porta ad Abbonamenti, da correggere (era disdetto o in pausa)."""
    a = c().execute("SELECT * FROM addebiti WHERE id=? AND evitabile IS NOT NULL", (aid,)).fetchone()
    esito = request.form.get("esito")
    if not a or esito not in ("pagato", "annullato"):
        abort(400)
    c().execute("UPDATE addebiti SET esito=? WHERE id=?", (esito, aid))
    nome = c().execute("SELECT nome FROM servizi WHERE id=?", (a["servizio_id"],)).fetchone()[0]
    spesa.causa(c(), f"{nome}: addebito del {logica.gm(a['giorno'])} " + ("confermato" if esito == "pagato" else "tolto, non c'è stato"))
    c().commit()
    log(f"addebito {aid}: {esito} da {g.tok['sub']}")
    if esito == "annullato":
        return redirect(url_for("abbonamenti", correggi=a["servizio_id"]) + f"#s{a['servizio_id']}")
    return torna_a(url_for("spesa_pagina"))


def promemoria_dal_modulo():
    """[(giorni, calendario, ntfy)] dalle righe del modulo: giorni_N, cal_N, ntfy_N,
    togli_N; una riga nuova con giorni_nuovo. Giorni ripetuti: vale l'ultima."""
    righe = {}
    chiavi = [k[len("giorni_"):] for k in request.form if k.startswith("giorni_")]
    for k in chiavi:
        v = request.form.get(f"giorni_{k}", "").strip()
        if not v or request.form.get(f"togli_{k}"):
            continue
        if not v.isdigit() or not 0 <= int(v) <= spesa.GIORNI_PROMEMORIA_MAX:
            abort(400)
        righe[int(v)] = (int(v), bool(request.form.get(f"cal_{k}")), bool(request.form.get(f"ntfy_{k}")))
    return sorted(righe.values(), reverse=True)


@app.route("/impostazioni/promemoria", methods=["POST"])
def promemoria_salva():
    if request.form.get("predefiniti"):
        c().execute("DELETE FROM meta WHERE chiave='promemoria'")
    else:
        db.meta(c(), "promemoria", json.dumps(promemoria_dal_modulo()))
    c().commit()
    log(f"promemoria generali da {g.tok['sub']}")
    aggiorna_calendario()
    return redirect(url_for("impostazioni") + "#promemoria")


@app.route("/abbonamenti/<int:sid>/promemoria", methods=["POST"])
def promemoria_servizio(sid):
    if not c().execute("SELECT 1 FROM servizi WHERE id=?", (sid,)).fetchone():
        abort(404)
    v = None if request.form.get("come_generali") else json.dumps(promemoria_dal_modulo())
    c().execute("UPDATE servizi SET promemoria=? WHERE id=?", (v, sid)); c().commit()
    log(f"promemoria del servizio {sid} da {g.tok['sub']}")
    aggiorna_calendario()
    return redirect(url_for("abbonamenti") + f"#s{sid}")


def aggiorna_calendario():
    try:
        calendario.aggiorna(c(), oggi())         # gli allarmi nuovi subito sul calendario
    except Exception as e:
        log(f"calendario: {e}")                  # l'esito e' in meta e si vede in /piano


# --- importazione da JustWatch ------------------------------------------------
@app.route("/come-funziona")
def come_funziona():
    return render_template("come_funziona.html", L=logica, ore_mese=int(db.meta(c(), "ore_mese") or logica.ORE_MESE))


RIGA_ANNO = re.compile(r"^(.*?)[\s,;(\[-]*((?:19|20)\d\d)[)\]]?\s*$")

@app.route("/importa", methods=["GET", "POST"])
def importa():
    liste = c().execute("SELECT * FROM liste ORDER BY ordine, nome").fetchall()
    if request.method == "GET":
        return render_template("importa.html", liste=liste, proposte=None)
    if request.form.get("azione") == "conferma":
        lid = request.form.get("lista", type=int)
        if not c().execute("SELECT 1 FROM liste WHERE id=?", (lid,)).fetchone():
            abort(400)
        n = 0
        for v in request.form.getlist("scelta"):
            m = re.fullmatch(r"(movie|tv):(\d+)", v)
            if not m:
                continue
            tipo, tmdb_id = m.group(1), int(m.group(2))
            if not c().execute("SELECT 1 FROM titoli WHERE id=?", (v,)).fetchone():
                continue
            mio(v, crea=True)
            c().execute("INSERT OR IGNORE INTO lista_titoli VALUES (?,?,?)", (lid, v, oggi().isoformat()))
            if request.form.get("visti") == "1":
                # film: visto; serie: viste le stagioni uscite finora, le prossime restano da vedere
                campo = "visto=1" if tipo == "movie" else "viste_fino=?"
                c().execute(f"UPDATE miei SET {campo} WHERE titolo_id=?",
                            (v,) if tipo == "movie" else (oggi().isoformat(), v))
            n += 1
        c().commit()
        logica.sincronizza_da_vedere(c(), oggi()); c().commit()
        log(f"importati {n} titoli nella lista {lid}")
        return redirect(url_for("lista", chi=lid))
    # primo passo: una proposta per riga, da confermare
    if not api():
        abort(503)
    righe = [r.strip(" \t•-*") for r in request.form.get("testo", "").splitlines()]
    righe = [r for r in righe if r][:150]
    proposte = []
    for r in righe:
        m = RIGA_ANNO.match(r)
        testo, anno = (m.group(1).strip(), int(m.group(2))) if m and m.group(1).strip() else (r, None)
        try:
            cand = api().cerca(testo, anno)[:4]
        except tmdb.ErroreTMDB:
            cand = []
        cand = [c().execute("SELECT * FROM titoli WHERE id=?", (logica.salva_base(c(), x["media_type"], x),)).fetchone()
                for x in cand]
        proposte.append(dict(riga=r, cand=cand))
    c().commit()
    return render_template("importa.html", liste=liste, proposte=proposte,
                           lista=request.form.get("lista", type=int), visti=request.form.get("visti") == "1")


if __name__ == "__main__":
    import signal
    from waitress import serve
    # in un container Python e' il processo 1, che ignora SIGTERM se nessuno lo
    # gestisce: «docker stop» aspetterebbe 10 secondi e poi ucciderebbe
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    db.apri().close()
    if "--pianificatore" in sys.argv:         # Docker: giro, recupero e copia senza systemd (pianificatore.py)
        import pianificatore
        pianificatore.avvia(log)
    if not config.solo_https():
        log("ATTENZIONE: PALINSESTO_HTTP=1, token anche senza HTTPS: solo in una rete di cui ti fidi")
    log(f"Palinsesto in ascolto su 0.0.0.0:{PORTA}" + (" (PROVA)" if PROVA else ""))
    serve(app, host="0.0.0.0", port=PORTA, threads=4, ident=None,
          max_request_body_size=app.config["MAX_CONTENT_LENGTH"] + 1)   # waitress riceve tutto il corpo prima di Flask
