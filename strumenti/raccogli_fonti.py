"""Raccoglie dalle fonti pubbliche i dati grezzi per l'aggiornamento della dashboard.

Pensato per girare su GitHub Actions (workflow .github/workflows/raccolta.yml), senza browser
sul computer dell'utente. Scrive tutto in dati_grezzi/fonti/AAAA-MM-GG/:
  albo.tsv          atti dell'Albo (DELG, DELC, DETE, ORDI) in pubblicazione e archiviati
  ordinanze.tsv     testo della parte «ORDINA» delle ordinanze ancora in pubblicazione (PDF)
  avvisi.tsv        avvisi del sito del Comune (titolo, sottotitolo, data, descrizione)
  eventi.tsv        pagina Eventi del sito del Comune
  tlr_edison.tsv    PDF allegati all'avviso Edison sul teleriscaldamento (sezione, numero, testo ORDINA)
  stampa.tsv        titoli da Google News (RSS pubblici): data, testata, titolo
                    (le ricerche che arrivano a 100 risultati vengono divise in finestre più piccole)
  coordinate.tsv    vie citate negli atti raccolti qui sopra, con le coordinate già presenti nei CSV
                    di data/ o, per le vie nuove, cercate su Nominatim (OpenStreetMap)
  esito.txt         riepilogo e eventuali errori per fonte
Le risposte di Nominatim (anche «non trovata») restano in dati_grezzi/fonti/nominatim_cache.tsv,
così la stessa via non viene richiesta di nuovo.
Non entra in aree con login e non legge il testo degli articoli di giornale.
Uso: python3 strumenti/raccogli_fonti.py [--dal AAAA-MM-GG]
"""
import csv, io, re, sys, time, datetime as dt, pathlib, urllib.parse
import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader

ALBO = "https://secure.comune.rivoli.to.it"
SITO = "https://www.comune.rivoli.to.it"
UA = {"User-Agent": "Mozilla/5.0 (dashboard-atti-rivoli; raccolta dati pubblici)"}
OGGI = dt.date.today()
OUT = pathlib.Path("dati_grezzi/fonti") / OGGI.isoformat()
OUT.mkdir(parents=True, exist_ok=True)
S = requests.Session(); S.headers.update(UA)
esito = []
righe, ord_r, av, tl = [], [], [], []


def ultima_data(path, col):
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            return max(r[col] for r in csv.DictReader(f) if r.get(col))
    except Exception:
        return None


def giorni(d, n):
    return (dt.date.fromisoformat(d) + dt.timedelta(days=n)).isoformat()


def get(url, **kw):
    for i in range(3):
        try:
            r = S.get(url, timeout=60, **kw); r.raise_for_status(); return r
        except Exception as e:
            err = e; time.sleep(3 * (i + 1))
    raise err


def scrivi(nome, righe, intest):
    with open(OUT / nome, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter="\t"); w.writerow(intest); w.writerows(righe)


def testo_pdf(url, pagine=4, maxb=3_000_000):
    r = get(url)
    if len(r.content) > maxb:
        return "BIG"
    rd = PdfReader(io.BytesIO(r.content))
    t = " ".join((p.extract_text() or "") for p in rd.pages[:pagine])
    return re.sub(r"\s+", " ", t)


def ordina(t):
    k = re.search(r"\bO\s?R\s?D\s?I\s?N\s?A\b", t)
    return t[k.start():k.start() + 1500] if k else "NOORDINA " + t[:400]


