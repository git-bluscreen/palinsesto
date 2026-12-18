"""Quanto costano gli abbonamenti, mese per mese: quanto si e' speso davvero
e quanto si spendera', col piano o senza cambiare niente.

- Lo STORICO comincia il giorno in cui e' arrivata questa versione (meta
  «storico_dal»): prima non c'e' niente da leggere, e non si inventa. Un addebito
  si registra quando passa la data di un rinnovo, quando finisce una pausa,
  quando si segna un'attivazione o una ripresa.
- EVITABILE: un addebito arrivato dopo che il piano chiedeva di disdire, di
  mettere in pausa o di prolungarla prima di quel giorno. Palinsesto chiede
  «L'hai fatto?»: «sì, ho pagato» lo conferma, «no» lo toglie dai conti (vuol dire
  che Abbonamenti non era aggiornato).
- PREVISIONE: dopo oggi due conti. «Col piano» segue i mesi da pagare del piano
  (fin dove arriva: sei periodi di 30 giorni); «se non cambi niente» lascia
  rinnovare cio' che oggi e' attivo, e le pause ripartire. Ai prezzi di oggi.
- DISDETTO CON MESI DA PAGARE (preavviso, vincolo): un servizio disdetto paga
  ancora i rinnovi che cadono prima della sua fine. Non sono evitabili: la
  disdetta e' gia' fatta. Con la fine al giorno prima del rinnovo (il caso
  normale) non ce n'e' nessuno.
- PROMEMORIA delle scadenze del piano (disdici, pausa, proroga): giorni prima
  e canali (calendario, ntfy) dalle Impostazioni, con eccezioni per servizio.
"""
import calendar, datetime as dt, json

import db, logica
from logica import data, iso, piu_mesi

AZIONI_EVITABILI = ("disdici", "pausa", "proroga")
MESI_MAX = 24                  # quanti mesi al massimo in una pagina
CAUSE_MAX = 200
# giorni prima della scadenza, calendario, ntfy
PROMEMORIA = [(15, True, False), (7, True, True), (2, True, True), (0, True, True)]
GIORNI_PROMEMORIA_MAX = 60
STATI = {"attivo": "attivo", "pausa": "in pausa", "disdetto": "disdetto, ancora utile", "no": "non abbonato"}
MESI = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto",
        "settembre", "ottobre", "novembre", "dicembre"]


def storico_dal(c):
    return data(db.meta(c, "storico_dal")) or dt.date.today()


def ciclo_mesi(s):
    return 12 if s["ciclo"] == "anno" else 1


def stato_del_giorno(s, oggi):
    if s["stato"] == "attivo":
        return "pausa" if logica.in_pausa(s, oggi) else "attivo"
    if s["stato"] == "disdetto" and s["fine"] and data(s["fine"]) >= oggi:
        return "disdetto"
    return "no"


# --- storico ------------------------------------------------------------------
def registra_stati(c, oggi):
    """Una riga in `stati_servizi` per ogni servizio il cui stato e' cambiato."""
    for s in c.execute("SELECT * FROM servizi").fetchall():
        st = stato_del_giorno(s, oggi)
        r = c.execute("SELECT stato FROM stati_servizi WHERE servizio_id=? AND dal<=? ORDER BY dal DESC LIMIT 1",
                      (s["id"], iso(oggi))).fetchone()
        if not r or r[0] != st:
            c.execute("INSERT OR REPLACE INTO stati_servizi VALUES (?,?,?)", (s["id"], iso(oggi), st))


