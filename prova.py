#!/usr/bin/env python3
"""Collaudo della logica di Palinsesto SENZA TMDB e senza ntfy: un finto TMDB
con dati che cambio a mano, notte dopo notte, provocando ogni evento invece di
aspettarlo. Database in una cartella temporanea.

    python3 prova.py        # stampa ogni caso ed esce con 1 al primo che non torna
"""
import copy, datetime as dt, os, pathlib, sys, tempfile

os.environ["PALINSESTO_DATI"] = tempfile.mkdtemp(prefix="palinsesto-prova-")
os.environ["PALINSESTO_CONF"] = tempfile.mkdtemp(prefix="palinsesto-prova-conf-")   # mai la configurazione vera
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import db, logica, aggiorna

D = dt.date(2026, 10, 1)
NETFLIX, NETFLIX_ADS, DISNEY, NOLEGGIO = 8, 1796, 337, 35


def prov(*ids, offerta="flatrate"):
    return {offerta: [{"provider_id": i, "provider_name": f"P{i}", "logo_path": f"/l{i}.png"} for i in ids]}


class Finto:
    chiamate = 0

    def __init__(self):
        self.schede = {
            ("tv", 1): {"id": 1, "name": "Serie Uno", "status": "Returning Series", "overview": "trama",
                        "first_air_date": "2020-01-01", "genres": [{"id": 10765, "name": "Sci-Fi & Fantasy"}], "episode_run_time": [50],
                        "seasons": [{"season_number": 0, "name": "Speciali", "air_date": "2020-01-01", "episode_count": 2},
                                    {"season_number": 1, "air_date": "2020-01-01", "episode_count": 8},
                                    {"season_number": 2, "air_date": "2022-01-01", "episode_count": 8}],
                        "watch/providers": {"results": {"IT": prov(NETFLIX)}}},
            ("movie", 2): {"id": 2, "title": "Film Due", "overview": "trama", "release_date": "2025-05-01",
                           "genres": [], "runtime": 120,
                           "watch/providers": {"results": {"IT": prov(NOLEGGIO, offerta="rent")}}},
        }
        self.episodi = {}          # (id, stagione) -> [date]
        self.catalogo = {NETFLIX: [], DISNEY: []}

    def provider(self, tipo):
        return [{"provider_id": i, "provider_name": n, "logo_path": "/x.png", "display_priority": 1}
                for i, n in [(NETFLIX, "Netflix"), (NETFLIX_ADS, "Netflix basic with Ads"), (DISNEY, "Disney Plus"),
                             (119, "Amazon Prime Video"), (39, "Now TV"), (350, "Apple TV Plus"),
                             (531, "Paramount Plus"), (NOLEGGIO, "Rakuten TV")]]

    def scheda(self, tipo, n):
        return copy.deepcopy(self.schede.get((tipo, n)))

    def stagione(self, n, s):
        return {"episodes": [{"air_date": d, "episode_number": i + 1, "name": f"Ep {i + 1}"}
                             for i, d in enumerate(self.episodi.get((n, s), []))]}

    def consigliati(self, tipo, n):
        buono = dict(vote_count=500, vote_average=7.5)
        if (tipo, n) == ("tv", 1):
            return [dict(id=50, name="Consigliata Netflix", media_type="tv", **buono), dict(id=51, name="Senza servizio", media_type="tv", **buono),
                    dict(id=52, name="Voto basso", media_type="tv", vote_count=500, vote_average=4.0), dict(id=2, title="Film Due", media_type="movie", **buono),
                    dict(id=53, name="Nascosta", media_type="tv", **buono),
                    dict(id=60, name="Torna con la 2", media_type="tv", vote_count=3, vote_average=8.0)]   # pochi voti: non consigliata, ma somiglia
        if (tipo, n) == ("tv", 53):          # il nascosto insegna in negativo
            return [dict(id=62, name="Originale nuova", media_type="tv", **buono)]
        return [dict(id=50, name="Consigliata Netflix", media_type="tv", **buono)]   # TMDB dice sempre il tipo

    def provider_di(self, tipo, n):
        return {50: prov(NETFLIX), 53: prov(NETFLIX), 52: prov(NETFLIX)}.get(n, {})

    oggi_finto = None       # la data del giro, per gli arrivi

    def get(self, percorso, **p):
        o = self.oggi_finto
        piu = lambda n: (o + dt.timedelta(days=n)).isoformat()
        if percorso == "/discover/tv" and "with_watch_providers" in p:
            netflix = "8" in p["with_watch_providers"].split("|")
            return {"results": [dict(id=60, name="Torna con la 2", genre_ids=[10765]), dict(id=61, name="Settimanale"),
                                dict(id=63, name="Troppo lontana")] if netflix else []}
        if percorso == "/discover/tv" and "with_networks" in p:
            return {"results": [dict(id=62, name="Originale nuova", first_air_date=piu(20), genre_ids=[80])] if p["with_networks"] == 213 else []}
        prossimi = {60: dict(air_date=piu(10), season_number=2, episode_number=1),
                    61: dict(air_date=piu(3), season_number=4, episode_number=5),
                    63: dict(air_date=piu(90), season_number=1, episode_number=1)}
        if percorso.startswith("/tv/"):
            n = int(percorso.split("/")[2])
            return {"next_episode_to_air": prossimi.get(n), "genres": [{"id": 80}] if n == 53 else []}
        return None

    def scopri(self, tipo, ids, pagina, dal):
        r = [x for i in ids for x in self.catalogo.get(i, []) if (x.get("title") and tipo == "movie") or (x.get("name") and tipo == "tv")]
        return {"results": r if pagina == 1 else [], "total_pages": 1}


ERRORI = []

def atteso(nome, eventi, *frammenti, esatti=True):
    ok = all(any(f in e for e in eventi) for f in frammenti) and (not esatti or len(eventi) == len(frammenti))
    print(("ok   " if ok else "NO   ") + nome + ("" if ok else f"\n     attesi {frammenti}\n     avuti  {eventi}"))
    if not ok:
        ERRORI.append(nome)


def notte(c, api, oggi):
    nuovi = logica.scadenze(c, oggi)
    for (tid,) in c.execute("SELECT titolo_id FROM miei").fetchall():
        tipo, n = tid.split(":")
        nuovi += logica.salva_scheda(c, api, tipo, int(n), oggi)[1]
    c.commit()
    return nuovi


c = db.apri()
api = Finto()
aggiorna.aggiorna_provider(c, api, D)
serv = {r["nome"]: r["id"] for r in c.execute("SELECT * FROM servizi")}
mappa = {r["id"]: r["servizio_id"] for r in c.execute("SELECT * FROM provider")}
atteso("Netflix con pubblicità mappato su Netflix", ["x"] if mappa[NETFLIX_ADS] == serv["Netflix"] else [], "x")
atteso("Rakuten non mappato", ["x"] if mappa[NOLEGGIO] is None else [], "x")

for tid in ("tv:1", "movie:2"):
    c.execute("INSERT INTO titoli (id, tipo, tmdb_id) VALUES (?,?,?)", (tid, *tid.split(":")[:1], int(tid.split(":")[1])))
    c.execute("INSERT INTO miei (titolo_id, aggiunto) VALUES (?,?)", (tid, D.isoformat()))
c.commit()

atteso("prima notte = base, nessun evento", notte(c, api, D))
atteso("seconda notte senza cambiamenti", notte(c, api, D + dt.timedelta(1)))

# arrivo del film su Disney+ (abbonamento) -> evento; il noleggio non conta
api.schede[("movie", 2)]["watch/providers"]["results"]["IT"] = {**prov(DISNEY), **prov(NOLEGGIO, offerta="rent")}
atteso("arrivo su Disney+", notte(c, api, D + dt.timedelta(2)), "«Film Due» è arrivato su Disney+")
atteso("lo stesso arrivo non si ripete", notte(c, api, D + dt.timedelta(3)))

# variante Netflix con pubblicita' in piu': stesso servizio, nessun evento
api.schede[("tv", 1)]["watch/providers"]["results"]["IT"] = {**prov(NETFLIX), **prov(NETFLIX_ADS, offerta="ads")}
atteso("variante dello stesso servizio: niente", notte(c, api, D + dt.timedelta(4)))

# la serie sparisce da Netflix: una notte di assenza non basta, due si'
api.schede[("tv", 1)]["watch/providers"]["results"]["IT"] = {}
atteso("una notte di assenza: niente (sfarfallio)", notte(c, api, D + dt.timedelta(5)))
e = notte(c, api, D + dt.timedelta(6))
atteso("seconda notte di assenza: partenza", e, "«Serie Uno» non è più su Netflix")
# riapertura della stessa scheda nello stesso giorno: l'assenza non conta doppio
api.schede[("tv", 1)]["watch/providers"]["results"]["IT"] = prov(NETFLIX)
atteso("torna su Netflix", notte(c, api, D + dt.timedelta(7)), "«Serie Uno» è arrivato su Netflix")
api.schede[("tv", 1)]["watch/providers"]["results"]["IT"] = {}
oggi = D + dt.timedelta(8)
atteso("assenza contata una volta al giorno (1)", notte(c, api, oggi))
atteso("assenza contata una volta al giorno (2, stessa data)", notte(c, api, oggi))
api.schede[("tv", 1)]["watch/providers"]["results"]["IT"] = prov(NETFLIX)
atteso("presente di nuovo: niente, non era stata chiusa", notte(c, api, D + dt.timedelta(9)))

# stagione 3 annunciata con data, poi esce, poi si completa
d10 = D + dt.timedelta(10)
api.schede[("tv", 1)]["seasons"].append({"season_number": 3, "air_date": (d10 + dt.timedelta(5)).isoformat(), "episode_count": 3})
api.episodi[(1, 3)] = [(d10 + dt.timedelta(5 + 7 * i)).isoformat() for i in range(3)]
api.schede[("tv", 1)]["next_episode_to_air"] = {"air_date": (d10 + dt.timedelta(5)).isoformat(), "season_number": 3, "episode_number": 1}
atteso("stagione annunciata", notte(c, api, d10), "stagione 3 annunciata, dal")
x = logica.consigli(c, d10)
nf = next(v for v in x if v["s"]["nome"] == "Netflix")
atteso("consiglio Netflix: stagioni 1-2 da vedere", [nf["verdetto"]], "attiva")
c.execute("UPDATE miei SET viste_fino=? WHERE titolo_id='tv:1'", (d10.isoformat(),)); c.commit()
nf = next(v for v in logica.consigli(c, d10) if v["s"]["nome"] == "Netflix")
atteso("«viste fino a oggi» (import): aspetta la 3, non è vista", [nf["verdetto"] + " " + nf["testo"]], "aspetta")
riga = c.execute("SELECT * FROM miei WHERE titolo_id='tv:1'").fetchone()
atteso("«viste fino a oggi» copre solo le uscite",
       [str(sorted(n for n, r in db.riepilogo(c, "tv:1", riga, d10.isoformat()).items() if r["vista"]))], "[1, 2]")
c.execute("UPDATE miei SET viste_fino=NULL, stagioni_viste='1,2' WHERE titolo_id='tv:1'"); c.commit()
nf = next(v for v in logica.consigli(c, d10) if v["s"]["nome"] == "Netflix")
atteso("viste 1-2: aspetta la 3", [nf["verdetto"] + " " + nf["testo"]], "aspetta")
atteso("il giorno dell'uscita", notte(c, api, d10 + dt.timedelta(5)), "è iniziata la stagione 3 — su Netflix")
nf = next(v for v in logica.consigli(c, d10 + dt.timedelta(6), azioni=[]) if v["s"]["nome"] == "Netflix")
atteso("stagione in corso: aspetta la fine, non «attiva»", [nf["verdetto"] + " " + nf["testo"]],
       f"aspetta Aspetta fino al {(d10 + dt.timedelta(19)).strftime('%d/%m/%Y')}")
# ...ma se il piano dice qualcosa comanda lui
az = {a["s"]["id"]: a for a in logica.piano_attuale(c, d10 + dt.timedelta(6))["azioni"]}
nf = next(v for v in logica.consigli(c, d10 + dt.timedelta(6)) if v["s"]["nome"] == "Netflix")
atteso("...con il piano: stesso testo dell'azione del piano", [str(nf["testo"] == az[nf["s"]["id"]]["testo"]), str(nf["dal_piano"])], "True", "True")
finta = [dict(s=nf["s"], tipo="pausa", testo="Mettilo in pausa prima del 20 ott")]
nf = next(v for v in logica.consigli(c, d10 + dt.timedelta(6), azioni=finta) if v["s"]["nome"] == "Netflix")
atteso("...piano «pausa»: verdetto «Metti in pausa»", [nf["verdetto"] + " " + nf["testo"]], "pausa Mettilo in pausa prima del 20 ott")
atteso("salto di più notti: completa arriva lo stesso", notte(c, api, d10 + dt.timedelta(25)), "stagione 3 completa")
d35 = d10 + dt.timedelta(25)
nf = next(v for v in logica.consigli(c, d35) if v["s"]["nome"] == "Netflix")
atteso("stagione completa: attiva", [nf["verdetto"]], "attiva")
atteso("episodi della stagione 3 salvati", [str(c.execute("SELECT COUNT(*) FROM episodi WHERE titolo_id='tv:1' AND stagione=3").fetchone()[0])], "3")
dv = logica.da_vedere(c, d35)["tv:1"]
atteso("3 episodi da vedere", [str(dv["episodi"])], "3")
# un episodio visto: ne restano 2, il verdetto non cambia
c.execute("INSERT INTO visti_ep VALUES ('tv:1', 3, 1, ?, 'mano')", (d35.isoformat(),)); c.commit()
atteso("visto l'episodio 1: 2 da vedere", [str(logica.da_vedere(c, d35)["tv:1"]["episodi"])], "2")
# stagione 3 spuntata intera, poi tolgo solo l'episodio 2: restano visti 1 e 3, e le stagioni 1-2
c.execute("UPDATE miei SET stagioni_viste='1,2,3' WHERE titolo_id='tv:1'"); c.commit()
atteso("stagione intera spuntata: niente da vedere", [str("tv:1" in logica.da_vedere(c, d35))], "False")
riga = c.execute("SELECT * FROM miei WHERE titolo_id='tv:1'").fetchone()
db.materializza(c, "tv:1", riga, d35.isoformat())
c.execute("DELETE FROM visti_ep WHERE titolo_id='tv:1' AND stagione=3 AND numero=2"); c.commit()
riga = c.execute("SELECT * FROM miei WHERE titolo_id='tv:1'").fetchone()
r = db.riepilogo(c, "tv:1", riga, d35.isoformat())
atteso("togliere l'ep. 2 lascia 1 e 3, e le stagioni 1-2", [f"{sorted(r[3]['numeri_visti'])} {r[1]['vista']} {r[2]['vista']}"], "[1, 3] True True")
atteso("...e l'episodio 2 torna da vedere", [str(logica.da_vedere(c, d35)["tv:1"]["episodi"])], "1")
c.execute("UPDATE miei SET stagioni_viste='1,2', viste_fino=NULL WHERE titolo_id='tv:1'")
c.execute("DELETE FROM visti_ep WHERE titolo_id='tv:1'"); c.commit()