# 1. Albo pretorio ---------------------------------------------------------------
def albo(path, reg, dal):
    out, visti = [], set()
    for p in range(1, 80):
        h = get(f"{ALBO}/AlboOnline/{path}", params={"tipoRegistro": reg, "dataPubblicazioneDal": dal, "page": p}).text
        nuovi = 0
        for pn in BeautifulSoup(h, "html.parser").select("div.panel"):
            a = pn.select_one("a.dettaglio-doc")
            if not a:
                continue
            i = a["href"].rstrip("/").split("/")[-1]
            if i in visti:
                continue
            visti.add(i); nuovi += 1
            s = re.sub(r"\s+", " ", pn.get_text(" "))
            g = lambda rx: (re.search(rx, s) or [None, ""])[1]
            rif = re.search(r"Atto di riferimento: (.*?) (\d+)/(\d{4})", s)
            out.append(["A" if path == "archivioAlbo" else "P", reg, i, g(r"in pubblicazione dal (\d\d/\d\d/\d{4})"),
                        rif.group(1) if rif else "", f"{rif.group(2)}/{rif.group(3)}" if rif else "",
                        g(r"Settore proponente: (.*?)(?: Ente richiedente:| Visualizza dettaglio|$)"),
                        g(r"Oggetto: (.*?) Documento in pubblicazione"), "ANNULLATA" if "ANNULLATA" in s else ""])
        if not nuovi:
            break
    return out


try:
    dal_atti = (sys.argv[sys.argv.index("--dal") + 1] if "--dal" in sys.argv else
                ultima_data("data/atti.csv", "pubblicazione") or giorni(OGGI.isoformat(), -20))
    dal_arch = (dt.date.fromisoformat(dal_atti).replace(day=1) - dt.timedelta(days=1)).replace(day=1).isoformat()
    dal_ordi = giorni(ultima_data("data/ordinanze_viabilita.csv", "data") or dal_atti, -5)
    righe = []
    for reg in ("DELG", "DELC", "DETE"):
        righe += albo("ricercaAlbo", reg, dal_atti) + albo("archivioAlbo", reg, dal_arch)
    righe += albo("ricercaAlbo", "ORDI", dal_ordi) + albo("archivioAlbo", "ORDI", giorni(dal_ordi, -30))
    scrivi("albo.tsv", righe, ["stato", "registro", "id", "pubblicazione", "atto", "numero", "settore", "oggetto", "annullata"])
    esito.append(f"albo: {len(righe)} righe (atti dal {dal_atti}, archivio dal {dal_arch}, ordinanze dal {dal_ordi})")
except Exception as e:
    esito.append(f"albo: ERRORE {e!r}"); righe = []

# 2. Testo delle ordinanze in pubblicazione -------------------------------------------
try:
    ord_r = []
    for r in righe:
        if r[0] != "P" or r[1] != "ORDI":
            continue
        try:
            h = get(f"{ALBO}/AlboOnline/dettaglioAlbo/{r[2]}").text
            a = [x for x in BeautifulSoup(h, "html.parser").find_all("a")
                 if re.search(r"\.pdf\s*$", x.get_text(strip=True), re.I) and "p7m" not in x.get_text().lower()]
            t = ordina(testo_pdf(urllib.parse.urljoin(ALBO + "/AlboOnline/", a[0]["href"]))) if a else "NOPDF"
        except Exception as e:
            t = f"ERR {e!r}"
        ord_r.append([r[2], r[5], t]); time.sleep(0.5)
    scrivi("ordinanze.tsv", ord_r, ["id", "numero", "ordina"])
    esito.append(f"ordinanze: {len(ord_r)} testi")
except Exception as e:
    esito.append(f"ordinanze: ERRORE {e!r}")

# 3. Avvisi del sito ---------------------------------------------------------------
try:
    lim = ultima_data("data/avvisi_lavori.csv", "pubblicazione") or giorni(OGGI.isoformat(), -20)
    av, visti = [], set()
    for off in range(0, 24 * 8, 24):
        h = get(SITO + ("/Novita/Avvisi" if not off else f"/Novita/Avvisi/(offset)/{off}")).text
        vecchi = 0
        for a in BeautifulSoup(h, "html.parser").select('a[href*="/Novita/Avvisi/"]'):
            href = a["href"]
            if "offset" in href or href in visti:
                continue
            c = a.find_parent(class_="card") or a.parent.parent
            t = re.sub(r"\s+", " ", c.get_text(" ")).replace("Ulteriori dettagli", "").replace("ULTERIORI DETTAGLI", "").strip()
            m = re.search(r"Data di pubblicazione: (\d\d)/(\d\d)/(\d{4})", t)
            if not m:
                continue
            visti.add(href); d = f"{m[3]}-{m[2]}-{m[1]}"
            if d < lim:
                vecchi += 1; continue
            det = BeautifulSoup(get(urllib.parse.urljoin(SITO, href)).text, "html.parser")
            body = re.sub(r"\s+", " ", (det.find("main") or det).get_text(" "))
            k = body.find("Descrizione")
            pdf = [x.get_text(" ", strip=True) for x in det.find_all("a") if "ORDI" in x.get_text()]
            av.append([d, href.split("/")[-1], t, body[k:k + 2500] if k >= 0 else body[:2500], " ; ".join(pdf)])
            time.sleep(0.3)
        if vecchi > 10:
            break
    scrivi("avvisi.tsv", av, ["pubblicazione", "slug", "scheda", "descrizione", "allegati"])
    esito.append(f"avvisi: {len(av)} dal {lim}")