def registra_addebito(c, s, giorno, origine, oggi):
    """Registra un addebito del giorno `giorno` (una volta sola). Se il piano
    chiedeva di evitarlo, e' «evitabile» e nasce l'evento «L'hai fatto?».
    Ritorna il testo dell'evento nuovo, o None."""
    if giorno < storico_dal(c) or giorno > oggi:
        return None
    evitabile = None
    if origine in ("rinnovo", "ripartenza"):
        a = c.execute("SELECT * FROM azioni_attese WHERE servizio_id=?", (s["id"],)).fetchone()
        if a and a["tipo"] in AZIONI_EVITABILI and a["entro"] <= iso(giorno) and a["calcolata"] <= iso(giorno):
            evitabile = a["testo"]
    cur = c.execute("""INSERT OR IGNORE INTO addebiti (servizio_id, giorno, importo, origine, evitabile, registrato)
                       VALUES (?,?,?,?,?,?)""", (s["id"], iso(giorno), logica.prezzo_al(s, giorno), origine, evitabile,
                                                 dt.datetime.now().isoformat(timespec="seconds")))
    if not cur.rowcount or not evitabile:
        return None
    pr = logica.prezzo_al(s, giorno)
    prezzo = f" ({pr:.2f} €)".replace(".", ",") if pr else ""
    t = (f"{s['nome']} si è rinnovato il {giorno.strftime('%d/%m/%Y')}{prezzo}, ma il piano diceva: «{evitabile}». "
         "L'hai fatto? Rispondi in Palinsesto, pagina Spesa")
    return t if logica.evento(c, f"evitabile:{s['id']}:{iso(giorno)}", "rinnovo", t, oggi, servizio_id=s["id"]) else None


def da_confermare(c):
    return c.execute("""SELECT a.*, s.nome, s.logo FROM addebiti a JOIN servizi s ON s.id=a.servizio_id
                        WHERE a.evitabile IS NOT NULL AND a.esito IS NULL ORDER BY a.giorno""").fetchall()


def ricorda_azioni(c, p, oggi):
    """Le azioni del piano che evitano un addebito, con la scadenza: servono a
    riconoscere un addebito evitabile quando arriva. `calcolata` resta la prima
    volta che il piano le ha chieste."""
    voluti = {a["s"]["id"]: (a["tipo"], iso(a["quando"]), a["testo"]) for a in p["azioni"]
              if a["tipo"] in AZIONI_EVITABILI and a.get("quando")}
    ci_sono = {r["servizio_id"]: r for r in c.execute("SELECT * FROM azioni_attese")}
    cambiato = False
    for sid in set(ci_sono) - set(voluti):
        c.execute("DELETE FROM azioni_attese WHERE servizio_id=?", (sid,)); cambiato = True
    for sid, (tipo, entro, testo) in voluti.items():
        r = ci_sono.get(sid)
        if r and (r["tipo"], r["entro"], r["testo"]) == (tipo, entro, testo):
            continue
        calcolata = r["calcolata"] if r and (r["tipo"], r["entro"]) == (tipo, entro) else iso(oggi)
        c.execute("INSERT OR REPLACE INTO azioni_attese VALUES (?,?,?,?,?)", (sid, tipo, entro, testo, calcolata))
        cambiato = True
    if cambiato:
        c.commit()


def causa(c, testo):
    """Un motivo per cui la previsione puo' essere cambiata (si mostra in Spesa)."""
    c.execute("INSERT INTO cause (quando, testo) VALUES (?,?)", (dt.datetime.now().isoformat(timespec="seconds"), testo[:200]))
    c.execute("DELETE FROM cause WHERE id <= (SELECT MAX(id) FROM cause) - ?", (CAUSE_MAX,))


# --- previsioni ---------------------------------------------------------------
def rinnovi_residui(s, dal, al):
    """I giorni dei rinnovi che un servizio disdetto paga ancora fra `dal` e `al`:
    quelli prima della fine. Il 2 dicembre con la fine al 1 o al 2 gennaio si
    paga; il 2 gennaio no (quel giorno il servizio finisce)."""
    if s["stato"] != "disdetto" or not s["fine"] or not s["rinnovo"]:
        return []
    fine, d, out = data(s["fine"]), data(s["rinnovo"]), []
    while d < fine and d <= al:
        if d >= dal:
            out.append(d)
        d = piu_mesi(d, ciclo_mesi(s))
    return out


