"""Il piano sul calendario di Nextcloud, via CalDAV.

Il calendario e' DELL'UTENTE (un calendario chiamato «Palinsesto»), che lo
condivide con permesso di modifica a un utente Nextcloud dedicato, per esempio
`palinsesto` (per revocare: togliere la condivisione o disattivare l'utente).
Palinsesto non crea calendari suoi: se la condivisione sparisce, l'errore
compare in /piano. Credenziali in ~/.config/palinsesto/caldav.json
{url, utente, password}, da scrivere senza farle comparire a schermo.

Gli eventi hanno UID stabili (`palinsesto-<uid>`): quando il piano cambia, lo
stesso promemoria si sposta; quando non serve piu', si cancella. Si tocca solo
cio' che inizia con «palinsesto-»: il resto del calendario non e' nostro.
"""
import datetime as dt, hashlib, json, re, urllib.parse

import requests

import config, db
from tmdb import CONF

FILE = CONF / "caldav.json"
NOME = "palinsesto"          # il calendario condiviso si riconosce dal nome che comincia cosi'
PAGINA = config.pagina() + "/piano"
DOMINIO = urllib.parse.urlsplit(config.pagina()).hostname or "palinsesto.local"   # per gli UID degli eventi


def conf():
    try:
        return json.loads(FILE.read_text())
    except FileNotFoundError:
        return None


def testo_ics(x):
    return x.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def scatto(giorni):
    """Allarme `giorni` prima dell'evento, alle 9, contato dall'inizio del giorno
    (mezzanotte): 0 = PT9H, 1 = -PT15H, 2 = -P1DT15H."""
    if not giorni:
        return "PT9H"
    return "-PT15H" if giorni == 1 else f"-P{giorni - 1}DT15H"


def ics(e):
    """Un evento di un giorno intero; `avviso` = giorni prima, alle 9. Con `avvisi`
    (le scadenze, dalle Impostazioni) un allarme per ciascuno; lista vuota = nessuno."""
    g = e["giorno"]
    righe = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Palinsesto//IT", "BEGIN:VEVENT",
             f"UID:palinsesto-{e['uid']}@{DOMINIO}",
             f"DTSTART;VALUE=DATE:{g:%Y%m%d}", f"DTEND;VALUE=DATE:{g + dt.timedelta(days=1):%Y%m%d}",
             f"SUMMARY:{testo_ics(e['titolo'])}", f"DESCRIPTION:{testo_ics(e['testo'] + chr(10) + PAGINA)}",
             f"URL:{PAGINA}", "TRANSP:TRANSPARENT",
             *[r for g in e.get("avvisi", [e["avviso"]]) for r in
               ("BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{testo_ics(e['titolo'])}", f"TRIGGER:{scatto(g)}", "END:VALARM")],
             "END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(righe) + "\r\n"


class Calendario:
    def __init__(self, cf, timeout=20):
        self.s = requests.Session()
        self.s.auth = (cf["utente"], cf["password"])
        self.utente = cf["utente"]
        self.radice = cf["url"].rstrip("/")
        self.casa = f"{self.radice}/calendars/{cf['utente']}/"
        self.base = None
        self.timeout = timeout

    def _r(self, metodo, url, atteso, **kw):
        r = self.s.request(metodo, url, timeout=self.timeout, **kw)
        if r.status_code not in atteso:
            raise RuntimeError(f"CalDAV {metodo} -> HTTP {r.status_code}")
        return r

    def assicura(self):
        """Trova il calendario condiviso: di un ALTRO utente, nome che comincia per
        «Palinsesto», scrivibile. Deve essercene esattamente uno."""
        corpo = ('<?xml version="1.0"?><d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
                 '<d:prop><d:displayname/><oc:owner-principal/><d:current-user-privilege-set/></d:prop></d:propfind>')
        r = self._r("PROPFIND", self.casa, (207,), data=corpo.encode(), headers={"Depth": "1"})
        buoni = []
        for blocco in r.text.split("<d:response>")[1:]:
            href = re.search(r"<d:href>([^<]+)</d:href>", blocco)
            nome = re.search(r"<d:displayname>([^<]*)</d:displayname>", blocco)
            chi = re.search(r"owner-principal>([^<]*)<", blocco)
            if href and nome and chi and not chi.group(1).endswith("/" + self.utente) \
                    and nome.group(1).lower().startswith(NOME) and "<d:write/>" in blocco:
                buoni.append(href.group(1))
        if len(buoni) != 1:
            raise RuntimeError("calendario condiviso «Palinsesto» " + ("non trovato: va condiviso con l'utente palinsesto, "
                               "con «può modificare»" if not buoni else f"ambiguo ({len(buoni)} trovati)"))
        self.base = self.radice.split("/remote.php")[0] + buoni[0]
        return self.base

    def elenco(self):
        r = self._r("PROPFIND", self.base, (207,), headers={"Depth": "1"},
                    data=b'<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:getetag/></d:prop></d:propfind>')
        return {h.rsplit("/", 1)[1] for h in re.findall(r"<d:href>([^<]+\.ics)</d:href>", r.text)}

    def metti(self, nome, testo):
        self._r("PUT", self.base + nome, (201, 204), data=testo.encode(),
                headers={"Content-Type": "text/calendar; charset=utf-8"})

    def prendi(self, nome):
        return self._r("GET", self.base + nome, (200,)).text

    def togli(self, nome):
        """False se Nextcloud rifiuta (403): cancellando sposta l'evento nel cestino
        come «<nome>-deleted.ics», e se ce n'e' gia' uno (stesso nome cancellato,
        ricreato e ricancellato entro i 30 giorni del cestino) non puo'. Il cestino
        e' del proprietario del calendario: da qui non si svuota."""
        return self._r("DELETE", self.base + nome, (204, 403, 404)).status_code != 403