except Exception as e:
    esito.append(f"avvisi: ERRORE {e!r}")

# 4. Avviso Edison sul teleriscaldamento ----------------------------------------------
try:
    url = SITO + "/Novita/Avvisi/Lavori-in-diverse-strade-della-citta-per-posa-della-rete-di-distribuzione-del-Teleriscaldamento-EDISON"
    soup = BeautifulSoup(get(url).text, "html.parser"); tl = []
    for a in soup.find_all("a"):
        nome = a.get_text(" ", strip=True)
        m = re.search(r"ORDI\D*(\d+)\D+(\d{4})", nome, re.I)
        if not m:
            continue
        sez = ""
        for p in a.parents:
            b = p.find(["button", "h3", "h4"]) if hasattr(p, "find") else None
            if b and re.search(r"ordinanz|integraz", b.get_text(), re.I):
                sez = b.get_text(" ", strip=True); break
        try:
            t = testo_pdf(urllib.parse.urljoin(url, a["href"]))
            t = t if t == "BIG" else ordina(t)
        except Exception as e:
            t = f"ERR {e!r}"
        tl.append([sez, f"{m[1]}/{m[2]}", nome, t]); time.sleep(0.3)
    scrivi("tlr_edison.tsv", tl, ["sezione", "ordinanza", "nome", "ordina"])
    esito.append(f"tlr_edison: {len(tl)} PDF")
except Exception as e:
    esito.append(f"tlr_edison: ERRORE {e!r}")

# 4b. Coordinate delle vie citate -------------------------------------------------------
TIPI = {"via": "Via", "viale": "Viale", "corso": "Corso", "c.so": "Corso", "strada": "Strada", "str.": "Strada",
        "piazza": "Piazza", "p.za": "Piazza", "p.zza": "Piazza", "piazzale": "Piazzale", "largo": "Largo",
        "vicolo": "Vicolo", "borgata": "Borgata", "regione": "Regione"}
STOP = set("n n. nr nr. num civ civ. civico civici numero numeri tra dal dalla dallo dai al alla allo ai all angolo ang "
           "fino nel nella nei negli in e ed con per lato lati direzione altezza intersezione incrocio fronte presso "
           "da a lungo il la lo le i gli sul sulla sui ambo entrambi tratto tratti compreso compresa compresi tutta "
           "tutto intera interessata interessate oggetto mediante ove dove come verso pressi solo copia data fase "
           "est ovest nord sud area parcheggio semicarreggiata carreggiata eccetto prorogata provenendo e/o rivoli "
           "si è invece civ. sede marciapiede".split())
GENERICI = set("provinciale statale comunale pubblica pubbliche privata stessa medesima suddetta predetta "
               "provvisoria provvisorio eccezionale sperimentale temporanea breve esclusiva prioritaria ordinaria "
               "d'urgenza urgenza telematica pec email e-mail web principale secondaria laterale".split())
LEGAMI = {"di", "del", "della", "delle", "dei", "degli", "de", "d'", "da", "dalla", "alla", "al"}
ABBR = {"f.lli": "Fratelli", "s.": "San", "g.": "G."}