def addebiti_residui(serv, oggi, al):
    """Gli addebiti futuri dei disdetti con mesi ancora da pagare (uguali in tutti e due gli scenari)."""
    return [dict(sid=s["id"], giorno=d, importo=logica.prezzo_al(s, d), stimato=logica.prezzo_al(s, d) is None, residuo=True,
                 fino=piu_mesi(d, ciclo_mesi(s)) - dt.timedelta(days=1))
            for s in serv.values() for d in rinnovi_residui(s, oggi, al)]


def addebiti_piano(p, oggi):
    """Gli addebiti che il piano fa pagare, con il giorno: per un servizio che si
    rinnova, il suo giorno di rinnovo; per uno da attivare, l'inizio del periodo
    (o oggi). La somma e' la spesa del piano."""
    prossimo = {}
    out = []
    for sid, s in p["servizi"].items():
        if s["stato"] == "attivo":
            if logica.pausa_chiesta(s, oggi):
                prossimo[sid] = data(s["pausa_fino"])
            elif s["rinnovo"]:
                prossimo[sid] = data(s["rinnovo"])
            vf = logica.vincolo_fino(s, oggi)
            if vf and sid in prossimo:
                # i mesi vincolati si pagano comunque (il piano li conta gia' spesi): uno per rinnovo
                d = max(prossimo[sid], oggi)
                while d <= min(data(s["offerta_fino"]), p["per"][-1][1]):
                    nxt = piu_mesi(d, ciclo_mesi(s))
                    out.append(dict(sid=sid, giorno=d, importo=logica.prezzo_al(s, d), stimato=logica.prezzo_al(s, d) is None,
                                    fino=nxt - dt.timedelta(days=1), vincolo=True))
                    d = nxt
                prossimo[sid] = d
    prima = set(prossimo)                          # servizi nel periodo precedente (all'inizio: quelli attivi)
    for q in p["periodi"]:
        for x in q["voci"]:
            if x["costo"] <= 0:
                continue
            s = x["s"]; sid = s["id"]
            d = prossimo.get(sid)
            # continua un rinnovo solo se il servizio c'era nel periodo prima o se il rinnovo
            # cade in questo periodo: dopo un periodo senza, si riattiva all'inizio del periodo
            if (not d or d > q["fine"] or (q["inizio"] - d).days >= logica.PIANO_GIORNI
                    or (d < q["inizio"] and sid not in prima)):
                d = max(q["inizio"], oggi)        # da attivare: non continua un rinnovo
            d = max(d, oggi)
            prossimo[sid] = piu_mesi(d, ciclo_mesi(s))
            out.append(dict(sid=sid, giorno=d, importo=round(x["costo"], 2), stimato=x["stimato"],
                            fino=prossimo[sid] - dt.timedelta(days=1)))
        prima = {x["s"]["id"] for x in q["voci"]}
    return out + addebiti_residui(p["servizi"], oggi, p["per"][-1][1])


def addebiti_senza(serv, oggi, al):
    """Gli addebiti se non cambi niente: cio' che e' attivo si rinnova, le pause ripartono."""
    out = []
    for s in serv.values():
        if s["stato"] != "attivo":
            continue
        d = data(s["pausa_fino"]) if logica.pausa_chiesta(s, oggi) else data(s["rinnovo"])
        while d and d <= al:
            if d >= oggi:
                out.append(dict(sid=s["id"], giorno=d, importo=logica.prezzo_al(s, d), stimato=logica.prezzo_al(s, d) is None))
            d = piu_mesi(d, ciclo_mesi(s))
    return out + addebiti_residui(serv, oggi, al)


def stato_senza(s, oggi, g):
    if s["stato"] == "attivo":
        if logica.pausa_chiesta(s, oggi) and g < data(s["pausa_fino"]) and not (s["pausa_dal"] and g < data(s["pausa_dal"])):
            return "pausa"
        return "attivo"
    if s["stato"] == "disdetto" and s["fine"] and g <= data(s["fine"]):
        return "disdetto"
    return "no"