# stagione 3 uscita (date americane) ma «non ancora in Italia»: fuori finche' non arriva
dvi = lambda d: logica.da_vedere(c, d).get("tv:1") or {}
atteso("prima del segno: stagione 3 pronta", [str(dvi(d35).get("pronte"))], "[3]")
c.execute("INSERT INTO stagioni_italia VALUES ('tv:1', 3, NULL)"); c.commit()
x = dvi(d35)
atteso("segnata senza data: non pronta, fuori dall'Italia", [f"{x.get('pronte')} {x.get('fuori_italia')}"], "[] [3]")
pezzi, esclusi = logica.lavori(c, d35)
atteso("...nel piano tra gli esclusi, col perché",
       [str([v["perche"] for v in esclusi if v["t"]["id"] == "tv:1"]), str([v for v in pezzi if v["t"]["id"] == "tv:1"])],
       "['non ancora in Italia, arrivo non annunciato']", "[]")
arrivo = d35 + dt.timedelta(45)     # dopo la fine stimata della 3 (4/12): vince l'arrivo
c.execute("UPDATE stagioni_italia SET dal=? WHERE titolo_id='tv:1' AND numero=3", (arrivo.isoformat(),)); c.commit()
atteso("con la data: in arrivo quel giorno", [str(dvi(d35).get("in_arrivo"))], f"[(3, {arrivo!r})]")
pezzi, _ = logica.lavori(c, d35)
atteso("...nel piano pronta dal giorno d'arrivo, non dalla fine americana",
       [str([v["pronto"] for v in pezzi if v["t"]["id"] == "tv:1"])], f"[{arrivo!r}]")
atteso("arrivata la data: torna pronta da sola", [str(dvi(arrivo).get("pronte"))], "[3]")
atteso("non_in_italia: il segno con data passata non conta",
       [str(db.non_in_italia(c, "tv:1", arrivo.isoformat())), str(db.non_in_italia(c, "tv:1", d35.isoformat()))],
       "{}", f"{{3: '{arrivo.isoformat()}'}}")
c.execute("DELETE FROM stagioni_italia"); c.commit()

# fine serie
api.schede[("tv", 1)]["status"] = "Ended"
atteso("serie conclusa", notte(c, api, d10 + dt.timedelta(26)), "serie conclusa")

# avvisi spenti: l'evento c'e' ma non si notifica
c.execute("UPDATE miei SET avvisi=0 WHERE titolo_id='movie:2'"); c.commit()
api.schede[("movie", 2)]["watch/providers"]["results"]["IT"] = {**prov(DISNEY), **prov(NETFLIX)}
d40 = d10 + dt.timedelta(30)
atteso("arrivo con avvisi spenti: registrato", notte(c, api, d40), "«Film Due» è arrivato su Netflix")
r = c.execute("SELECT notificare FROM eventi WHERE chiave LIKE 'arrivo:movie:2:%' ORDER BY id DESC").fetchone()
atteso("...ma non da notificare", ["x"] if r["notificare"] == 0 else [], "x")

# abbonamenti: rinnovo passato che avanza, avviso a 3 giorni, cronologia
c.execute("UPDATE servizi SET stato='attivo', rinnovo=?, ciclo='mese', prezzo=13.99 WHERE nome='Netflix'",
          ((d40 - dt.timedelta(days=40)).isoformat(),))
c.commit()
e = logica.scadenze(c, d40)
nuovo = c.execute("SELECT rinnovo FROM servizi WHERE nome='Netflix'").fetchone()[0]
atteso("rinnovo passato avanzato al futuro", [nuovo] if nuovo >= d40.isoformat() else [], nuovo)
c.execute("UPDATE servizi SET rinnovo=? WHERE nome='Netflix'", ((d40 + dt.timedelta(2)).isoformat(),)); c.commit()
atteso("rinnovo fra 2 giorni", logica.scadenze(c, d40), "Netflix: rinnovo il", )
atteso("...una volta sola", logica.scadenze(c, d40 + dt.timedelta(1)))
c.execute("UPDATE servizi SET stato='disdetto', fine=?, conserva_mesi=10 WHERE nome='Disney+'",
          ((d40 - dt.timedelta(days=290)).isoformat(),)); c.commit()
atteso("cronologia a rischio (10 mesi - 30 giorni)", logica.scadenze(c, d40), "Disney+: dal")
atteso("31 marzo + 1 mese = 30 aprile", [str(logica.piu_mesi(dt.date(2026, 3, 31), 1))], "2026-04-30")

# catalogo: prima notte base, poi solo i nuovi
api.catalogo[NETFLIX] = [{"id": 10, "title": "Vecchio"}]
aggiorna.aggiorna_catalogo(c, api, d40)
api.catalogo[NETFLIX] = [{"id": 10, "title": "Vecchio"}, {"id": 11, "name": "Nuova serie"}]
n = aggiorna.aggiorna_catalogo(c, api, d40 + dt.timedelta(1))
atteso("catalogo: base poi una novità", [f"{k}={v}" for k, v in n.items()], "Netflix=1")
api.catalogo[NETFLIX] = [{"id": 11, "name": "Nuova serie"}]
n = aggiorna.aggiorna_catalogo(c, api, d40 + dt.timedelta(2))
api.catalogo[NETFLIX] = [{"id": 10, "title": "Vecchio"}]
n = aggiorna.aggiorna_catalogo(c, api, d40 + dt.timedelta(3))
atteso("catalogo: un titolo che rientra non è nuovo", [f"{k}={v}" for k, v in n.items()])

# «Da vedere» si tiene in ordine da sola
lid = int(db.meta(c, "lista_da_vedere"))
for tid in ("movie:2", "tv:1"):
    c.execute("INSERT OR IGNORE INTO lista_titoli VALUES (?,?,?)", (lid, tid, d40.isoformat()))
c.execute("UPDATE miei SET visto=0 WHERE titolo_id='movie:2'"); c.commit()
sync = lambda d: logica.sincronizza_da_vedere(c, d)
atteso("niente di finito: niente da togliere", sync(d40)[0])
c.execute("UPDATE miei SET visto=1 WHERE titolo_id='movie:2'")
atteso("film visto: esce da «Da vedere»", sync(d40)[0], "Film Due")
c.execute("UPDATE miei SET visto=0 WHERE titolo_id='movie:2'")
atteso("spunta tolta: rientra", sync(d40)[1], "Film Due")
c.execute("DELETE FROM lista_titoli WHERE lista_id=? AND titolo_id='movie:2'", (lid,))
atteso("tolto a mano: non rientra", sync(d40)[1])
c.execute("INSERT INTO lista_titoli VALUES (?,?,?)", (lid, "movie:2", d40.isoformat()))
atteso("serie con la stagione 3 da vedere: resta", sync(d40)[0])
c.execute("UPDATE miei SET stagioni_viste='1,2,3' WHERE titolo_id='tv:1'")
atteso("serie tutta vista: esce", sync(d40)[0], "Serie Uno")
c.commit()
d50 = d40 + dt.timedelta(10)
api.schede[("tv", 1)]["status"] = "Returning Series"
api.schede[("tv", 1)]["seasons"].append({"season_number": 4, "air_date": (d50 - dt.timedelta(3)).isoformat(), "episode_count": 1})
api.episodi[(1, 4)] = [(d50 - dt.timedelta(3)).isoformat()]
notte(c, api, d50)
atteso("stagione 4 uscita: la serie rientra da sola", sync(d50)[1], "Serie Uno")
c.commit()

# in arrivo sulle piattaforme
api.oggi_finto = d50
conta = aggiorna.aggiorna_in_arrivo(c, api, d50); c.commit()
arr = {r["titolo_id"]: (r["genere"], r["cosa"]) for r in c.execute("SELECT * FROM in_arrivo WHERE servizio_id=(SELECT id FROM servizi WHERE nome='Netflix')")}
atteso("arrivi Netflix: stagione nuova e serie nuova; l'episodio di una serie non mia no", [str(sorted(arr.items()))],
       "[('tv:60', ('stagione', 'Stagione 2')), ('tv:62', ('nuova serie', 'Nuova serie'))]")
atteso("...oltre 60 giorni esclusa, altri servizi vuoti", [f"{conta['Netflix']} {conta['Disney+']}"], "2 0")
c.execute("INSERT OR IGNORE INTO titoli (id, tipo, tmdb_id, titolo) VALUES ('tv:61','tv',61,'Settimanale')")
c.execute("INSERT INTO miei (titolo_id, aggiunto) VALUES ('tv:61', ?)", (d50.isoformat(),))
conta = aggiorna.aggiorna_in_arrivo(c, api, d50); c.commit()
atteso("se la serie è mia, anche il singolo episodio", [str(c.execute("SELECT cosa FROM in_arrivo WHERE titolo_id='tv:61'").fetchone()[0])], "S04E05")

# consigliati
c.execute("INSERT INTO titoli (id, tipo, tmdb_id, titolo) VALUES ('tv:53','tv',53,'Nascosta')")
c.execute("INSERT INTO nascosti VALUES ('tv:53', ?)", (d50.isoformat(),))
c.execute("UPDATE miei SET mi_piace=1 WHERE titolo_id='tv:1'"); c.commit()
n = logica.calcola_consigliati(c, api, d50); c.commit()
k = [(r["titolo"], r["motivo"]) for r in c.execute("SELECT t.titolo, k.motivo FROM consigliati k JOIN titoli t ON t.id=k.titolo_id")]
atteso("consigliati: solo quello su un mio servizio, col motivo", [f"{t} {m}" for t, m in k], "Consigliata Netflix per «Serie Uno» e altri")   # quanti «altri» dipende dai titoli dei casi precedenti
atteso("...niente miei, nascosti, voto basso o senza servizio", [str(n)], "1")

# gusti: 👍 e 👎 insegnano cosa proporre fra gli arrivi
atteso("i generi del nascosto si completano (salvato prima dei generi)", [str(logica.completa_generi(c, api)),
       c.execute("SELECT generi_id FROM titoli WHERE id='tv:53'").fetchone()[0]], "1", "80")
logica.calcola_consigliati(c, api, d50); c.commit()
som = {r[0]: r[1] for r in c.execute("SELECT titolo_id, punti FROM somiglianze")}
atteso("somiglianze: anche senza voti (serie nuove), e il nascosto in negativo",
       [f"{som.get('tv:60', 0) > 0} {som.get('tv:62', 0) < 0}"], "True True")
g = logica.gusti(c, d50)
atteso("gusti: Sci-Fi su (Serie Uno, mi piace), Crime giù (il nascosto)", [f"{g[10765] > 0} {g[80] < 0}"], "True True")
righe = c.execute("SELECT * FROM titoli WHERE id IN ('tv:60','tv:62')").fetchall()
it = logica.interesse(c, righe, g)
atteso("interesse: quella simile ai miei «potrebbe piacerti», col motivo", [f"{it['tv:60'][0] >= logica.INTERESSE_SI} {it['tv:60'][1]}"], "True come «Serie Uno»")
atteso("...quella simile al nascosto in basso", [str(it["tv:62"][0] <= logica.INTERESSE_NO)], "True")

# «non c'e' davvero»: Netflix ignorato per Serie Uno finche' TMDB lo elenca
netflix = c.execute("SELECT id FROM servizi WHERE nome='Netflix'").fetchone()[0]
api.schede[("tv", 1)]["watch/providers"]["results"]["IT"] = prov(NETFLIX, DISNEY)
notte(c, api, d50 + dt.timedelta(1))
c.execute("INSERT INTO correzioni VALUES ('tv:1', ?, ?)", (netflix, d50.isoformat())); c.commit()
atteso("correzione: Netflix non conta piu' per Serie Uno", [str(sorted(logica.servizi_disponibili(c, "tv:1").values()))], "['Disney+']")
atteso("...ma TMDB lo elenca ancora (grezzi)", [str(sorted(logica.servizi_disponibili(c, "tv:1", grezzi=True).values()))], "['Disney+', 'Netflix']")
notte(c, api, d50 + dt.timedelta(2))
atteso("...finche' TMDB lo dice, la correzione resta", [str(c.execute("SELECT COUNT(*) FROM correzioni").fetchone()[0])], "1")
api.schede[("tv", 1)]["watch/providers"]["results"]["IT"] = prov(DISNEY)
ev_via = notte(c, api, d50 + dt.timedelta(3)) + notte(c, api, d50 + dt.timedelta(4))
atteso("...TMDB smette di elencarlo: nessun «non e' piu' su Netflix» (per te non c'era)", [e for e in ev_via if "Netflix" in e])
atteso("...e la correzione si toglie da sola", [str(c.execute("SELECT COUNT(*) FROM correzioni").fetchone()[0])], "0")
api.schede[("tv", 1)]["watch/providers"]["results"]["IT"] = prov(NETFLIX, DISNEY)
atteso("...se poi arriva davvero, e' un arrivo vero", notte(c, api, d50 + dt.timedelta(5)), "«Serie Uno» è arrivato su Netflix", esatti=False)

# notifica: un solo messaggio, poi niente
aggiorna.notifica(c, {"Netflix": 1}, prova=True)
resto = c.execute("SELECT COUNT(*) FROM eventi WHERE notificare=1 AND notificato=0").fetchone()[0]
atteso("dopo la notifica non resta nulla da notificare", [str(resto)] if resto == 0 else [], "0")