def annullato(testo):
    """Lo stesso evento, annullato e senza allarme: al posto di un evento che non si
    riesce a cancellare, cosi' non suona un promemoria che non vale piu'."""
    testo = re.sub(r"BEGIN:VALARM\r?\n.*?END:VALARM\r?\n", "", testo, flags=re.S)
    testo = re.sub(r"^(STATUS|TRANSP):.*\r?\n", "", testo, flags=re.M)
    testo = re.sub(r"^SUMMARY:", "SUMMARY:Annullato: ", testo, count=1, flags=re.M)
    return re.sub(r"^END:VEVENT", "STATUS:CANCELLED\r\nTRANSP:TRANSPARENT\r\nEND:VEVENT", testo, count=1, flags=re.M)


def sincronizza(c, eventi, cal=None):
    """Porta il calendario a coincidere con `eventi`. Scrive solo cio' che e'
    cambiato (impronta in meta, senza DTSTAMP che cambia sempre). Ritorna
    (scritti, tolti). Registra l'esito in meta «calendario_esito»."""
    cf = conf()
    if cal is None:
        if not cf:
            return None
        cal = Calendario(cf)
    try:
        cal.assicura()
        voluti = {f"palinsesto-{e['uid']}.ics": ics(e) for e in eventi}
        ci_sono = cal.elenco()
        scritti = tolti = 0
        for nome, testo in voluti.items():
            h = hashlib.sha256(testo.encode()).hexdigest()[:16]
            if nome not in ci_sono or db.meta(c, "cal:" + nome) != h:
                cal.metti(nome, testo.replace("BEGIN:VEVENT\r\n", f"BEGIN:VEVENT\r\nDTSTAMP:{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}\r\n"))
                db.meta(c, "cal:" + nome, h); scritti += 1
        annullati = 0
        for nome in sorted(ci_sono):
            if nome.startswith("palinsesto-") and nome not in voluti:
                if cal.togli(nome):
                    c.execute("DELETE FROM meta WHERE chiave=?", ("cal:" + nome,)); tolti += 1
                    continue
                # non si cancella (cestino di Nextcloud): resta annullato e muto;
                # una volta sola, e si riprova a cancellarlo a ogni giro
                if db.meta(c, "cal:" + nome) != "annullato":
                    cal.metti(nome, annullato(cal.prendi(nome)))
                    db.meta(c, "cal:" + nome, "annullato")
                annullati += 1
        db.meta(c, "calendario_esito", json.dumps(dict(quando=dt.datetime.now().isoformat(timespec="seconds"),
                                                       ok=True, eventi=len(voluti), scritti=scritti, tolti=tolti,
                                                       annullati=annullati)))
        c.commit()
        return scritti, tolti
    except (requests.RequestException, RuntimeError) as e:
        c.rollback()
        db.meta(c, "calendario_esito", json.dumps(dict(quando=dt.datetime.now().isoformat(timespec="seconds"),
                                                       ok=False, errore=str(e)[:200])))
        c.commit()
        raise


def aggiorna(c, oggi=None):
    """Ricalcola il piano come la pagina e sincronizza. None se non configurato."""
    import logica
    oggi = oggi or dt.date.today()
    import spesa
    p = logica.piano_attuale(c, oggi)
    return sincronizza(c, spesa.con_avvisi(c, logica.promemoria(c, oggi, p)))


if __name__ == "__main__":
    # a mano, da terminale: sincronizza adesso
    print("calendario:", aggiorna(db.apri()))