def stati_piano(p, oggi, carichi):
    """{sid: funzione giorno -> stato} secondo il piano, fino alla sua fine."""
    pause = {}
    for a in p["azioni"]:
        s = a["s"]
        if a["tipo"] == "pausa" and a.get("fino"):
            pause.setdefault(s["id"], []).append((a["quando"], a["fino"]))
    for sid, s in p["servizi"].items():
        if logica.pausa_chiesta(s, oggi):
            pause.setdefault(sid, []).append((data(s["pausa_dal"]) if s["pausa_dal"] else oggi, data(s["pausa_fino"])))
    coperture = {}
    for x in carichi:
        if x.get("residuo") or "fino" not in x:
            continue                               # disdetto, gia' coperto fino alla fine; o fuori dal piano
        coperture.setdefault(x["sid"], []).append((x["giorno"], x["fino"]))
    fine_piano = p["per"][-1][1]

    def fa(sid):
        s = p["servizi"][sid]
        pagato = p["pagato_iniziale"].get(sid)

        def st(g):
            if g > fine_piano:
                return None
            if any(a <= g <= b for a, b in coperture.get(sid, [])):
                return "attivo"
            if any(a <= g < b for a, b in pause.get(sid, [])):
                return "pausa"
            if pagato and g <= pagato:
                return "disdetto" if s["stato"] == "disdetto" else "attivo"
            return "no"
        return st
    return {sid: fa(sid) for sid in p["servizi"]}


def mesi_tra(dal, al):
    m, out = dal.replace(day=1), []
    while m <= al and len(out) < MESI_MAX:
        out.append(m)
        m = piu_mesi(m, 1)
    return out


def fine_mese(m):
    return m.replace(day=calendar.monthrange(m.year, m.month)[1])


def parte_del_mese(st, conta, giorni, a, b):
    """Se lo stato mostrato in una casella non copre tutti i giorni noti di [a, b]:
    per quali giorni vale («fino al 2», «dal 15», «10–20»; un disdetto che finisce
    nel mese: «finisce il 2»). None se li copre tutti. I giorni non registrati
    (prima dello storico) e quelli oltre il piano non contano: non dicono che lo
    stato cambia, solo che non si sa."""
    if st not in ("attivo", "pausa", "disdetto"):
        return None
    noti = [x for x in conta if x not in (None, "oltre")]
    if conta[st] == sum(conta[x] for x in noti):
        return None
    da = min(giorni[x][0] for x in noti)
    al = max(giorni[x][1] for x in noti)
    primo, ultimo = giorni[st]
    if primo == da:
        return f"finisce il {ultimo.day}" if st == "disdetto" else f"fino al {ultimo.day}"
    if ultimo == al:
        return f"dal {primo.day}"
    return f"{primo.day}–{ultimo.day}"