# piano di rotazione: database a parte, scenario costruito a mano
pc = db.apri(pathlib.Path(os.environ["PALINSESTO_DATI"]) / "piano.db")
iso = lambda n: (D + dt.timedelta(n)).isoformat()
for sid, nome, stato, prezzo, ciclo, rinnovo in [(1, "Mensile", "attivo", 9.99, "mese", iso(20)), (2, "Spento", "mai", 5.99, "mese", None),
                                                 (3, "Annuale", "attivo", 50, "anno", iso(300)), (4, "Senza prezzo", "mai", None, "mese", None)]:
    pc.execute("INSERT INTO servizi (id, nome, stato, prezzo, ciclo, rinnovo) VALUES (?,?,?,?,?,?)", (sid, nome, stato, prezzo, ciclo, rinnovo))
    pc.execute("INSERT INTO provider (id, nome, servizio_id) VALUES (?,?,?)", (sid, nome, sid))

def serie(n, nome, dove, date, durata=50):
    tid = f"tv:{n}"
    pc.execute("INSERT INTO titoli (id, tipo, tmdb_id, titolo, dettagli) VALUES (?,?,?,?,1)", (tid, "tv", n, nome))
    pc.execute("INSERT INTO stagioni (titolo_id, numero, episodi, uscita) VALUES (?,1,?,?)", (tid, len(date), date[0]))
    for i, d in enumerate(date):
        pc.execute("INSERT INTO episodi VALUES (?,1,?,?,?,?)", (tid, i + 1, f"Ep {i + 1}", d, durata))
    pc.execute("INSERT INTO miei (titolo_id, aggiunto) VALUES (?,?)", (tid, iso(0)))
    for p in dove:
        pc.execute("INSERT INTO disponibilita (titolo_id, provider_id, offerta, dal) VALUES (?,?,'flatrate',?)", (tid, p, iso(-100)))

serie(101, "Sul mensile", [1], [iso(-60)] * 10)                        # 8,3 h, pronta
serie(102, "Sullo spento", [2], [iso(-60)] * 6)                        # 5 h, pronta
serie(103, "Sullo spento, finisce dopo", [2], [iso(-10 + 7 * i) for i in range(8)])   # completa a +39
serie(105, "Senza prezzo", [4], [iso(-30)] * 7)                        # nient'altro in arrivo
serie(106, "Da nessuna parte", [], [iso(-30)] * 3)
pc.execute("INSERT INTO titoli (id, tipo, tmdb_id, titolo, durata, dettagli) VALUES ('movie:104','movie',104,'Film ovunque',120,1)")
pc.execute("INSERT INTO miei (titolo_id, aggiunto) VALUES ('movie:104', ?)", (iso(0),))
for p in (2, 3):
    pc.execute("INSERT INTO disponibilita (titolo_id, provider_id, offerta, dal) VALUES ('movie:104',?,'flatrate',?)", (p, iso(-100)))
pc.commit()
pp = logica.piano(pc, D, ore_mese=25)
dove_in = lambda i: {x["s"]["nome"]: (x["azione"], sorted(y["t"]["titolo"] for y in x["titoli"])) for x in pp["periodi"][i]["voci"]}
az = {a["s"]["nome"]: (a["tipo"], a["testo"]) for a in pp["azioni"]}
p0, p1 = dove_in(0), dove_in(1)
atteso("piano: il gia' pagato si usa subito", [str(p0.get("Mensile"))], "('pagato', ['Sul mensile'])")
atteso("...il film va sull'annuale, non su quello da attivare", [str(p0.get("Annuale"))], "('pagato', ['Film ovunque'])")
atteso("...lo spento aspetta la serie che finisce dopo", [r["motivo"] for r in pp["periodi"][0]["rinvii"]], "aspetta: verso il 9 nov è pronto anche «Sullo spento, finisce dopo»")
atteso("...e le prende insieme nel periodo dopo", [str(p1.get("Spento"))], "('attiva', ['Sullo spento', 'Sullo spento, finisce dopo'])")
atteso("...senza niente da unire si attiva subito, prezzo stimato", [f"{p0.get('Senza prezzo')} {next(x['stimato'] for x in pp['periodi'][0]['voci'] if x['s']['nome'] == 'Senza prezzo')}"], "('attiva', ['Senza prezzo']) True")
atteso("...il mensile senza altro da vedere: disdici prima del rinnovo", [az["Mensile"][1]], "Disdici prima del 21 ott")
atteso("...lo spento: attivalo al periodo giusto", [az["Spento"][1]], "Attivalo verso il 31 ott")
atteso("...fuori piano chi non e' su nessun servizio", [v["t"]["titolo"] + " " + v["perche"] for v in pp["esclusi"]], "Da nessuna parte su nessun servizio che segui")
atteso("...spesa: uno stimato (mediana 9,99) + lo spento", [f"{pp['spesa']:.2f} {pp['oggi_attivi']:.2f}"], "15.98 59.94")
pp = logica.piano(pc, D, ore_mese=6)
atteso("piano con poche ore: il troppo si divide e continua", [str(dove_in(0).get("Mensile")), str(dove_in(1).get("Mensile"))],
       "('pagato', ['Sul mensile'])", "('rinnova', ['Sul mensile'])")
parti = [y["parte"] for q in pp["periodi"] for x in q["voci"] if x["s"]["nome"] == "Mensile" for y in x["titoli"]]
atteso("...prima «una parte», alla fine «il resto»", [" / ".join(parti)], "una parte / il resto")
# stagione di una rete TV: 4 episodi annunciati su una precedente di 20
serie(107, "Rete TV", [3], [iso(-5 + 7 * i) for i in range(4)])
pc.execute("INSERT INTO stagioni (titolo_id, numero, episodi, uscita) VALUES ('tv:107', 0, 0, NULL)")
pc.execute("UPDATE stagioni SET numero=2 WHERE titolo_id='tv:107' AND numero=1"); pc.execute("UPDATE episodi SET stagione=2 WHERE titolo_id='tv:107'")
pc.execute("INSERT INTO stagioni (titolo_id, numero, episodi, uscita) VALUES ('tv:107', 1, 20, ?)", (iso(-400),))
pc.execute("UPDATE miei SET stagioni_viste='1' WHERE titolo_id='tv:107'")     # la precedente e' vista: non entra nel piano
pc.commit()
f, stim = logica.fine_stagione(pc, "tv:107", 2)
atteso("stagione con pochi episodi annunciati: fine stimata sulla precedente", [f"{f} {stim}"], f"{D + dt.timedelta(-5 + 7 * 19)} True")

# periodi ancorati: domani le date del piano non si spostano
a1 = {a["s"]["nome"]: a["testo"] for a in logica.piano(pc, D + dt.timedelta(1), 25, ancora=D)["azioni"]}
atteso("piano ancorato: il giorno dopo la data di attivazione resta la stessa", [a1["Spento"]], "Attivalo verso il 31 ott")
q0 = logica.piano(pc, D + dt.timedelta(10), 25, ancora=D)["periodi"][0]
atteso("...il primo periodo gia' iniziato ha meno ore", [f"{q0['inizio']} {q0['disponibili']}"], f"{D} 16.7")
# un addebito gia' fatto nel periodo in corso si vede, ma non entra nella spesa del piano
vecchio = pc.execute("SELECT rinnovo FROM servizi WHERE id=1").fetchone()[0]
pc.execute("UPDATE servizi SET rinnovo=? WHERE id=1", ((D + dt.timedelta(35)).isoformat(),))
p10 = logica.piano(pc, D + dt.timedelta(10), 25, ancora=D)
q0 = p10["periodi"][0]
atteso("periodo in corso: l'addebito fatto e' «gia' speso», fuori dalla spesa del piano",
       [f"{[(y['s']['id'], y['quando']) for y in q0['speso']]} {q0['costo_speso'] > 0} {round(sum(q['costo'] for q in p10['periodi']), 2) == p10['spesa']}"],
       f"[(1, {logica.piu_mesi(D + dt.timedelta(35), -1)!r})] True True")
pc.execute("UPDATE servizi SET rinnovo=? WHERE id=1", (vecchio,))

# risparmio: il piano contro il minimo
import risparmio
rp = risparmio.confronto(pc, D, logica.piano(pc, D, 25, ancora=D))
atteso("risparmio: il piano torna coi suoi conti, il minimo non costa di piu'",
       [str(rp["piano_coerente"]), str(rp["minimo"] is not None and rp["minimo"] <= rp["piano"] + 0.001), str(rp["esatto"])], "True", "True", "True")
def finto_piano(voci_per, prezzi, disponibili=25, pagato=None):
    per = [(D + dt.timedelta(30 * i), D + dt.timedelta(30 * i + 29)) for i in range(len(voci_per))]
    serv = {sid: dict(id=sid, nome=n, prezzo=pz, ciclo="mese", stato="mai", prezzo_offerta=None, offerta_fino=None, offerta_vincolo=0,
                      livello_di=None, solo_tipo=None, nel_piano=1) for sid, (n, pz) in prezzi.items()}
    periodi = [dict(i=i, inizio=per[i][0], fine=per[i][1], disponibili=disponibili, ore=sum(y["ore"] for _, ys in v for y in ys),
                    voci=[dict(s=serv[sid], azione="attiva", titoli=ys, costo=serv[sid]["prezzo"]) for sid, ys in v])
               for i, v in enumerate(voci_per)]
    spesa = sum(x["costo"] for q in periodi for x in q["voci"])
    return dict(per=per, servizi=serv, pagato_iniziale=pagato or {}, periodi=periodi, medio=8.0, spesa=spesa, oggi_attivi=0)
film = lambda tid, ore, dove, pronto=D: dict(t=dict(id=tid, titolo=tid, tipo="movie"), cosa="Film", pronto=pronto, dove=dove, ore=ore)
fp = finto_piano([[(1, [film("f1", 2, [1, 2])])], [], []], {1: ("Caro", 15.0), 2: ("Economico", 5.0)})
rf = risparmio.confronto(pc, D, fp)
atteso("...un film su due servizi: il minimo prende il meno caro", [f"{rf['piano']} {rf['minimo']} {rf['risparmio']}",
       " ".join(s["nome"] for m in rf["minimo_mesi"] for s in m["servizi"])], "15.0 5.0 10.0", "Economico")
fp = finto_piano([[(1, [film("f1", 20, [1])]), (2, [film("f2", 20, [2])])], [], []], {1: ("A", 5.0), 2: ("B", 6.0)}, disponibili=25)
rf = risparmio.confronto(pc, D, fp)
atteso("...le ore del mese contano: due film da 20 ore non stanno in un mese", [f"{rf['minimo']} {rf['esatto']}"], "11.0 True")
import time as _t
fp = finto_piano([[(1, [film("f1", 2, [1, 2])])], [], []], {1: ("Caro", 15.0), 2: ("Economico", 5.0)})
primo = risparmio.in_sottofondo(D, fp)
for _ in range(100):
    r2 = risparmio.in_sottofondo(D, fp)
    if r2: break
    _t.sleep(0.05)
atteso("...in sottofondo: prima «in corso», poi il risultato, poi lo stesso senza ricalcolare",
       [str(primo), str(r2 and r2["minimo"]), str(risparmio.in_sottofondo(D, fp) is r2)], "None", "5.0", "True")
# il limite inferiore non taglia il minimo vero: tre servizi esclusivi, il piano finto paga troppo
fp = finto_piano([[(1, [film("a", 20, [1])]), (2, [film("b", 20, [2])]), (3, [film("c", 4, [3, 1])])], [], []],
                 {1: ("A", 5.0), 2: ("B", 6.0), 3: ("C", 9.0)}, disponibili=25)
atteso("...limite inferiore: il minimo resta raggiungibile (c su A, gia' pagato per a)", [str(risparmio.confronto(pc, D, fp)["minimo"])], "11.0")
# il piano migliorato (17/10): ricerca locale sui mesi da pagare
fp = finto_piano([[(1, [film("f1", 2, [1, 2])])], [(1, [film("f2", 3, [1, 2])])], []], {1: ("Caro", 15.0), 2: ("Economico", 5.0)})
ml = risparmio.migliora(fp)
atteso("migliora: due mesi del caro diventano uno dell'economico", [str(ml and ml[1]), str(ml and ml[0].costo(ml[1]))], "[(2, 0)]", "5.0")
greedy = logica.piano(pc, D, 25, ancora=D, ottimizza=False); buono = logica.piano(pc, D, 25, ancora=D)
atteso("piano ottimizzato: non costa mai piu' del greedy, e arriva al minimo", [str(buono["spesa"] <= greedy["spesa"] + 0.001),
       str(risparmio.confronto(pc, D, buono)["risparmio"])], "True", "0.0")
fp = finto_piano([[(1, [film("f1", 2, [1])])], [], []], {1: ("Gia' pagato", 9.0)}, pagato={1: D + dt.timedelta(40)})
atteso("...cio' che e' gia' pagato non costa", [str(risparmio.confronto(pc, D, fp)["minimo"])], "0.0")

pp = logica.piano(pc, D, 25, ancora=D)
ev = {e["uid"]: e for e in logica.promemoria(pc, D, pp)}
atteso("promemoria: disdici il mensile il giorno prima del rinnovo", [f"{ev['disdici-1']['giorno']} {ev['disdici-1']['avviso']}"], f"{D + dt.timedelta(19)} 2")
atteso("...attiva lo spento al suo periodo, con i titoli", [f"{ev['attiva-2-0']['giorno']} {ev['attiva-2-0']['testo'][:60]}"],
       f"{D + dt.timedelta(30)} Da guardare: Sullo spento, Sullo spento, finisce dopo.")
atteso("...e disdicilo prima dei 30 giorni pagati", [str(ev["disdici-2-0"]["giorno"])], str(D + dt.timedelta(58)))
atteso("...niente per l'annuale", [u for u in ev if u.endswith("-3") or "-3-" in u])

import calendario
class FintoCal:
    def __init__(self): self.file = {}; self.chiamate = []
    def assicura(self): return False
    def elenco(self): return set(self.file)
    def metti(self, n, t): self.file[n] = t; self.chiamate.append("PUT " + n)
    def togli(self, n): self.file.pop(n, None); self.chiamate.append("DELETE " + n); return True
fc = FintoCal(); fc.file["altro-evento.ics"] = "non nostro"
lista = logica.promemoria(pc, D, pp)
atteso("calendario: prima scrittura", [str(calendario.sincronizza(pc, lista, fc))], f"({len(lista)}, 0)")
atteso("...ics con allarme due giorni prima alle 9", [fc.file["palinsesto-disdici-1.ics"]], "TRIGGER:-P1DT15H", "DTSTART;VALUE=DATE:20261020", esatti=False)
fc.chiamate.clear()
atteso("...seconda volta, niente cambiato: nessuna scrittura", [str(calendario.sincronizza(pc, lista, fc)) + " " + str(fc.chiamate)], "(0, 0) []")
atteso("...un promemoria che non serve piu' si toglie, l'evento altrui resta",
       [str(calendario.sincronizza(pc, lista[1:], fc)), str(sorted(fc.file))], "(0, 1)", "altro-evento.ics")