def norm(s):
    import unicodedata
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[’'`]", " ", s)


def chiave(nome):
    """(tipo, insieme delle parole significative, parole unite) di un nome di via."""
    p = norm(nome).replace("f.lli", "fratelli").replace(".", ". ").split()
    if not p:
        return "", frozenset(), ""
    tipo = TIPI.get(p[0], "")
    resto = [w.strip(".,;:") for w in (p[1:] if tipo else p)]
    resto = [w for w in resto if w not in LEGAMI and len(w) > 1]
    return tipo, frozenset(resto), "".join(resto)


def estrai_vie(testo):
    out = []
    testo = re.sub(r"[’`]", "'", testo or "")
    testo = re.sub(r"\s*([/•,;:()\[\]])\s*", r" \1 ", testo)
    parole = re.sub(r"\s+", " ", testo).split(" ")
    for i, w in enumerate(parole):
        t = TIPI.get(w.lower())
        if not t:
            continue
        nome = []
        for x in parole[i + 1:i + 6]:
            xl = x.lower()
            if (not re.search(r"\w", x) or re.search(r"\d", x) or xl.rstrip(".") in STOP or xl in TIPI
                    or re.match(r"(nell|dell|all|sull|dall|nel|l)'", xl)
                    or (x.islower() and xl not in LEGAMI)):
                break
            if x.endswith(".") and len(x) > 3 and xl not in ABBR:
                nome.append(x[:-1]); break
            nome.append(ABBR.get(xl, x))
        while nome and nome[-1].lower() in LEGAMI:
            nome.pop()
        if not nome or nome[0].lower() in GENERICI or nome[0].lower() in LEGAMI:
            continue
        def cap(n):
            if n.lower() in LEGAMI:
                return n.lower()
            if re.fullmatch(r"[IVXL]{1,6}", n.upper()) and n.isupper():
                return n
            return n if n[:1].isupper() and not n.isupper() else n.capitalize()
        out.append(t + " " + " ".join(cap(n) for n in nome))
    return out


GRUPPO = {"Via": "strada", "Viale": "strada", "Strada": "strada", "Corso": "strada", "Vicolo": "strada",
          "Piazza": "piazza", "Piazzale": "piazza", "Largo": "piazza", "Borgata": "zona", "Regione": "zona"}


def abbina(v, chiavi_note):
    """Nomi già nei dati che corrispondono a v e come: «uguale» oppure «simile» (errore di battitura).
    Prima con lo stesso tipo (via/corso…), poi con un tipo dello stesso gruppo (via ~ viale ~ strada)."""
    import difflib
    tipo, parole, unite = chiave(v)

    def scegli(u):
        esatti = [n for k, n in u if k[1] == parole]
        if esatti:
            return esatti[:1]
        if len({k[1] for k, n in u}) == 1:
            return [u[0][1]]
        return sorted({n for k, n in u})

    for regola in ("tipo", "gruppo"):
        ok = lambda k: (not tipo or not k[0] or (tipo == k[0] if regola == "tipo"
                                                 else GRUPPO.get(tipo) == GRUPPO.get(k[0])))
        u = [(k, n) for k, n in chiavi_note
             if ok(k) and (parole <= k[1] or (len(unite) > 5 and unite in k[2]))]
        if u:
            return scegli(u), "uguale"
    # errori di battitura («Rosseli», «Tieste», «Frateli»): ogni parola lunga ha una quasi uguale
    simili = lambda w, ws: (w in ws) if len(w) < 5 else any(difflib.SequenceMatcher(None, w, x).ratio() >= 0.85 for x in ws)
    u = [(k, n) for k, n in chiavi_note
         if (not tipo or not k[0] or GRUPPO.get(tipo) == GRUPPO.get(k[0]))
         and any(len(w) >= 5 for w in parole) and all(simili(w, k[1]) for w in parole)]
    return (scegli(u), "simile") if u else ([], "")


try:
    noti = {}                                        # nome già nei CSV -> (lon, lat)
    for f, col in (("data/avvisi_lavori.csv", "via"), ("data/ordinanze_viabilita.csv", "via"), ("data/lavori.csv", "luogo")):
        try:
            with open(f, newline="", encoding="utf-8-sig") as fh:
                for r in csv.DictReader(fh):
                    if (r.get(col) and r.get("lon") and r.get("lat") and not re.search(r"\d", r[col])
                            and r[col].split()[0].lower() in TIPI):
                        noti.setdefault(r[col].strip(), (r["lon"], r["lat"]))
        except FileNotFoundError:
            pass
    chiavi_note = [(chiave(n), n) for n in noti]

    testi = [r[7] for r in righe if r[1] == "ORDI"] + [x[2] for x in ord_r]
    testi += [a[2] + " " + a[3] for a in av] + [x[3] for x in tl if x[0] != "Ordinanze non più vigenti"]
    cand = {}
    for t in testi:
        for v in estrai_vie(t):
            cand.setdefault(chiave(v), v)

    cache_f = pathlib.Path("dati_grezzi/fonti/nominatim_cache.tsv")
    cache = {}
    if cache_f.exists():
        with open(cache_f, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                cache[r["via"]] = r
    NOM = {"User-Agent": "dashboard-atti-rivoli/1.0 (+https://github.com/hajerty/dashboard-atti-rivoli)"}
    chieste, coord = 0, []
    for k, v in sorted(cand.items(), key=lambda kv: kv[1]):
        if not k[1]:
            continue
        uguali, modo = abbina(v, chiavi_note)
        if len(uguali) == 1:
            lon, lat = noti[uguali[0]]
            coord.append([v, uguali[0], lon, lat, "già nei dati" + (": nome scritto diverso, da controllare"
                                                                     if modo == "simile" else "")]); continue
        if len(uguali) > 1:
            coord.append([v, " | ".join(sorted(uguali)[:6]), "", "", "ambigua: più vie nei dati"]); continue
        if v not in cache and chieste < 120:
            r_ = {"via": v, "nome_osm": "", "lon": "", "lat": "", "data": OGGI.isoformat()}
            for params in ({"street": v, "city": "Rivoli", "county": "Torino", "country": "Italia"},
                           {"q": f"{v}, Rivoli, Torino, Italia"}):
                try:
                    res = S.get("https://nominatim.openstreetmap.org/search", headers=NOM, timeout=60,
                                params={**params, "format": "jsonv2", "limit": 1, "addressdetails": 1}).json()
                except Exception as e:
                    r_["nome_osm"] = f"ERR {e!r}"; res = []
                chieste += 1; time.sleep(1.2)
                ad = res[0].get("address", {}) if res else {}
                if res and "Rivoli" in (ad.get("town"), ad.get("city"), ad.get("village"), ad.get("municipality")):
                    r_.update(nome_osm=ad.get("road") or res[0].get("name", ""),
                              lon=f"{float(res[0]['lon']):.5f}", lat=f"{float(res[0]['lat']):.5f}"); break
            if not r_["nome_osm"].startswith("ERR"):
                cache[v] = r_
            else:
                coord.append([v, "", "", "", r_["nome_osm"]]); continue
        if v in cache:
            c = cache[v]
            coord.append([v, c["nome_osm"], c["lon"], c["lat"], "Nominatim" if c["lon"] else "non trovata"])
        else:
            coord.append([v, "", "", "", "non cercata (limite di richieste)"])
    scrivi("coordinate.tsv", coord, ["via", "nome_trovato", "lon", "lat", "esito"])
    with open(cache_f, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["via", "nome_osm", "lon", "lat", "data"], delimiter="\t")
        w.writeheader(); w.writerows(sorted(cache.values(), key=lambda r: r["via"]))
    conta = {}
    for x in coord:
        k = x[4].split(":")[0] if not x[4].startswith("ERR") else "errore"
        conta[k] = conta.get(k, 0) + 1
    esito.append(f"coordinate: {len(coord)} vie ({', '.join(f'{k} {n}' for k, n in sorted(conta.items()))}; "
                 f"{chieste} richieste a Nominatim)")
except Exception as e:
    esito.append(f"coordinate: ERRORE {e!r}")

# 5. Eventi (la lista si carica con JavaScript: serve Playwright) ------------------------
try:
    from playwright.sync_api import sync_playwright
    ev = []
    with sync_playwright() as p:
        b = p.chromium.launch(); pg = b.new_page()
        pg.goto(SITO + "/Vivere-il-comune/Eventi"); pg.wait_for_timeout(4000)
        def grab():
            return pg.evaluate("""[...document.querySelectorAll('a[href*="/Eventi/"]')].filter(a=>!/view|#/.test(a.getAttribute('href')))
              .map(a=>{const c=a.closest('.card')||a.parentElement.parentElement;return [a.href,c.innerText.replace(/\\s+/g,' ').trim()]})""")
        ev += grab()
        for n in ("2", "3"):
            btn = pg.locator(f"button:text-is('{n}'), a:text-is('{n}')")
            if btn.count():
                btn.first.click(); pg.wait_for_timeout(3500); ev += grab()
        b.close()
    vist = set(); ev = [e for e in ev if not (e[0] in vist or vist.add(e[0]))]
    scrivi("eventi.tsv", ev, ["link", "scheda"])
    esito.append(f"eventi: {len(ev)}")
except Exception as e:
    esito.append(f"eventi: ERRORE {e!r}")

# 6. Google News (solo titoli) --------------------------------------------------------
try:
    dal = giorni(ultima_data("data/stampa.csv", "data") or giorni(OGGI.isoformat(), -10), 1)
    def finestre(n):
        a = dal
        while a <= OGGI.isoformat():
            yield a, min(giorni(a, n - 1), OGGI.isoformat()); a = giorni(a, n)
    q = []
    for a, b in finestre(7):
        q += [("Rivoli", a, b), ('"Rivoli" comune OR sindaco OR consiglio', a, b)]
    for dom in ("lastampa.it", "torino.repubblica.it", "torino.corriere.it", "torinocronaca.it", "cronacaqui.it", "lunanuova.it", "lavalsusa.it"):
        q += [(f"Rivoli site:{dom}", a, b) for a, b in finestre(14)]
    for dom in ("lagendanews.com", "torinotoday.it", "torinoggi.it"):
        q += [(f"Rivoli site:{dom}", a, b) for a, b in finestre(2)]
    q += [("Rivoli site:comune.rivoli.to.it", a, b) for a, b in finestre(3)]
    st, pieni, n_divise = {}, [], 0

    def feed(testo, a, b):
        """Titoli della ricerca tra a e b; se il feed arriva a 100 (il massimo), divide la finestra a metà."""
        global n_divise
        qq = f"{testo} after:{giorni(a, -1)} before:{giorni(b, 1)}"
        x = get("https://news.google.com/rss/search", params={"q": qq, "hl": "it", "gl": "IT", "ceid": "IT:it"}).text
        time.sleep(1)
        it = x.split("<item>")[1:]
        if len(it) < 100:
            return it
        if a >= b:                      # un giorno solo e ancora pieno: non si può dividere oltre
            pieni.append(qq); return it
        n_divise += 1
        meta = giorni(a, (dt.date.fromisoformat(b) - dt.date.fromisoformat(a)).days // 2)
        return it + feed(testo, a, meta) + feed(testo, giorni(meta, 1), b)

    for testo, a, b in q:
        for i in feed(testo, a, b):
            g = lambda rx: (re.search(rx, i, re.S) or [None, ""])[1]
            tit = re.sub(r"<!\[CDATA\[|\]\]>", "", g(r"<title>(.*?)</title>"))
            src = g(r"<source[^>]*>(.*?)</source>"); pd = g(r"<pubDate>(.*?)</pubDate>")
            st.setdefault((tit, src), pd)
    from email.utils import parsedate_to_datetime
    from zoneinfo import ZoneInfo
    righe_s = []
    for (tit, src), pd in st.items():
        try:
            d = parsedate_to_datetime(pd).astimezone(ZoneInfo("Europe/Rome")).date().isoformat()
        except Exception:
            d = ""
        if dal <= d <= OGGI.isoformat():
            righe_s.append([d, src, tit])
    righe_s.sort()
    scrivi("stampa.tsv", righe_s, ["data", "testata", "titolo"])
    esito.append(f"stampa: {len(righe_s)} titoli dal {dal}" + (f"; {n_divise} ricerche divise perché piene" if n_divise else "")
                 + (f"; feed ancora pieni su un solo giorno: {pieni}" if pieni else ""))
except Exception as e:
    esito.append(f"stampa: ERRORE {e!r}")

(OUT / "esito.txt").write_text("\n".join(esito) + "\n", encoding="utf-8")
print("\n".join(esito))