def calcola(c, oggi, dal, al, p, filtri):
    """Tutto cio' che serve alla pagina Spesa per l'intervallo [dal, al].
    `filtri`: servizi (insieme di id, vuoto = tutti), stati (stati di oggi), solo_spesa, vista."""
    inizio_storico = storico_dal(c)
    tutti = {s["id"]: s for s in c.execute("SELECT * FROM servizi ORDER BY seguito DESC, ordine, nome")}
    registrati = c.execute("""SELECT * FROM addebiti WHERE giorno BETWEEN ? AND ? AND (esito IS NULL OR esito != 'annullato')
                              ORDER BY giorno""", (iso(dal), iso(al))).fetchall()
    carichi = addebiti_piano(p, oggi)
    # chi il piano non considera (solo spesa): anche «col piano» continua come oggi
    fuori = {sid: s for sid, s in tutti.items() if s["seguito"] and not s["nel_piano"]}
    carichi += [x for x in addebiti_senza(fuori, oggi, al) if x["giorno"] <= p["per"][-1][1]]
    fine_piano = p["per"][-1][1]
    senza = addebiti_senza(tutti, oggi, al)
    gia = {(r["servizio_id"], r["giorno"]) for r in registrati}
    # un addebito di oggi gia' registrato non si conta anche come previsto
    carichi_vis = [x for x in carichi if dal <= x["giorno"] <= al and (x["sid"], iso(x["giorno"])) not in gia]
    senza_vis = [x for x in senza if dal <= x["giorno"] <= al and (x["sid"], iso(x["giorno"])) not in gia
                 and x["giorno"] >= oggi]
    st_piano = stati_piano(p, oggi, carichi)
    storia = {}
    for r in c.execute("SELECT * FROM stati_servizi ORDER BY dal"):
        storia.setdefault(r["servizio_id"], []).append((data(r["dal"]), r["stato"]))

    def stato_passato(sid, g):
        if g < inizio_storico:
            return None
        st = None
        for d, x in storia.get(sid, []):
            if d <= g:
                st = x
        return st

    def stato_giorno(sid, g, scenario):
        """Lo stato di un servizio in un giorno: dallo storico fino a oggi (None =
        non registrato), poi secondo lo scenario. Col piano, oltre la sua fine: «oltre»."""
        s = tutti[sid]
        if g <= oggi:
            x = stato_passato(sid, g)
            return stato_del_giorno(s, oggi) if x is None and g == oggi else x
        if scenario == "piano":
            x = st_piano[sid](g) if sid in st_piano else None
            return x if x is not None else ("oltre" if g > fine_piano else stato_senza(s, oggi, g))
        return stato_senza(s, oggi, g)

    mesi = mesi_tra(dal, al)
    if mesi:
        al = min(al, fine_mese(mesi[-1]))
    if filtri.get("vista") == "speso":
        mesi = [m for m in mesi if m <= oggi]
    elif filtri.get("vista") == "previsto":
        mesi = [m for m in mesi if fine_mese(m) >= oggi]
    chiavi = [m.strftime("%Y-%m") for m in mesi]

    righe = []
    for sid, s in tutti.items():
        if filtri.get("servizi") and sid not in filtri["servizi"]:
            continue
        if not filtri.get("servizi") and not s["seguito"] and not any(r["servizio_id"] == sid for r in registrati):
            continue
        st_oggi = stato_del_giorno(s, oggi)
        if filtri.get("stati") and st_oggi not in filtri["stati"]:
            continue
        celle = {}
        for m, k in zip(mesi, chiavi):
            a, b = max(m, dal), min(fine_mese(m), al)
            conta = {"piano": {}, "senza": {}}
            giorni = {"piano": {}, "senza": {}}          # stato -> (primo, ultimo) giorno nel mese
            g = a
            while g <= b:
                for scen, n in conta.items():
                    x = stato_giorno(sid, g, scen)
                    n[x] = n.get(x, 0) + 1
                    giorni[scen][x] = (giorni[scen].get(x, (g, g))[0], g)
                g += dt.timedelta(days=1)
            # lo stato del mese: il piu' «costoso» che c'e' almeno un giorno
            dom = lambda n: next((x for x in ("attivo", "disdetto", "pausa", "no", "oltre") if x in n), None)
            stato, stato_s = dom(conta["piano"]), dom(conta["senza"])
            oltre = stato == "oltre"
            speso = [r for r in registrati if r["servizio_id"] == sid and r["giorno"][:7] == k]
            piano_m = [x for x in carichi_vis if x["sid"] == sid and x["giorno"].strftime("%Y-%m") == k]
            senza_m = [x for x in senza_vis if x["sid"] == sid and x["giorno"].strftime("%Y-%m") == k]
            celle[k] = dict(stato=stato, stato_senza=stato_s, oltre_piano=oltre,
                            parte=parte_del_mese(stato, conta["piano"], giorni["piano"], a, b),
                            parte_senza=parte_del_mese(stato_s, conta["senza"], giorni["senza"], a, b),
                            speso=round(sum(r["importo"] or 0 for r in speso), 2), n_speso=len(speso),
                            evitabile=round(sum(r["importo"] or 0 for r in speso if r["evitabile"]), 2),
                            da_confermare=any(r["evitabile"] and not r["esito"] for r in speso),
                            senza_prezzo=any(r["importo"] is None for r in speso) or any(x["stimato"] for x in piano_m + senza_m),
                            piano=round(sum(x["importo"] for x in piano_m), 2) if fine_mese(m) <= fine_piano or piano_m else None,
                            piano_parziale=fine_mese(m) > fine_piano and m <= fine_piano,
                            senza=round(sum(x["importo"] or 0 for x in senza_m), 2))
        tot = lambda f: round(sum(x[f] or 0 for x in celle.values()), 2)
        if filtri.get("solo_spesa") and not (tot("speso") or tot("piano") or tot("senza")):
            continue
        righe.append(dict(s=s, stato_oggi=st_oggi, celle=celle, speso=tot("speso"), piano=tot("piano"), senza=tot("senza")))

    totali = []
    cum_p = cum_s = 0.0
    for m, k in zip(mesi, chiavi):
        speso = round(sum(r["celle"][k]["speso"] for r in righe), 2)
        piano_m = [r["celle"][k]["piano"] for r in righe]
        senza_m = round(sum(r["celle"][k]["senza"] for r in righe), 2)
        piano_ok = m <= fine_piano
        col_piano = round(speso + sum(x or 0 for x in piano_m), 2) if piano_ok else None
        cum_p = round(cum_p + col_piano, 2) if col_piano is not None and cum_p is not None else None
        cum_s = round(cum_s + speso + senza_m, 2)
        totali.append(dict(k=k, mese=m, nome=f"{MESI[m.month - 1][:3]} {str(m.year)[2:]}",
                           non_registrato=fine_mese(m) < inizio_storico,
                           parte_non_registrata=m < inizio_storico <= fine_mese(m),
                           passato=fine_mese(m) < oggi, corrente=m <= oggi <= fine_mese(m),
                           speso=speso, evitabile=round(sum(r["celle"][k]["evitabile"] for r in righe), 2),
                           piano=col_piano, piano_parziale=piano_ok and fine_mese(m) > fine_piano,
                           senza=round(speso + senza_m, 2), cum_piano=cum_p, cum_senza=cum_s))
    evitabili = [r for r in registrati if r["evitabile"] and (not filtri.get("servizi") or r["servizio_id"] in filtri["servizi"])
                 and r["servizio_id"] in {x["s"]["id"] for x in righe}]
    return dict(righe=righe, mesi=totali, dal=dal, al=al, oggi=oggi, fine_piano=fine_piano, storico_dal=inizio_storico,
                tot_speso=round(sum(t["speso"] for t in totali), 2),
                tot_piano=next((x["cum_piano"] for x in reversed(totali) if x["cum_piano"] is not None), 0.0),
                piano_fino=next((x["mese"] for x in reversed(totali) if x["cum_piano"] is not None), None),
                tot_senza=totali[-1]["cum_senza"] if totali else 0.0,
                # «se non cambi niente» fin dove arriva il piano: il confronto alla pari
                tot_senza_piano=next((x["cum_senza"] for x in reversed(totali) if x["cum_piano"] is not None), 0.0),
                piano_completo=all(x["piano"] is not None and not x["piano_parziale"] for x in totali),
                tot_evitabile=round(sum(r["importo"] or 0 for r in evitabili), 2),
                n_da_confermare=sum(1 for r in evitabili if not r["esito"]),
                carichi=carichi_vis, senza_lista=senza_vis, registrati=registrati, st_piano=st_piano,
                stato_passato=stato_passato, stato_giorno=stato_giorno, servizi=tutti)