class CalCestino(FintoCal):
    """Nextcloud con la copia gia' nel cestino: DELETE -> 403."""
    def togli(self, n):
        self.chiamate.append("DELETE " + n)
        if n in self.bloccati:
            return False
        self.file.pop(n, None); return True
    def prendi(self, n): return self.file[n]
bloccato = "palinsesto-" + lista[0]["uid"] + ".ics"
fb = CalCestino(); fb.bloccati = {bloccato}
calendario.sincronizza(pc, lista, fb); fb.chiamate.clear()
atteso("cestino pieno: il 403 non ferma il giro, l'evento resta annullato e senza allarme",
       [str(calendario.sincronizza(pc, lista[1:], fb)), fb.file[bloccato], db.meta(pc, "calendario_esito")],
       "(0, 0)", "STATUS:CANCELLED", "SUMMARY:Annullato: ", '"ok": true', '"annullati": 1', esatti=False)
atteso("...senza VALARM", [str("VALARM" in fb.file[bloccato])], "False")
fb.chiamate.clear(); calendario.sincronizza(pc, lista[1:], fb)
atteso("...il giro dopo riprova a cancellare ma non lo riscrive", [str(fb.chiamate)], f"['DELETE {bloccato}']")
fb.bloccati = set(); calendario.sincronizza(pc, lista[1:], fb)
atteso("...cestino svuotato: si cancella", [str(bloccato in fb.file), str(len(fb.file))], "False", str(len(lista) - 1))
atteso("...testo con virgole e a capo in formato iCalendar", [calendario.testo_ics("a, b; c\nd")], "a\\, b\; c\\nd")

pc.execute("INSERT INTO servizi (id, nome, stato, prezzo, ciclo, fine) VALUES (9, 'Disdetto in offerta', 'disdetto', 2.99, 'mese', ?)", (iso(90),)); pc.commit()
az = {a["s"]["nome"]: (a["tipo"], a["testo"]) for a in logica.piano(pc, D, 25, ancora=D)["azioni"]}
atteso("disdetto ma ancora pagato: lo dice, non «non ti serve»", [str(az["Disdetto in offerta"])], "('pagato', 'Già disdetto, attivo fino al 30 dic')")
atteso("...e nessun promemoria per lui", [e["uid"] for e in logica.promemoria(pc, D, logica.piano(pc, D, 25, ancora=D)) if e["uid"].endswith("-9") or "-9-" in e["uid"]])

# pausa: non costa e non si usa fino al giorno in cui riparte da solo
pc.execute("INSERT INTO servizi (id, nome, stato, prezzo, ciclo, rinnovo, pausa_fino, pausa_proroghe) VALUES (10, 'In pausa', 'attivo', 7.99, 'mese', ?, ?, 1)", (iso(50), iso(50)))
pc.execute("INSERT INTO provider (id, nome, servizio_id) VALUES (10, 'In pausa', 10)"); pc.commit()
def pausa_az():
    pp = logica.piano(pc, D, 25, ancora=D)
    return pp, next(a for a in pp["azioni"] if a["s"]["nome"] == "In pausa"), {e["uid"]: e for e in logica.promemoria(pc, D, pp)}
pp, a, ev = pausa_az()
atteso("pausa senza niente da vedere: prolungala (ne resta 1)", [f"{a['tipo']} {a['testo']}"], "proroga La pausa finisce il 20 nov: prolungala (ne resta 1)")
atteso("...promemoria il giorno prima della fine, avviso 2 giorni prima", [f"{ev['pausa-10']['giorno']} {ev['pausa-10']['avviso']} {ev['pausa-10']['titolo']}"], f"{D + dt.timedelta(49)} 2 In pausa: prolunga la pausa")
atteso("...non conta nella spesa di oggi", [f"{pp['oggi_attivi']:.2f}"], "59.94")
pc.execute("UPDATE servizi SET pausa_proroghe=0 WHERE id=10"); pc.commit()
pp, a, ev = pausa_az()
atteso("pausa senza proroghe: disdici prima che riparta", [f"{a['tipo']} {ev['disdici-10']['titolo']}"], "disdici Disdici In pausa")
pc.execute("UPDATE servizi SET pausa_proroghe=NULL WHERE id=10"); pc.commit()
pp, a, ev = pausa_az()
atteso("proroghe non note: «prolungala se te lo propone, altrimenti disdici»", [f"{a['tipo']} {a['testo']} | {ev['disdici-10']['titolo']}"],
       "disdici La pausa finisce il 20 nov: prolungala se te lo propone, altrimenti disdici prima che riparta | In pausa: prolunga la pausa o disdici")
serie(110, "Esce durante la pausa", [10], [iso(-20)] * 6)
pp, a, ev = pausa_az()
atteso("esce qualcosa durante la pausa: riprendilo, con promemoria", [f"{a['tipo']} {a['testo']} {ev['riprendi-10']['titolo']}"], "riprendi Riprendilo dalla pausa adesso Riprendi In pausa dalla pausa")
atteso("...nel piano il periodo dice «riprendi», non «attiva»", [str([x["azione"] for x in pp["periodi"][0]["voci"] if x["s"]["nome"] == "In pausa"])], "['riprendi']")
atteso("il giorno in cui finisce: la pausa si chiude da sola, con avviso", logica.scadenze(pc, D + dt.timedelta(50)), "In pausa: finita la pausa, l'abbonamento è ripartito", esatti=False)
atteso("...e torna un abbonamento attivo normale", [str(pc.execute("SELECT pausa_fino, rinnovo FROM servizi WHERE id=10").fetchone()[:])], f"(None, '{iso(50)}')")

# pausa invece della disdetta: il servizio serve di nuovo fra qualche mese
pc.execute("INSERT INTO servizi (id, nome, stato, prezzo, ciclo, rinnovo, pausa_durate) VALUES (11, 'Con pausa', 'attivo', 7.99, 'mese', ?, '30,60,90')", (iso(20),))
pc.execute("INSERT INTO provider (id, nome, servizio_id) VALUES (11, 'Con pausa', 11)")
serie(111, "Adesso sul pausabile", [11], [iso(-40)] * 2)                                 # 1,7 h, si guarda nel pagato
serie(112, "Dopo sul pausabile", [11], [iso(-20 + 10 * i) for i in range(10)])          # completa a +70
pc.commit()
pp = logica.piano(pc, D, 25, ancora=D)
a = next(x for x in pp["azioni"] if x["s"]["nome"] == "Con pausa")
atteso("pausa: serve di nuovo quando «Dopo» e' completa (+70): pausa dal rinnovo (+20), 60 giorni, riparte a +80",
       [f"{a['tipo']} {a['testo']}"], f"pausa Mettilo in pausa prima del {logica.breve(D + dt.timedelta(20))}: per 60 giorni; "
                                        f"riparte il {logica.breve(D + dt.timedelta(80))}, quando ti serve di nuovo")
ev = {e["uid"]: e for e in logica.promemoria(pc, D, pp)}
atteso("...promemoria «Metti in pausa» il giorno prima del rinnovo, niente «Disdici»",
       [f"{ev['pausa-11']['giorno']} {ev['pausa-11']['titolo']} {'disdici-11' in ev}"], f"{D + dt.timedelta(19)} Metti in pausa Con pausa False")
pc.execute("UPDATE servizi SET pausa_durate='14,28' WHERE id=11"); pc.commit()
a = next(x for x in logica.piano(pc, D, 25, ancora=D)["azioni"] if x["s"]["nome"] == "Con pausa")
atteso("...pause troppo corte per arrivarci: la piu' lunga, e alla fine disdici (mai prima)", [f"{a['tipo']} {a['testo']}"],
       f"pausa Mettilo in pausa prima del {logica.breve(D + dt.timedelta(20))}: per 28 giorni; alla fine ({logica.breve(D + dt.timedelta(48))}), "
       "se non ti serve ancora, disdici prima che riparta")
pc.execute("UPDATE servizi SET pausa_durate='30x3' WHERE id=11"); pc.commit()
a = next(x for x in logica.piano(pc, D, 25, ancora=D)["azioni"] if x["s"]["nome"] == "Con pausa")
atteso("...a passi come Netflix: un mese, poi una proroga", [f"{a['testo']} | primo {a['primo']} proroghe {a['proroghe']}"],
       f"Mettilo in pausa prima del {logica.breve(D + dt.timedelta(20))}: un mese, poi prorogala 1 volta quando te lo propone; "
       f"riparte il {logica.breve(D + dt.timedelta(80))}, quando ti serve di nuovo. Fino ad allora si guarda | primo {D + dt.timedelta(50)} proroghe 2")
pc.execute("INSERT INTO servizi (id, nome, stato, prezzo, ciclo, rinnovo, pausa_durate) VALUES (12, 'Niente dopo', 'attivo', 5.99, 'mese', ?, '30x3')", (iso(20),))
pc.commit()
a = next(x for x in logica.piano(pc, D, 25, ancora=D)["azioni"] if x["s"]["nome"] == "Niente dopo")
atteso("...niente da vedere: pausa lunga lo stesso, la disdetta solo alla fine", [a["testo"]],
       f"Mettilo in pausa prima del {logica.breve(D + dt.timedelta(20))}: un mese, poi prorogala 2 volte quando te lo propone; "
       f"alla fine ({logica.breve(D + dt.timedelta(110))}), se non ti serve ancora, disdici prima che riparta. Fino ad allora si guarda")
pc.execute("DELETE FROM servizi WHERE id=12")
pc.execute("UPDATE servizi SET pausa_durate='30,60,90' WHERE id=11"); pc.commit()
# segnata la pausa: comincia al rinnovo, fino ad allora si guarda
pc.execute("UPDATE servizi SET pausa_dal=?, pausa_fino=?, rinnovo=? WHERE id=11", (iso(20), iso(80), iso(80))); pc.commit()
s11 = pc.execute("SELECT * FROM servizi WHERE id=11").fetchone()
atteso("pausa chiesta: non ancora in pausa, ma programmata", [f"{logica.in_pausa(s11, D)} {logica.pausa_programmata(s11, D)} {logica.in_pausa(s11, D + dt.timedelta(25))}"], "False True True")
pp = logica.piano(pc, D, 25, ancora=D)
p0 = {x["s"]["nome"]: (x["azione"], [y["t"]["titolo"] for y in x["titoli"]]) for x in pp["periodi"][0]["voci"]}
atteso("...i giorni pagati prima della pausa si usano", [str(p0.get("Con pausa"))], "('pagato', ['Adesso sul pausabile'])")
a = next(x for x in pp["azioni"] if x["s"]["nome"] == "Con pausa")
atteso("...e il piano lo racconta", [f"{a['tipo']} {a['testo']}"], f"pagato Si guarda fino al {logica.breve(D + dt.timedelta(19))}, poi in pausa fino al {logica.breve(D + dt.timedelta(80))}")
atteso("...la pausa finita si chiude da sola, anche il suo inizio", logica.scadenze(pc, D + dt.timedelta(80)), "Con pausa: finita la pausa", esatti=False)
atteso("...niente resta di lei", [str(pc.execute("SELECT pausa_dal, pausa_fino FROM servizi WHERE id=11").fetchone()[:])], "(None, None)")

# configurazione: chi puo' collegarsi
import config
reti = config.reti_ammesse()
atteso("senza palinsesto.json: solo localhost", [f"{config.ammesso('127.0.0.1', reti)} {config.ammesso('192.0.2.5', reti)} {config.ammesso('boh', reti)}"], "True False False")
(config.CONF).mkdir(parents=True, exist_ok=True)
config.FILE.write_text('{"proxy": ["192.0.2.10"], "ammessi": ["198.51.100.0/24"], "pagina": "https://p.example.org/"}')
reti = config.reti_ammesse()
atteso("con proxy e rete ammessa", [f"{config.ammesso('192.0.2.10', reti)} {config.ammesso('198.51.100.7', reti)} {config.ammesso('192.0.2.11', reti)} {config.pagina()}"],
       "True True False https://p.example.org")
config.FILE.unlink()

# accesso a token: orologio finto, nessun server
import accessi, base64, json
ac = db.apri(pathlib.Path(os.environ["PALINSESTO_DATI"]) / "accessi.db")
K, T0 = "k" * 64, 1_800_000_000
d, r1 = accessi.entra(ac, "gen1", "Mozilla/5.0 (Linux; Android 14) AppleWebKit Chrome/140 Mobile Safari/537", "10.0.0.2", ora=T0)
atteso("entra: dispositivo riconosciuto dallo User-Agent", [d["nome"]], "Chrome su Android")
tk = accessi.firma_accesso(K, d, "prova", ora=T0)
v = accessi.leggi_accesso(K, tk, "gen1", ora=T0 + 1)
atteso("token di accesso valido: utente, dispositivo, csrf", [f"{v['sub']} {v['dsp'] == d['id']} {v['csrf'] == d['csrf']}"], "prova True True")
atteso("...scaduto dopo DURATA_ACCESSO", [str(accessi.leggi_accesso(K, tk, "gen1", ora=T0 + accessi.DURATA_ACCESSO))], "None")
atteso("...con un'altra gen (utente rifatto) non vale", [str(accessi.leggi_accesso(K, tk, "gen2", ora=T0 + 1))], "None")
atteso("...firmato con un'altra chiave non vale", [str(accessi.leggi_accesso("x" * 64, tk, "gen1", ora=T0 + 1))], "None")
b64 = lambda o: base64.urlsafe_b64encode(json.dumps(o).encode()).rstrip(b"=").decode()
senza_firma = b64({"alg": "none", "typ": "JWT"}) + "." + b64(jwt_dati := dict(accessi.jwt.decode(tk, K, algorithms=["HS256"], options={"verify_exp": False, "verify_iat": False}))) + "."
atteso("...con alg «none» non vale", [str(accessi.leggi_accesso(K, senza_firma, "gen1", ora=T0 + 1))], "None")
jwt_dati["exp"] += 3600
atteso("...con la scadenza allungata a mano non vale", [str(accessi.leggi_accesso(K, tk.rsplit(".", 2)[0] + "." + b64(jwt_dati) + "." + tk.rsplit(".", 1)[1], "gen1", ora=T0 + 1))], "None")
e, d2, r2 = accessi.rinnova(ac, r1, "gen1", "10.0.0.3", ora=T0 + 540)
atteso("rinnovo: ok, token nuovo, ultimo uso aggiornato", [f"{e} {r2 != r1} {d2['ultimo_uso'] == T0 + 540} {d2['ip']}"], "ok True True 10.0.0.3")
e, d3, r3 = accessi.rinnova(ac, r1, "gen1", "10.0.0.3", ora=T0 + 560)
atteso("stesso token entro la tolleranza (due schede insieme): accesso, nessun token nuovo", [f"{e} {d3 is not None} {r3}"], "gara True None")
e, d4, r4 = accessi.rinnova(ac, r2, "gen1", "10.0.0.3", ora=T0 + 1080)
atteso("il token nuovo rinnova ancora", [e], "ok")
e, _, _ = accessi.rinnova(ac, r1, "gen1", "10.66.0.1", ora=T0 + 1200)
atteso("token gia' usato ripresentato dopo la tolleranza: riuso", [e], "riuso")
e, _, _ = accessi.rinnova(ac, r4, "gen1", "10.0.0.3", ora=T0 + 1210)
atteso("...e il dispositivo e' chiuso: anche il token buono non rinnova piu'", [e], "no")
atteso("...e non compare fra i dispositivi", [str(len(accessi.elenco(ac)))], "0")
d, r1 = accessi.entra(ac, "gen1", "Mozilla/5.0 (X11; Fedora; Linux x86_64; rv:140.0) Gecko Firefox/140.0", "10.0.0.4", ora=T0)
atteso("Firefox su Linux", [d["nome"]], "Firefox su Linux")
e, _, r2 = accessi.rinnova(ac, r1, "gen1", "10.0.0.4", ora=T0 + accessi.DURATA_RINNOVO - 1)
atteso("rinnovo scorrevole: all'ultimo secondo vale...", [e], "ok")
e, _, _ = accessi.rinnova(ac, r2, "gen1", "10.0.0.4", ora=T0 + 2 * accessi.DURATA_RINNOVO - 2)
atteso("...e riparte da li'", [e], "ok")
e, _, _ = accessi.rinnova(ac, "inventato", "gen1", "10.0.0.4", ora=T0 + 10)
atteso("token sconosciuto: no", [e], "no")
d, r1 = accessi.entra(ac, "gen1", "", "10.0.0.5", ora=T0)
e, _, _ = accessi.rinnova(ac, r1, "gen1", "10.0.0.5", ora=T0 + accessi.DURATA_RINNOVO)
atteso("fermo per DURATA_RINNOVO: scaduto", [e], "no")
d, r1 = accessi.entra(ac, "gen1", "", "10.0.0.6", ora=T0)
e, _, _ = accessi.rinnova(ac, r1, "gen2", "10.0.0.6", ora=T0 + 10)
atteso("utente rifatto (gen nuova): il rinnovo non vale e chiude il dispositivo",
       [f"{e} {ac.execute('SELECT chiuso IS NOT NULL FROM dispositivi WHERE id=?', (d['id'],)).fetchone()[0]}"], "no 1")
atteso("nel database solo impronte dei token, mai i token",
       [str(ac.execute("SELECT COUNT(*) FROM rinnovi WHERE impronta IN (?,?)", (r1, r2)).fetchone()[0])], "0")
accessi.pulisci(ac, T0 + 5 * accessi.DURATA_RINNOVO); ac.commit()
atteso("pulizia: niente resta dopo mesi", [str(ac.execute("SELECT (SELECT COUNT(*) FROM dispositivi) + (SELECT COUNT(*) FROM rinnovi)").fetchone()[0])], "0")

# il piano e' cambiato (17/10): avviso, costo di un titolo nuovo, rimandare
import cambiamenti
f2 = pathlib.Path(os.environ["PALINSESTO_DATI"]) / "piano-cambiato.db"
pc.commit(); pc.execute("VACUUM INTO ?", (str(f2),)); p2 = db.apri(f2)
db.meta(p2, "piano_ancora", D.isoformat()); db.meta(p2, "ore_mese", "25"); p2.commit()
pa = lambda: logica.piano_attuale(p2, D)
atteso("piano cambiato: la prima volta il piano diventa il visto, nessun avviso", [str(cambiamenti.stato(p2, D, pa()))], "None")
p2.execute("INSERT INTO servizi (id, nome, stato, prezzo, ciclo) VALUES (20, 'Nuovo servizio', 'mai', 4.99, 'mese')")
p2.execute("INSERT INTO provider (id, nome, servizio_id) VALUES (20, 'Nuovo servizio', 20)")
p2.execute("INSERT INTO titoli (id, tipo, tmdb_id, titolo, dettagli) VALUES ('tv:900', 'tv', 900, 'Nuova costosa', 1)")
p2.execute("INSERT INTO stagioni (titolo_id, numero, episodi, uscita) VALUES ('tv:900', 1, 6, ?)", (iso(-40),))
p2.executemany("INSERT INTO episodi VALUES ('tv:900', 1, ?, ?, ?, 50)", [(i, f"Ep {i}", iso(-40)) for i in range(1, 7)])
p2.execute("INSERT INTO miei (titolo_id, aggiunto) VALUES ('tv:900', ?)", (iso(0),))
p2.execute("INSERT INTO disponibilita (titolo_id, provider_id, offerta, dal) VALUES ('tv:900', 20, 'flatrate', ?)", (iso(-40),)); p2.commit()
cam = cambiamenti.stato(p2, D, pa())
atteso("...un titolo nuovo che chiede un mese: avviso con il servizio in piu' e il suo costo",
       [str(cam and [x["s"]["nome"] for x in cam["piu"]]), str(cam and [(n["t"]["titolo"], n["costo"]) for n in cam["nuovi"]]), str(cam and cam["delta"])],
       "['Nuovo servizio']", "[('Nuova costosa', 4.99)]", "4.99")
atteso("...il testo per ntfy", [cambiamenti.testo(cam)], "Il piano è cambiato: in più Nuovo servizio", "Titoli nuovi: «Nuova costosa»", "+4,99 €", esatti=False)
p2.execute("UPDATE miei SET rimanda='gratis' WHERE titolo_id='tv:900'"); p2.commit()
pg = pa()
atteso("...rimandato «solo se gratis»: niente mese in piu', l'avviso sparisce, il titolo resta piu' avanti",
       [str(cambiamenti.stato(p2, D, pg)), str(any(x["s"]["id"] == 20 for q in pg["periodi"] for x in q["voci"])),
        str([v["t"]["titolo"] for v in pg["oltre"] if v["t"]["id"] == "tv:900"])], "None", "False", "['Nuova costosa']")
p2.execute("UPDATE miei SET rimanda=? WHERE titolo_id='tv:900'", (iso(100),)); p2.commit()
pd_ = pa()
primo = min((q["inizio"] for q in pd_["periodi"] for x in q["voci"] if x["s"]["id"] == 20), default=None)
atteso("...«non prima del»: il mese pagato arriva solo dopo quella data", [str(primo is not None and primo + dt.timedelta(days=29) >= D + dt.timedelta(100))], "True")
p2.execute("UPDATE miei SET rimanda=NULL WHERE titolo_id='tv:900'"); p2.commit()
cambiamenti.segna_visto(p2, pa())
atteso("...«Va bene»: il piano di adesso e' il visto, niente avviso", [str(cambiamenti.stato(p2, D, pa()))], "None")
# un servizio gratis per tutto il piano (l'annuale) non fa scattare l'avviso
p2.execute("INSERT INTO titoli (id, tipo, tmdb_id, titolo, dettagli) VALUES ('movie:901', 'movie', 901, 'Film annuale', 1)")
p2.execute("INSERT INTO miei (titolo_id, aggiunto) VALUES ('movie:901', ?)", (iso(0),))
p2.execute("INSERT INTO disponibilita (titolo_id, provider_id, offerta, dal) VALUES ('movie:901', 3, 'flatrate', ?)", (iso(-40),)); p2.commit()
atteso("...un titolo in piu' sull'annuale gia' pagato: nessun avviso", [str(cambiamenti.stato(p2, D, pa()))], "None")

# l'avviso conta gli addebiti, non i periodi in cui un servizio si usa
def finto_piano(usi, pagato, ciclo="anno", da=0, oggi=None):
    per = [(D + dt.timedelta(30 * (da + i)), D + dt.timedelta(30 * (da + i) + 29)) for i in range(6)]
    s = dict(id=1, nome="Finto", prezzo=60.0, ciclo=ciclo, stato="attivo", prezzo_offerta=None, offerta_fino=None)
    per_q = [dict(inizio=a, voci=[dict(s=s, azione="pagato", titoli=[dict(t=dict(id="t"))])] if da + i in usi else []) for i, (a, _) in enumerate(per)]
    return dict(per=per, servizi={1: s}, pagato_iniziale={1: D + dt.timedelta(pagato)}, periodi=per_q, medio=8.0, spesa=0, oggi=oggi or per[0][0])

def confronto(prima, dopo):
    cambiamenti.segna_visto(p2, prima)
    k = cambiamenti.stato(p2, dopo["oggi"], dopo)
    return str(k and ([x["dal"].isoformat() for x in k["piu"]], [x["dal"].isoformat() for x in k["meno"]], k["delta"]))

atteso("avviso: un annuale che scade a meta' piano, usato in altri periodi gia' pagati, non costa",
       [confronto(finto_piano([], 110), finto_piano([0, 2], 110))], "None")
atteso("...entra un periodo oltre la scadenza: l'annuale non e' piu' gratis per tutto il piano, ma niente avviso",
       [confronto(finto_piano([1, 3], 170), finto_piano([1, 3], 170, da=1))], "None")
atteso("...un annuale da comprare, usato in due periodi, si conta una volta",
       [confronto(finto_piano([], -1), finto_piano([0, 2], -1))], f"(['{iso(0)}'], [], 60.0)")
atteso("...l'acquisto dell'annuale si sposta: nessuna differenza di costo",
       [confronto(finto_piano([3], -1), finto_piano([1, 3], -1))], f"(['{iso(30)}'], ['{iso(90)}'], 0.0)")
atteso("...un mese previsto e poi pagato davvero non e' un risparmio",
       [confronto(finto_piano([0, 1], -1, "mese"), finto_piano([0, 1], 29, "mese"))], "None")
atteso("...un mese in piu' e uno in meno: si pareggiano",
       [confronto(finto_piano([2], -1, "mese"), finto_piano([4], -1, "mese"))], f"(['{iso(120)}'], ['{iso(60)}'], 0.0)")
for nome, q in [("piano", pa()), ("piano a meta' periodo", logica.piano_attuale(p2, D + dt.timedelta(20)))]:
    atteso(f"...gli addebiti ricavati sono la spesa del {nome}",
           [f"{sum(cambiamenti.addebiti(cambiamenti.impronta(q)['usati'], q).values()):.2f}"], f"{q['spesa']:.2f}")

# Spesa (16/11): storico degli addebiti, evitabili, previsioni, promemoria
import spesa, calendario, json as _json
f3 = pathlib.Path(os.environ["PALINSESTO_DATI"]) / "spesa.db"
pc.commit(); pc.execute("VACUUM INTO ?", (str(f3),)); p3 = db.apri(f3)
db.meta(p3, "piano_ancora", D.isoformat()); db.meta(p3, "ore_mese", "25"); db.meta(p3, "storico_dal", D.isoformat())
for tab in ("eventi", "addebiti", "stati_servizi", "azioni_attese", "cause"):
    p3.execute(f"DELETE FROM {tab}")
p3.execute("DELETE FROM servizi WHERE id > 4")
p3.execute("UPDATE servizi SET pausa_fino=NULL, pausa_dal=NULL, pausa_proroghe=NULL, pausa_durate=NULL, fine=NULL, seguito=1, promemoria=NULL")
for sid, stato, prezzo, ciclo, rinnovo in [(1, "attivo", 9.99, "mese", iso(20)), (2, "mai", 5.99, "mese", None),
                                           (3, "attivo", 50, "anno", iso(300)), (4, "mai", None, "mese", None)]:
    p3.execute("UPDATE servizi SET stato=?, prezzo=?, ciclo=?, rinnovo=? WHERE id=?", (stato, prezzo, ciclo, rinnovo, sid))
p3.commit()
P3 = logica.piano_attuale(p3, D)
att = {r["servizio_id"]: dict(r) for r in p3.execute("SELECT * FROM azioni_attese")}
atteso("spesa: il piano ricorda le azioni che evitano un addebito", [f"{att.get(1, {}).get('tipo')} {att.get(1, {}).get('entro')} {att.get(1, {}).get('calcolata')}"], f"disdici {iso(20)} {D}")
atteso("...la somma degli addebiti del piano e' la spesa del piano",
       [str(round(sum(x["importo"] for x in spesa.addebiti_piano(P3, D)), 2) == P3["spesa"])], "True")
logica.piano_attuale(p3, D + dt.timedelta(5))
atteso("...la stessa azione il giorno dopo non cambia «calcolata»",
       [p3.execute("SELECT calcolata FROM azioni_attese WHERE servizio_id=1").fetchone()[0]], str(D))
ev = logica.scadenze(p3, D + dt.timedelta(18)); p3.commit()
atteso("...il piano chiede di disdire: niente avviso generico del rinnovo (ci pensano i promemoria)",
       [x for x in ev if x.startswith("Mensile")])
atteso("...nessun addebito prima del rinnovo", [str(p3.execute("SELECT COUNT(*) FROM addebiti").fetchone()[0])], "0")
ev = logica.scadenze(p3, D + dt.timedelta(20)); p3.commit()
a = p3.execute("SELECT * FROM addebiti WHERE servizio_id=1").fetchone()
atteso("...il giorno del rinnovo: addebito registrato, evitabile, con l'evento «L'hai fatto?»",
       [f"{a and a['giorno']} {a and a['importo']} {a and a['origine']} {bool(a and a['evitabile'])}"] + ev,
       f"{iso(20)} 9.99 rinnovo True", "Mensile si è rinnovato il 21/10/2026 (9,99 €), ma il piano diceva: «Disdici prima del 21 ott")
atteso("...e lo chiede una volta sola", logica.scadenze(p3, D + dt.timedelta(20)))
atteso("...da confermare", [str(len(spesa.da_confermare(p3)))], "1")
r3 = spesa.registra_addebito(p3, p3.execute("SELECT * FROM servizi WHERE id=2").fetchone(), D - dt.timedelta(1), "attivazione", D + dt.timedelta(20))
atteso("...prima dell'inizio dello storico non si registra niente",
       [f"{r3} {p3.execute('SELECT COUNT(*) FROM addebiti WHERE servizio_id=2').fetchone()[0]}"], "None 0")