def linea(r, scenario, da, a):
    """Le barre per la vista Calendario, nell'intervallo [da, a]: per ogni riga i
    tratti di stato (giorni consecutivi uguali) e i pallini degli addebiti, in
    percentuale della larghezza. Scenario: «piano» o «senza»."""
    giorni = (a - da).days + 1
    if giorni <= 0:
        return dict(righe=[], tacche=[], oggi=None, giorni=0)
    pos = lambda g: round(100 * (g - da).days / giorni, 3)
    euro = lambda x: f"{x:.2f} €".replace(".", ",") if x is not None else "prezzo mancante"
    oggi = r["oggi"]
    previsti = r["carichi"] if scenario == "piano" else r["senza_lista"]
    out = []
    for riga in r["righe"]:
        sid = riga["s"]["id"]
        tratti, g = [], da
        while g <= a:
            st = r["stato_giorno"](sid, g, scenario) or "ignoto"
            fut = g > oggi
            if tratti and tratti[-1]["stato"] == st and tratti[-1]["futuro"] == fut:
                tratti[-1]["a"] = g
            else:
                tratti.append(dict(stato=st, futuro=fut, da=g, a=g))
            g += dt.timedelta(days=1)
        for x in tratti:
            x.update(sinistra=pos(x["da"]), larghezza=round(100 * ((x["a"] - x["da"]).days + 1) / giorni, 3),
                     titolo=f"{riga['s']['nome']}: {STATI.get(x['stato'], 'oltre il piano' if x['stato'] == 'oltre' else 'non registrato')} "
                            f"dal {x['da'].strftime('%d/%m')} al {x['a'].strftime('%d/%m')}" + (" (previsto)" if x["futuro"] else ""))
        punti = []
        for a_ in r["registrati"]:
            gg = data(a_["giorno"])
            if a_["servizio_id"] == sid and da <= gg <= a:
                punti.append(dict(giorno=gg, tipo="evitabile" if a_["evitabile"] else "speso", sinistra=pos(gg) + 50 / giorni,
                                  titolo=f"{gg.strftime('%d/%m')}: pagato {euro(a_['importo'])}" + (" — evitabile" if a_["evitabile"] else "")))
        for x in previsti:
            if x["sid"] == sid and da <= x["giorno"] <= a:
                punti.append(dict(giorno=x["giorno"], tipo="previsto", sinistra=pos(x["giorno"]) + 50 / giorni,
                                  titolo=f"{x['giorno'].strftime('%d/%m')}: previsto {euro(x['importo'])}" + (" (stimato)" if x.get("stimato") else "")))
        out.append(dict(s=riga["s"], stato_oggi=riga["stato_oggi"], tratti=tratti, punti=punti))
    tacche = []
    if giorni <= 62:                               # un mese: i giorni
        g = da
        while g <= a:
            if g.day in (1, 8, 15, 22, 29) or g == da:
                tacche.append(dict(sinistra=pos(g), testo=str(g.day), mese=None))
            g += dt.timedelta(days=1)
    else:                                          # piu' mesi: i mesi, con l'anno a gennaio
        m = da.replace(day=1)
        tanti = len(mesi_tra(da, a))
        while m <= a:
            nome = MESI[m.month - 1][:3] if tanti <= 9 else MESI[m.month - 1][:1].upper()
            if m.month == 1 or m == da.replace(day=1):
                nome += f" {str(m.year)[2:]}" if tanti <= 9 else ""
            tacche.append(dict(sinistra=pos(max(m, da)), testo=nome, mese=m,
                               larghezza=round(100 * ((min(fine_mese(m), a) - max(m, da)).days + 1) / giorni, 3)))
            m = piu_mesi(m, 1)
    return dict(righe=out, tacche=tacche, oggi=pos(oggi) + 50 / giorni if da <= oggi <= a else None, giorni=giorni, da=da, a=a)