st = [tuple(x) for x in p3.execute("SELECT servizio_id, stato FROM stati_servizi WHERE servizio_id IN (1, 2) ORDER BY servizio_id")]
atteso("...lo stato di ogni servizio e' registrato", [str(st)], "[(1, 'attivo'), (2, 'no')]")
# pausa finita senza disdire: «ripartenza», evitabile se il piano diceva di disdire prima
p3.execute("UPDATE servizi SET stato='attivo', prezzo=5.99, rinnovo=?, pausa_fino=?, pausa_dal=NULL WHERE id=2", (iso(40), iso(40)))
p3.execute("INSERT OR REPLACE INTO azioni_attese VALUES (2, 'disdici', ?, 'La pausa finisce: disdici prima', ?)", (iso(40), iso(25)))
logica.scadenze(p3, D + dt.timedelta(30)); p3.commit()
atteso("...in pausa: stato «pausa»", [p3.execute("SELECT stato FROM stati_servizi WHERE servizio_id=2 ORDER BY dal DESC LIMIT 1").fetchone()[0]], "pausa")
logica.scadenze(p3, D + dt.timedelta(41)); p3.commit()
a = p3.execute("SELECT * FROM addebiti WHERE servizio_id=2").fetchone()
atteso("...pausa finita: addebito «ripartenza», evitabile", [f"{a and a['giorno']} {a and a['origine']} {bool(a and a['evitabile'])}"], f"{iso(40)} ripartenza True")
# calcola: speso, evitabile, piano e senza piano
O3 = D + dt.timedelta(41)
P3 = logica.piano_attuale(p3, O3)
R3 = spesa.calcola(p3, O3, D, logica.piu_mesi(D, 6) - dt.timedelta(1), P3, {})
atteso("...calcola: speso = gli addebiti registrati, tutti evitabili",
       [f"{R3['tot_speso']} {R3['tot_evitabile']} {R3['n_da_confermare']}"], "15.98 15.98 2")
atteso("...i mesi prima del rinnovo: speso zero, non «non registrato»", [str(R3["mesi"][0]["non_registrato"])], "False")
atteso("...«se non cambi niente» >= «col piano»", [str(R3["tot_senza"] >= R3["tot_piano"] - 0.001)], "True")
ann = p3.execute("SELECT id FROM addebiti WHERE servizio_id=2").fetchone()[0]
p3.execute("UPDATE addebiti SET esito='annullato' WHERE id=?", (ann,)); p3.commit()
R3b = spesa.calcola(p3, O3, D, logica.piu_mesi(D, 6) - dt.timedelta(1), P3, {})
atteso("...«No, non c'è stato»: fuori dai conti e dalle conferme", [f"{R3b['tot_speso']} {len(spesa.da_confermare(p3))}"], "9.99 1")
R3c = spesa.calcola(p3, O3, D, logica.piu_mesi(D, 6) - dt.timedelta(1), P3, dict(servizi={3}))
atteso("...filtro per servizio", [str([x["s"]["id"] for x in R3c["righe"]])], "[3]")
R3d = spesa.calcola(p3, O3, D, logica.piu_mesi(D, 6) - dt.timedelta(1), P3, dict(stati={"no"}, solo_spesa=True))
atteso("...filtro per stato + solo con spesa", [str(all(x["stato_oggi"] == "no" and (x["speso"] or x["piano"] or x["senza"]) for x in R3d["righe"]))], "True")
R3e = spesa.calcola(p3, O3, D - dt.timedelta(70), D + dt.timedelta(400), P3, dict(vista="previsto"))
atteso("...solo previsto: niente mesi passati; oltre il piano «col piano» si ferma",
       [str(all(spesa.fine_mese(m["mese"]) >= O3 for m in R3e["mesi"])), str(R3e["mesi"][-1]["piano"]), str(R3e["piano_completo"])], "True", "None", "False")
R3f = spesa.calcola(p3, O3, D - dt.timedelta(70), D, P3, {})
atteso("...prima dello storico: «non registrato»", [str(R3f["mesi"][0]["non_registrato"])], "True")
cel = R3["righe"][[x["s"]["id"] for x in R3["righe"]].index(1)]["celle"][iso(20)[:7]]
atteso("...la casella del mese dell'addebito: speso ed evitabile", [f"{cel['speso']} {cel['evitabile']} {cel['stato']}"], "9.99 9.99 attivo")
gm_ = spesa.giorni_del_mese(p3, O3, D.replace(day=1), R3, P3)
voci = [v["testo"] for g, vv in gm_ for v in vv if g.day == 21]
atteso("...dettaglio a giorni: l'addebito evitabile del 21", voci, "Mensile: pagato 9,99 € — evitabile", esatti=False)
# Calendario: barre continue, pallini, i due scenari
fine3 = logica.piu_mesi(D, 6) - dt.timedelta(1)
L1, L2 = spesa.linea(R3, "piano", D, fine3), spesa.linea(R3, "senza", D, fine3)
riga1 = next(x for x in L1["righe"] if x["s"]["id"] == 1)
atteso("calendario: i tratti coprono tutto il periodo, senza buchi ne' sovrapposizioni",
       [str(round(sum(x["larghezza"] for x in riga1["tratti"]), 1)), str(all(a["a"] + dt.timedelta(1) == b["da"] for a, b in zip(riga1["tratti"], riga1["tratti"][1:])))], "100.0", "True")
atteso("...il pallino dell'addebito evitabile", [str([(x["giorno"], x["tipo"]) for x in riga1["punti"] if x["tipo"] != "previsto"])], f"[({D + dt.timedelta(20)!r}, 'evitabile')]")
atteso("...passato pieno, futuro chiaro: il primo tratto dopo oggi e' «futuro»",
       [str(next(x["futuro"] for x in riga1["tratti"] if x["da"] > O3))], "True")
riga1s = next(x for x in L2["righe"] if x["s"]["id"] == 1)
atteso("...se non cambi niente: il mensile resta attivo fino alla fine", [riga1s["tratti"][-1]["stato"]], "attivo")
atteso("...e i previsti sono i suoi rinnovi mensili", [str(sum(1 for x in riga1s["punti"] if x["tipo"] == "previsto") >= 4)], "True")
atteso("...tacche dei mesi, con oggi segnato", [str(len(L1["tacche"])), str(L1["oggi"] is not None)], "6", "True")
Lz = spesa.linea(R3, "piano", logica.piu_mesi(D, 1), logica.piu_mesi(D, 2) - dt.timedelta(1))
atteso("...un mese allargato: tacche sui giorni", [str([x["testo"] for x in Lz["tacche"]])], "['1', '8', '15', '22', '29']")
atteso("...col piano, oltre la sua fine: «oltre»", [R3["stato_giorno"](1, P3["per"][-1][1] + dt.timedelta(5), "piano")], "oltre")
# promemoria: calendario con piu' allarmi, ntfy alle soglie, eccezioni per servizio
Pn = logica.piano_attuale(p3, D)
evs = [e for e in logica.promemoria(p3, D, Pn) if e.get("avviso") == 2]
e0 = evs[0]
spesa.con_avvisi(p3, [e0])
atteso("promemoria: allarmi predefiniti sul calendario 15, 7, 2, 0", [str(e0["avvisi"])], "[15, 7, 2, 0]")
trig = [r for r in calendario.ics(e0).split("\r\n") if r.startswith("TRIGGER")]
atteso("...nel file ics", [str(trig)], "['TRIGGER:-P14DT15H', 'TRIGGER:-P6DT15H', 'TRIGGER:-P1DT15H', 'TRIGGER:PT9H']")
atteso("...un evento informativo resta con il suo allarme", [str([r for r in calendario.ics(dict(uid='attiva-2-0', giorno=D, avviso=0, titolo='x', testo='y')).split(chr(13) + chr(10)) if r.startswith('TRIGGER')])], "['TRIGGER:PT9H']")
G = e0["giorno"]
fa = lambda gg: spesa.promemoria_ntfy(p3, G - dt.timedelta(gg), [dict(e0)])
atteso("...ntfy a 10 giorni: niente (15 solo calendario)", fa(10))
atteso("...a 5 giorni: quello dei 7", fa(5), "fra 5 giorni")
atteso("...lo stesso giorno non si ripete", fa(5))
atteso("...a 1 giorno: quello dei 2", fa(1), "domani è l'ultimo giorno")
atteso("...il giorno stesso", fa(0), "oggi è l'ultimo giorno")
sid0 = spesa.sid_evento(e0)
p3.execute("UPDATE servizi SET promemoria=? WHERE id=?", (_json.dumps([[3, True, False]]), sid0)); p3.commit()
e1 = spesa.con_avvisi(p3, [dict(e0)])[0]
atteso("...eccezione per servizio: solo i suoi (3 giorni, solo calendario)", [str(e1["avvisi"]), str(spesa.promemoria_ntfy(p3, G - dt.timedelta(1), [dict(e0, uid=e0["uid"] + "x")]))], "[3]", "[]")
db.meta(p3, "promemoria", _json.dumps([])); p3.execute("UPDATE servizi SET promemoria=NULL"); p3.commit()
atteso("...generali tutti tolti: nessun allarme", [str(spesa.con_avvisi(p3, [dict(e0)])[0]["avvisi"])], "[]")
atteso("...JSON rovinato: valgono i predefiniti", [str(spesa.leggi_promemoria("{rotto"))], "None")
# disdetto con mesi ancora da pagare (preavviso): disdetto dal 9/1, paga il 9/12 e basta
O4, R4 = dt.date(2026, 11, 18), dt.date(2026, 12, 9)
p3.execute("DELETE FROM addebiti WHERE servizio_id=3"); p3.execute("DELETE FROM azioni_attese WHERE servizio_id=3")
p3.execute("UPDATE servizi SET stato='disdetto', ciclo='mese', prezzo=2.99, rinnovo=?, fine=?, pausa_fino=NULL, pausa_dal=NULL WHERE id=3",
           (R4.isoformat(), "2027-01-09")); p3.commit()
s4 = lambda: p3.execute("SELECT * FROM servizi WHERE id=3").fetchone()
fino = dt.date(2027, 6, 1)
atteso("disdetto con la fine dopo il rinnovo: paga i rinnovi prima della fine (fine al 9/1 o all'8/1)",
       [str(spesa.rinnovi_residui(s4(), O4, fino)), str(spesa.rinnovi_residui(dict(s4(), fine="2027-01-08"), O4, fino))],
       str([R4]), str([R4]))
atteso("...con la fine al giorno prima del rinnovo (il caso normale) niente",
       [str(spesa.rinnovi_residui(dict(s4(), fine="2026-12-08"), O4, fino))], "[]")
atteso("...«se non cambi niente» lo conta",
       [str([(x["giorno"], x["importo"]) for x in spesa.addebiti_senza({3: s4()}, O4, fino)])], str([(R4, 2.99)]))
P4 = logica.piano_attuale(p3, O4)
atteso("...anche «col piano», e resta «disdetto» (non «attivo») nei giorni pagati",
       [str([(x["giorno"], x["importo"]) for x in spesa.addebiti_piano(P4, O4) if x["sid"] == 3]),
        spesa.stati_piano(P4, O4, spesa.addebiti_piano(P4, O4))[3](dt.date(2026, 12, 15))],
       str([(R4, 2.99)]), "disdetto")
ev = logica.scadenze(p3, R4); p3.commit()
a = p3.execute("SELECT * FROM addebiti WHERE servizio_id=3").fetchall()
atteso("...il 9/12 si registra «residuo», non evitabile, senza «L'hai fatto?»",
       [str([(x["giorno"], x["importo"], x["origine"], x["evitabile"]) for x in a])] + [x for x in ev if x.startswith(s4()["nome"])],
       str([(R4.isoformat(), 2.99, "residuo", None)]))
logica.scadenze(p3, dt.date(2027, 1, 10)); p3.commit()
atteso("...e il 9/1 niente", [str(p3.execute("SELECT COUNT(*) FROM addebiti WHERE servizio_id=3").fetchone()[0])], "1")
# addebiti del piano dopo un periodo senza il servizio: si riattiva all'inizio del periodo,
# non continua il vecchio rinnovo (che cadrebbe nel periodo vuoto)
def piano_a_mano(s, dentro):
    per = [(O4 + dt.timedelta(30 * i), O4 + dt.timedelta(30 * i + 29)) for i in range(6)]
    return dict(servizi={3: s}, per=per, periodi=[dict(inizio=a, fine=b, voci=[dict(s=s, costo=2.99, stimato=False)] if i in dentro else [])
                                                   for i, (a, b) in enumerate(per)])
_s = lambda r: dict(s4(), stato="attivo", rinnovo=r.isoformat(), fine=None, pausa_fino=None, pausa_dal=None, offerta_fino=None, offerta_vincolo=0)
_g = lambda p: [str([x["giorno"] for x in spesa.addebiti_piano(p, O4) if x["sid"] == 3])]
atteso("piano: c'è, poi un periodo no, poi di nuovo: il secondo addebito all'inizio del terzo periodo",
       _g(piano_a_mano(_s(O4 + dt.timedelta(5)), {0, 2})), str([O4 + dt.timedelta(5), O4 + dt.timedelta(60)]))
atteso("...attivo ma non nel primo periodo: riattivato all'inizio del secondo, non al rinnovo",
       _g(piano_a_mano(_s(O4 + dt.timedelta(3)), {1})), str([O4 + dt.timedelta(30)]))
atteso("...periodi di fila: continua il rinnovo",
       _g(piano_a_mano(_s(O4 + dt.timedelta(5)), {0, 1})), str([O4 + dt.timedelta(5), logica.piu_mesi(O4 + dt.timedelta(5), 1)]))
R4 = spesa.calcola(p3, O4, dt.date(2026, 12, 1), dt.date(2027, 2, 28), P4, dict(servizi={3}))
c4 = R4["righe"][0]["celle"] if R4["righe"] else {}
atteso("...in Tabella gennaio dice per quali giorni: «finisce il 9» (dicembre intero: niente)",
       [str(c4.get("2027-01", {}).get(k)) for k in ("stato", "parte", "stato_senza", "parte_senza")] + [str(c4.get("2026-12", {}).get("parte"))],
       "disdetto", "finisce il 9", "disdetto", "finisce il 9", "None")
atteso("...parte_del_mese: dal 15, 10–20, mese intero None",
       [spesa.parte_del_mese("attivo", {"no": 14, "attivo": 17}, {"no": (dt.date(2027, 3, 1), dt.date(2027, 3, 14)), "attivo": (dt.date(2027, 3, 15), dt.date(2027, 3, 31))}, dt.date(2027, 3, 1), dt.date(2027, 3, 31)),
        spesa.parte_del_mese("pausa", {"attivo": 20, "pausa": 11}, {"attivo": (dt.date(2027, 3, 1), dt.date(2027, 3, 31)), "pausa": (dt.date(2027, 3, 10), dt.date(2027, 3, 20))}, dt.date(2027, 3, 1), dt.date(2027, 3, 31)),
        str(spesa.parte_del_mese("attivo", {"attivo": 31}, {"attivo": (dt.date(2027, 3, 1), dt.date(2027, 3, 31))}, dt.date(2027, 3, 1), dt.date(2027, 3, 31)))],
       "dal 15", "10–20", "None")
_n = lambda g: dt.date(2026, 11, g)
atteso("...i giorni prima dello storico e oltre il piano non contano: novembre dal 16 = «disdetto» e basta",
       [str(spesa.parte_del_mese("disdetto", {None: 15, "disdetto": 15}, {None: (_n(1), _n(15)), "disdetto": (_n(16), _n(30))}, _n(1), _n(30))),
        str(spesa.parte_del_mese("attivo", {"attivo": 20, "oltre": 10}, {"attivo": (_n(1), _n(20)), "oltre": (_n(21), _n(30))}, _n(1), _n(30))),
        str(spesa.parte_del_mese("disdetto", {None: 15, "disdetto": 2, "no": 13}, {None: (_n(1), _n(15)), "disdetto": (_n(16), _n(17)), "no": (_n(18), _n(30))}, _n(1), _n(30)))],
       "None", "None", "finisce il 17")

# --- pass di NOW e offerte ---------------------------------------------------
fpass = pathlib.Path(os.environ["PALINSESTO_DATI"]) / "pass.db"
k = db.apri(fpass)
atteso("pass: database nuovo, la migrazione si segna fatta anche senza servizi", [str(db.meta(k, "now_pass"))], "1")
k.execute("DELETE FROM meta WHERE chiave='now_pass'")
db.meta(k, "storico_dal", (D - dt.timedelta(30)).isoformat())
k.execute("INSERT INTO servizi (id, nome, ordine, stato, prezzo, ciclo, rinnovo) VALUES (40, 'NOW', 4, 'attivo', 7.49, 'mese', ?)",
          ((D + dt.timedelta(10)).isoformat(),))
k.execute("INSERT INTO provider (id, nome, servizio_id) VALUES (39, 'Now TV', 40)")
k.execute("INSERT INTO addebiti (servizio_id, giorno, importo, origine, registrato) VALUES (40, ?, 7.49, 'rinnovo', ?)",
          ((D - dt.timedelta(20)).isoformat(), D.isoformat()))
k.commit()
_meta = db.meta
def _rotta(c, chiave, valore=None):
    if chiave == "avviso_pass" and valore is not None:
        raise RuntimeError("interrotta")
    return _meta(c, chiave, valore)
db.meta = _rotta
try:
    db.migra_pass_now(k); interrotta = "no"
except RuntimeError:
    interrotta = "si"
db.meta = _meta
atteso("...interrotta a metà: niente resta fatto", [interrotta, str(sorted(r[0] for r in k.execute("SELECT nome FROM servizi"))),
       str(db.meta(k, "now_pass"))], "si", "['NOW']", "None")
k.close(); k = db.apri(fpass); k.close(); k = db.apri(fpass)          # rilanciata, e una seconda volta
sv = {r["nome"]: r for r in k.execute("SELECT * FROM servizi")}
ENT, CIN, SPO = (sv[n]["id"] for n in db.NOW_PASS)
atteso("...rilanciata: NOW diventa Entertainment (stesso id, stato e storico), nascono Cinema+Entertainment e Sport, una volta sola",
       [str(sorted(sv)), f"{ENT} {sv['NOW Entertainment']['stato']} {sv['NOW Entertainment']['solo_tipo']}",
        f"{sv['NOW Cinema+Entertainment']['livello_di']} {sv['NOW Cinema+Entertainment']['stato']} {sv['NOW Cinema+Entertainment']['prezzo']}",
        f"{sv['NOW Sport']['nel_piano']}", str(k.execute("SELECT COUNT(*) FROM addebiti WHERE servizio_id=40").fetchone()[0])],
       "['NOW Cinema+Entertainment', 'NOW Entertainment', 'NOW Sport']", "40 attivo tv", "40 mai None", "0", "1")

def titolo_pass(tid, nome, pronto, ore=None, episodi=0):
    tipo, n = tid.split(":")
    k.execute("INSERT INTO titoli (id, tipo, tmdb_id, titolo, durata, dettagli) VALUES (?,?,?,?,?,1)", (tid, tipo, int(n), nome, ore and int(ore * 60)))
    if tipo == "tv":
        k.execute("INSERT INTO stagioni (titolo_id, numero, episodi, uscita) VALUES (?,1,?,?)", (tid, episodi, pronto))
        for i in range(episodi):
            k.execute("INSERT INTO episodi VALUES (?,1,?,?,?,50)", (tid, i + 1, f"Ep {i + 1}", pronto))
    k.execute("INSERT INTO miei (titolo_id, aggiunto) VALUES (?,?)", (tid, D.isoformat()))
    k.execute("INSERT INTO disponibilita (titolo_id, provider_id, offerta, dal) VALUES (?,39,'flatrate',?)", (tid, (D - dt.timedelta(100)).isoformat()))
titolo_pass("movie:201", "Film su NOW", (D - dt.timedelta(30)).isoformat(), ore=2)
titolo_pass("tv:202", "Serie su NOW", (D - dt.timedelta(30)).isoformat(), episodi=6)
k.commit()
dove = lambda tid, **kw: sorted(logica.servizi_disponibili(k, tid, **kw).values())
atteso("pass: il film solo su Cinema+Entertainment, la serie su tutti e due",
       [str(dove("movie:201")), str(dove("tv:202"))], "['NOW Cinema+Entertainment']", "['NOW Cinema+Entertainment', 'NOW Entertainment']")
k.execute("INSERT INTO pass_titoli VALUES ('tv:202', ?, ?)", (CIN, D.isoformat()))
k.execute("INSERT INTO pass_titoli VALUES ('movie:201', ?, ?)", (ENT, D.isoformat()))
atteso("...scelta a mano: la serie che sta in Cinema, il film che basta Entertainment",
       [str(dove("tv:202")), str(dove("movie:201"))], "['NOW Cinema+Entertainment']", "['NOW Cinema+Entertainment', 'NOW Entertainment']")
k.execute("DELETE FROM pass_titoli")
k.execute("INSERT INTO correzioni VALUES ('tv:202', ?, ?)", (CIN, D.isoformat()))
atteso("...«non c'è davvero» sul livello Cinema: fuori, ma resta fra i grezzi (la correzione si può togliere)",
       [str(dove("tv:202")), str(dove("tv:202", grezzi=True))], "['NOW Entertainment']", "['NOW Cinema+Entertainment', 'NOW Entertainment']")
k.execute("DELETE FROM correzioni")
k.execute("INSERT INTO correzioni VALUES ('tv:202', ?, ?)", (ENT, D.isoformat()))
atteso("...«non c'è davvero» sul pass base vale anche per Cinema+Entertainment (stessi provider)", [str(dove("tv:202"))], "[]")
k.execute("DELETE FROM correzioni")
# appena migrato: Cinema+Entertainment senza prezzo, Entertainment attivo, solo serie
k.execute("UPDATE servizi SET stato='attivo', rinnovo=?, prezzo=7.49 WHERE id=?", ((D + dt.timedelta(10)).isoformat(), ENT))
k.execute("INSERT INTO servizi (nome, prezzo, stato) VALUES ('Altro', 6.99, 'mai')")
k.execute("DELETE FROM miei WHERE titolo_id='movie:201'"); k.commit()
pk = logica.piano(k, D, ore_mese=25)
atteso("...appena migrato (Cinema senza prezzo): resta Entertainment, nessun «Passa a»",
       [str(sorted({(n, a) for i, n, a in [(q["i"], x["s"]["nome"], x["azione"]) for q in pk["periodi"] for x in q["voci"]]})),
        str([a["testo"] for a in pk["azioni"] if a["s"]["id"] == CIN])],
       "[('NOW Entertainment', 'rinnova')]", "['Non ti serve nei prossimi sei mesi']")
k.execute("DELETE FROM servizi WHERE nome='Altro'")
k.execute("INSERT INTO miei (titolo_id, aggiunto) VALUES ('movie:201', ?)", (D.isoformat(),)); k.commit()
k.execute("UPDATE servizi SET stato='mai', rinnovo=NULL, prezzo=7.49 WHERE id=?", (ENT,))
k.execute("UPDATE servizi SET prezzo=11.99 WHERE id=?", (CIN,))
k.execute("UPDATE servizi SET stato='attivo', prezzo=34.99, rinnovo=? WHERE id=?", ((D + dt.timedelta(5)).isoformat(), SPO))
k.execute("DELETE FROM miei WHERE titolo_id='movie:201'"); k.commit()
pk = logica.piano(k, D, ore_mese=25)
voci = lambda p: [(q["i"], x["s"]["nome"], x["azione"]) for q in p["periodi"] for x in q["voci"]]
atteso("piano: solo serie su NOW -> Entertainment (7,49), mai Cinema; Sport fuori dal piano",
       [str(voci(pk)), str(SPO in pk["servizi"]), str(any(a["s"]["id"] == SPO for a in pk["azioni"])), f"{pk['spesa']:.2f}"],
       "[(0, 'NOW Entertainment', 'attiva')]", "False", "False", "7.49")
k.execute("INSERT INTO miei (titolo_id, aggiunto) VALUES ('movie:201', ?)", (D.isoformat(),)); k.commit()
pk = logica.piano(k, D, ore_mese=25)
per_periodo = {}
for i, n, a in voci(pk):
    if a != "pagato":
        per_periodo.setdefault(i, set()).add(n)
atteso("...serie + film: Cinema+Entertainment per tutti e due, mai due pass nello stesso periodo",
       [str(voci(pk)), str(max(len(v) for v in per_periodo.values())), f"{pk['spesa']:.2f}"],
       "[(0, 'NOW Cinema+Entertainment', 'attiva')]", "1", "11.99")
k.execute("UPDATE servizi SET stato='attivo', rinnovo=? WHERE id=?", ((D + dt.timedelta(20)).isoformat(), ENT))
k.execute("UPDATE miei SET stagioni_viste='1' WHERE titolo_id='tv:202'"); k.commit()
pk = logica.piano(k, D, ore_mese=25)
az = {a["s"]["nome"]: a["testo"] for a in pk["azioni"]}
atteso("...Entertainment attivo e un film: «Passa a Cinema+Entertainment», Entertainment si disdice",
       [az.get("NOW Cinema+Entertainment", ""), az.get("NOW Entertainment", "")],
       "Passa a NOW Cinema+Entertainment adesso, al posto di NOW Entertainment", "Disdici prima del 21 ott")
# offerta: prezzo scontato fino all'ultimo addebito scontato, poi pieno
k.execute("UPDATE servizi SET prezzo_offerta=3.49, offerta_fino=? WHERE id=?", ((D + dt.timedelta(51)).isoformat(), ENT)); k.commit()
se = k.execute("SELECT * FROM servizi WHERE id=?", (ENT,)).fetchone()
atteso("offerta: 3,49 fino all'ultimo addebito scontato, poi 7,49; primo rinnovo pieno dopo la fine",
       [f"{logica.prezzo_al(se, D + dt.timedelta(51))} {logica.prezzo_al(se, D + dt.timedelta(52))}",
        str(logica.primo_pieno(se, D)), str(logica.prezzo_mese(se, 9.0, D + dt.timedelta(90)))],
       "3.49 7.49", str(logica.piu_mesi(D + dt.timedelta(20), 2)), "(7.49, False)")
atteso("...«se non cambi niente» conta 3,49 e poi 7,49",
       [str([(x["giorno"].isoformat(), x["importo"]) for x in spesa.addebiti_senza({ENT: se}, D, D + dt.timedelta(81))])],
       str([((D + dt.timedelta(20)).isoformat(), 3.49), (logica.piu_mesi(D + dt.timedelta(20), 1).isoformat(), 3.49),
            (logica.piu_mesi(D + dt.timedelta(20), 2).isoformat(), 7.49)]))
ev = logica.scadenze(k, logica.piu_mesi(D + dt.timedelta(20), 2) - dt.timedelta(5)); k.commit()
atteso("...una settimana prima del primo rinnovo pieno arriva l'avviso", [x for x in ev if "offerta" in x],
       "NOW Entertainment: l'offerta finisce, dal rinnovo del 21/12/2026 paghi 7,49 € invece di 3,49 €")
imp = k.execute("SELECT importo FROM addebiti WHERE servizio_id=? AND giorno=?", (ENT, (D + dt.timedelta(20)).isoformat())).fetchone()
atteso("...l'addebito registrato è quello scontato", [str(imp and imp[0])], "3.49")
# vincolo: i mesi dell'offerta sono già spesi, e finché dura non si cambia pass
k.execute("UPDATE servizi SET rinnovo=?, offerta_fino=?, offerta_vincolo=1 WHERE id=?",
          ((D + dt.timedelta(20)).isoformat(), (D + dt.timedelta(110)).isoformat(), ENT)); k.commit()
pk = logica.piano(k, D, ore_mese=25)
se = k.execute("SELECT * FROM servizi WHERE id=?", (ENT,)).fetchone()
az = {a["s"]["nome"]: a["testo"] for a in pk["azioni"]}
rinvii = [r["motivo"] for q in pk["periodi"] for r in q["rinvii"] if r["s"]["id"] == CIN]
atteso("vincolo: Entertainment già pagato fino alla fine del vincolo, Cinema aspetta, disdetta al primo rinnovo pieno",
       [str(pk["pagato_iniziale"][ENT]), str(any(n == "NOW Cinema+Entertainment" and a != "pagato" and i < 3 for i, n, a in voci(pk))),
        rinvii[0] if rinvii else "", az.get("NOW Entertainment", "")],
       str(logica.vincolo_fino(se, D)), "False", "aspetta: NOW Entertainment è vincolato fino al",
       f"Disdici prima del {logica.breve(logica.primo_pieno(se, D))}")