def giorni_del_mese(c, oggi, m, r, p, scenario="piano"):
    """Il dettaglio di un mese, giorno per giorno, secondo lo scenario: addebiti
    fatti e previsti, scadenze del piano, cambi di stato. [(giorno, [voci])]."""
    ids = {x["s"]["id"] for x in r["righe"]}
    voci = {}

    def metti(g, testo, tipo, sid):
        if g.month == m.month and g.year == m.year and sid in ids:
            voci.setdefault(g, []).append(dict(testo=testo, tipo=tipo, s=r["servizi"][sid]))
    euro = lambda x: f"{x:.2f} €".replace(".", ",") if x is not None else "prezzo mancante"
    for a in r["registrati"]:
        s = r["servizi"][a["servizio_id"]]
        metti(data(a["giorno"]), f"{s['nome']}: pagato {euro(a['importo'])}" + (" — evitabile" if a["evitabile"] else ""),
              "evitabile" if a["evitabile"] else "speso", a["servizio_id"])
    for x in (r["carichi"] if scenario == "piano" else r["senza_lista"]):
        metti(x["giorno"], f"{r['servizi'][x['sid']]['nome']}: previsto {euro(x['importo'])}", "previsto", x["sid"])
    if scenario == "piano":
        for a in p["azioni"]:
            if a["tipo"] in AZIONI_EVITABILI and a.get("quando"):
                g = max(a["quando"] - dt.timedelta(days=1), oggi)
                metti(g, f"{a['s']['nome']}: ultimo giorno — {a['testo']}", "scadenza", a["s"]["id"])
    primo, ultimo = m, fine_mese(m)
    for sid in ids:
        prima = None
        g = primo - dt.timedelta(days=1)
        while g <= ultimo:
            st = r["stato_giorno"](sid, g, scenario)
            if g >= primo and prima is not None and st not in (None, "oltre") and st != prima:
                metti(g, f"{r['servizi'][sid]['nome']}: {STATI[st]}", "stato", sid)
            prima = st if st not in (None, "oltre") else prima
            g += dt.timedelta(days=1)
    return sorted(voci.items())