ca = spesa.addebiti_piano(pk, D)
atteso("...«col piano» i mesi vincolati si pagano lo stesso, al prezzo scontato",
       [str([(x["giorno"].isoformat(), x["importo"]) for x in ca if x["sid"] == ENT and x.get("vincolo")])],
       str([(logica.piu_mesi(D + dt.timedelta(20), m).isoformat(), 3.49) for m in range(3)]))
k.execute("UPDATE servizi SET rinnovo=? WHERE id=?", ((D + dt.timedelta(5)).isoformat(), SPO))
k.execute("DELETE FROM addebiti WHERE servizio_id=?", (SPO,)); k.commit()     # il giro di prima li aveva gia' registrati
rk = spesa.calcola(k, D, D, D + dt.timedelta(60), pk, {})
sport = [r for r in rk["righe"] if r["s"]["id"] == SPO]
atteso("Sport: in Spesa, con il suo addebito anche «col piano»",
       [str(bool(sport)), str([(x["giorno"].isoformat(), x["importo"]) for x in rk["carichi"] if x["sid"] == SPO])],
       "True", str([((D + dt.timedelta(5)).isoformat(), 34.99), (logica.piu_mesi(D + dt.timedelta(5), 1).isoformat(), 34.99)]))
k.close()

# --- offerte vincolate da valutare --------------------------------------------
v = db.apri(pathlib.Path(os.environ["PALINSESTO_DATI"]) / "offerte.db")
db.meta(v, "storico_dal", (D - dt.timedelta(30)).isoformat())
for sid, nome in ((1, "Pieno"), (2, "Poco")):
    v.execute("INSERT INTO servizi (id, nome, stato, prezzo, ciclo) VALUES (?,?,'mai',10.0,'mese')", (sid, nome))
    v.execute("INSERT INTO provider (id, nome, servizio_id) VALUES (?,?,?)", (sid, nome, sid))
def serie_v(n, sid, episodi):
    tid = f"tv:{n}"
    v.execute("INSERT INTO titoli (id, tipo, tmdb_id, titolo, dettagli) VALUES (?,?,?,?,1)", (tid, "tv", n, f"Serie {n}"))
    v.execute("INSERT INTO stagioni (titolo_id, numero, episodi, uscita) VALUES (?,1,?,?)", (tid, episodi, (D - dt.timedelta(60)).isoformat()))
    for i in range(episodi):
        v.execute("INSERT INTO episodi VALUES (?,1,?,?,?,50)", (tid, i + 1, f"Ep {i + 1}", (D - dt.timedelta(60)).isoformat()))
    v.execute("INSERT INTO miei (titolo_id, aggiunto) VALUES (?,?)", (tid, D.isoformat()))
    v.execute("INSERT INTO disponibilita (titolo_id, provider_id, offerta, dal) VALUES (?,?,'flatrate',?)", (tid, sid, (D - dt.timedelta(100)).isoformat()))
for n in range(301, 306):
    serie_v(n, 1, 40)                                 # ~166 ore: tutti i 6 periodi e oltre
serie_v(310, 2, 6)                                    # 5 ore: un periodo
v.execute("INSERT INTO stati_servizi VALUES (1, ?, 'attivo')", ((D - dt.timedelta(30)).isoformat(),))
v.execute("INSERT INTO stati_servizi VALUES (2, ?, 'no')", ((D - dt.timedelta(30)).isoformat(),))
ins = lambda sid, prezzo, mesi, fino=None: v.execute(
    "INSERT INTO offerte_disponibili (servizio_id, prezzo, mesi, attivabile_fino, creata) VALUES (?,?,?,?,?)", (sid, prezzo, mesi, fino, D.isoformat()))
ins(1, 5.0, 6); ins(2, 5.0, 6); ins(1, 5.0, 12); ins(2, 1.0, 3, (D - dt.timedelta(1)).isoformat())
v.commit()
pv = logica.piano(v, D, 25, ancora=logica.ancora_piano(v, D))
esiti = lambda stima: [(x["o"]["servizio_id"], x["o"]["mesi"], x["esito"]) for x in logica.valuta_offerte(v, D, pv, stima)]
e1 = logica.valuta_offerte(v, D, pv, "prudente")
atteso("offerte: usato tutti i mesi -> conviene; mai nel piano (ore piene) -> no; scaduta non valutata; 12 mesi prudente -> no",
       [str(esiti("prudente")), f"{pv['spesa']:.2f}", str([(x["con"], x["senza"], x["soglia"]) for x in e1 if x["esito"] in ("conviene", "no")])],
       "[(2, 3, 'scaduta'), (1, 6, 'conviene'), (1, 12, 'no'), (2, 6, 'no')]", "60.00", "[(40.0, 60.0, 3), (70.0, 60.0, 6), (90.0, 60.0, 3)]")
atteso("...12 mesi: dalle abitudini (sempre attivo finora) e col piano allungato -> conviene",
       [str([e for e in esiti("abitudini") if e[1] == 12]), str([e for e in esiti("lungo") if e[1] == 12])],
       "[(1, 12, 'conviene')]", "[(1, 12, 'conviene')]")
b = logica.piano(v, D, 25, ancora=logica.ancora_piano(v, D), ipotesi={1: logica.piu_mesi(D, 6) - dt.timedelta(1)})
atteso("...nell'ipotesi il servizio vincolato non costa in nessun periodo, anche dopo l'ottimizzazione; niente scritto in azioni_attese",
       [str(sum(x["costo"] for q in b["periodi"] for x in q["voci"] if x["s"]["id"] == 1)),
        str(v.execute("SELECT COUNT(*) FROM azioni_attese").fetchone()[0])], "0", "0")
db.meta(v, "piano_ancora", (D - dt.timedelta(400)).isoformat()); v.commit()      # ancora fissata piu' di un anno fa
pvo = logica.piano(v, D, 25, ancora=logica.ancora_piano(v, D))
lungo12 = [x for x in logica.valuta_offerte(v, D, pvo, "lungo") if x["o"]["mesi"] == 12]
atteso("...piano allungato con un'ancora vecchia: i periodi si contano da quello in corso, non dall'ancora",
       [lungo12[0]["nota"][:19] if lungo12 else ""], "piano di 13 periodi")
db.meta(v, "piano_ancora", D.isoformat())
v.execute("UPDATE servizi SET stato='attivo', rinnovo=?, pausa_fino=? WHERE id=2", ((D + dt.timedelta(5)).isoformat(), (D + dt.timedelta(40)).isoformat()))
v.execute("INSERT INTO servizi (id, nome, stato, prezzo, ciclo, livello_di) VALUES (3, 'Pieno+', 'mai', 12.0, 'mese', 1)")
v.execute("UPDATE servizi SET stato='attivo', rinnovo=?, prezzo_offerta=5, offerta_fino=?, offerta_vincolo=1 WHERE id=1",
          ((D + dt.timedelta(10)).isoformat(), (D + dt.timedelta(200)).isoformat()))
ins(3, 8.0, 12); v.commit()
pv = logica.piano(v, D, 25, ancora=logica.ancora_piano(v, D))
ee = {(x["o"]["servizio_id"], x["o"]["mesi"]): (x["esito"], x.get("chi")) for x in logica.valuta_offerte(v, D, pv, "prudente")}
atteso("...non si valutano: altro livello vincolato (si aspetta la fine), pausa chiesta, vincolo proprio",
       [str(ee.get((3, 12))), str(ee.get((2, 6))), str(ee.get((1, 6)))],
       "('vincolato', 'Pieno')", "('pausa', 'Poco')", "('vincolato', 'Pieno')")
s2 = dict(v.execute("SELECT * FROM servizi WHERE id=2").fetchone(), pausa_fino=None, rinnovo=D.isoformat())
atteso("...il giorno del rinnovo (già addebitato pieno) l'offerta parte dal rinnovo dopo",
       [str(logica.inizio_offerta(s2, D))], str(logica.piu_mesi(D, 1)))
v.close()

# per prova_web.py: due addebiti evitabili nel database che serve la pagina di prova
sid_web = c.execute("SELECT id FROM servizi ORDER BY id LIMIT 1").fetchone()[0]
c.executemany("INSERT OR IGNORE INTO addebiti (servizio_id, giorno, importo, origine, evitabile, registrato) VALUES (?,?,9.99,'rinnovo','Disdici prima del rinnovo',?)",
              [(sid_web, (dt.date.today() - dt.timedelta(days=k)).isoformat(), D.isoformat()) for k in (1, 2)])
# «Non attivarlo»: un servizio escluso non si paga piu', ma cio' che e' pagato si usa
fe = pathlib.Path(os.environ["PALINSESTO_DATI"]) / "esclusi.db"
x1 = db.apri(fe)
x1.execute("DELETE FROM servizi")
for sid, nome, prezzo in ((1, "Alfa", 5.0), (2, "Beta", 8.0)):
    x1.execute("INSERT INTO servizi (id, nome, prezzo, ordine) VALUES (?,?,?,?)", (sid, nome, prezzo, sid))
    x1.execute("INSERT OR REPLACE INTO provider (id, nome, servizio_id) VALUES (?,?,?)", (900 + sid, nome, sid))
for n, prov_ in ((1, (901,)), (2, (901, 902))):
    x1.execute("INSERT INTO titoli (id, tipo, tmdb_id, titolo, durata, dettagli) VALUES (?, 'movie', ?, ?, 600, 1)", (f"movie:{n}", n, f"Film {n}"))
    x1.execute("INSERT INTO miei (titolo_id, aggiunto) VALUES (?,?)", (f"movie:{n}", D.isoformat()))
    for q in prov_:
        x1.execute("INSERT INTO disponibilita (titolo_id, provider_id, offerta, dal) VALUES (?,?,'flatrate',?)", (f"movie:{n}", q, D.isoformat()))
x1.commit()
pes = lambda: logica.piano(x1, D, ore_mese=25)
def voci_e(p): return str([(q["i"], x["s"]["nome"], x["azione"], [y["t"]["titolo"] for y in x["titoli"]]) for q in p["periodi"] for x in q["voci"]])
def mette(**kw):
    x1.execute(f"UPDATE servizi SET {', '.join(k + '=?' for k in kw)} WHERE id=1", tuple(kw.values())); x1.commit()
prima_e = pes()
atteso("esclusi: senza esclusioni il piano attiva Alfa per tutti e due i film", [voci_e(prima_e)], "[(0, 'Alfa', 'attiva', ['Film 1', 'Film 2'])]")
mette(escluso=1); pe = pes()
atteso("...escluso Alfa: il film che sta anche su Beta passa a Beta, l'altro e' fuori dal piano col motivo",
       [voci_e(pe), str([(v["t"]["titolo"], v["perche"]) for v in pe["esclusi"]]), str(len(pe["oltre"]))],
       "[(0, 'Beta', 'attiva', ['Film 2'])]", "[('Film 1', 'hai escluso Alfa')]", "0")
ce = {x["s"]["nome"]: x for x in logica.consigli(x1, D, pe["azioni"])}
atteso("...il consiglio non dice piu' di abbonarsi, l'altro si'", [ce["Alfa"]["verdetto"], ce["Beta"]["verdetto"]], "escluso", "attiva")
atteso("...niente «Attiva Alfa» nel calendario", [str(sorted({e["titolo"] for e in logica.promemoria(x1, D, pe)}))], "['Attiva Beta', 'Disdici Beta']")
mette(stato="attivo", rinnovo=iso(25)); pe = pes()
atteso("...escluso ma pagato per 25 giorni: si usa adesso, senza rinnovo, e l'azione e' disdire",
       [voci_e(pe), f"{pe['spesa']:.2f}", next(a["tipo"] for a in pe["azioni"] if a["s"]["id"] == 1),
        next(x["verdetto"] for x in logica.consigli(x1, D, pe["azioni"]) if x["s"]["id"] == 1)],
       "[(0, 'Alfa', 'pagato', ['Film 1', 'Film 2'])]", "0.00", "disdici", "disdici")
mette(pausa_durate="30x3"); pe = pes()
atteso("...se concede la pausa, si mette in pausa", [next(a["tipo"] for a in pe["azioni"] if a["s"]["id"] == 1)], "pausa")
mette(pausa_durate=None, ciclo="anno", rinnovo=iso(100)); pe = pes()
atteso("...un annuale escluso si disdice prima del rinnovo, anche nel calendario",
       [str([(a["tipo"], a["quando"].isoformat()) for a in pe["azioni"] if a["s"]["id"] == 1]),
        str([(e["titolo"], e["giorno"].isoformat()) for e in logica.promemoria(x1, D, pe) if "Alfa" in e["titolo"]])],
       f"[('disdici', '{iso(100)}')]", f"[('Disdici Alfa', '{iso(99)}')]")
mette(ciclo="mese", stato="mai", rinnovo=None)
x1.execute("INSERT INTO offerte_disponibili (servizio_id, prezzo, mesi, creata) VALUES (1, 2, 12, ?)", (iso(0),)); x1.commit()
atteso("...un'offerta su un servizio escluso non si valuta", [str([o["esito"] for o in logica.valuta_offerte(x1, D, pes())])], "['escluso']")
mette(escluso=0)
atteso("...rimesso: il piano torna quello di prima", [voci_e(pes()), f"{pes()['spesa']:.2f}"], voci_e(prima_e), f"{prima_e['spesa']:.2f}")

c.commit()
# per prova_web.py: gli arrivi sono contati dal giro finto (d50), la pagina dalla data
# vera; spostati dello stesso scarto restano futuri qualunque giorno si collaudi
c.execute("UPDATE in_arrivo SET data=date(data, ?)", (f"{(dt.date.today() - d50).days:+d} days",))
# per prova_web.py: un film su NOW, per la scelta del pass nella scheda
c.execute("INSERT OR IGNORE INTO titoli (id, tipo, tmdb_id, titolo, durata, dettagli, aggiornato) VALUES ('movie:3','movie',3,'Film su NOW',100,1,?)",
          (dt.datetime.now().isoformat(),))
c.execute("INSERT OR IGNORE INTO disponibilita (titolo_id, provider_id, offerta, dal) VALUES ('movie:3',39,'flatrate',?)", (D.isoformat(),))
c.commit()

print(f"\n{'TUTTO OK' if not ERRORI else f'{len(ERRORI)} CASI SBAGLIATI'} — database in {db.DATI}")
sys.exit(1 if ERRORI else 0)