# --- promemoria ---------------------------------------------------------------
def leggi_promemoria(testo):
    """[(giorni, calendario, ntfy)] da JSON; None se vuoto o sbagliato."""
    try:
        v = json.loads(testo) if testo else None
        out = sorted({(int(g), bool(cal), bool(n)) for g, cal, n in v if 0 <= int(g) <= GIORNI_PROMEMORIA_MAX}, reverse=True)
        return out if v is not None else None
    except (ValueError, TypeError):
        return None


def promemoria_generali(c):
    v = leggi_promemoria(db.meta(c, "promemoria"))
    return v if v is not None else list(PROMEMORIA)


def promemoria_di(c, sid):
    r = c.execute("SELECT promemoria FROM servizi WHERE id=?", (sid,)).fetchone()
    v = leggi_promemoria(r[0]) if r else None
    return v if v is not None else promemoria_generali(c)


def sid_evento(e):
    try:
        return int(e["uid"].split("-")[1])
    except (IndexError, ValueError):
        return None


def con_avvisi(c, eventi):
    """Le scadenze del calendario (gli eventi con avviso di 2 giorni: disdici,
    pausa, proroga, annulla la pausa) prendono gli allarmi scelti."""
    for e in eventi:
        if e.get("avviso") == 2 and sid_evento(e) is not None:
            e["avvisi"] = [g for g, cal, _ in promemoria_di(c, sid_evento(e)) if cal]
    return eventi


def promemoria_ntfy(c, oggi, eventi):
    """Gli avvisi ntfy delle scadenze nei giorni scelti: uno per soglia. Se un
    giro salta, la soglia passata arriva il giorno dopo, non tutte insieme."""
    nuovi = []
    for e in eventi:
        sid = sid_evento(e)
        if e.get("avviso") != 2 or sid is None:
            continue
        mancano = (e["giorno"] - oggi).days
        dovuti = [g for g, _, n in promemoria_di(c, sid) if n and g >= mancano >= 0]
        if not dovuti:
            continue
        g = min(dovuti)
        quando = "oggi è l'ultimo giorno" if mancano == 0 else "domani è l'ultimo giorno" if mancano == 1 else \
            f"ultimo giorno il {e['giorno'].strftime('%d/%m')} (fra {mancano} giorni)"
        t = f"{e['titolo']}: {quando}. {e['testo'].splitlines()[0]}"
        if logica.evento(c, f"promemoria:{e['uid']}:{iso(e['giorno'])}:{g}", "scadenza", t, oggi, servizio_id=sid):
            nuovi.append(t)
    return nuovi
