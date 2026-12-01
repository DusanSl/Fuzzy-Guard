import gzip
import os
from collections import OrderedDict, deque
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from threading import Lock
from time import monotonic

from flask import (
    Flask,
    Response,
    abort,
    jsonify,
    render_template,
    request,
    send_from_directory,
    url_for,
)
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from obrada_teksta.analizator import (
    VALIDNI_RECNICI,
    analiziraj_email,
    ucitaj_sve_primere,
)
from fazi.skupovi import IZLAZNI_SKUPOVI_DEFINICIJE, ULAZNI_SKUPOVI_DEFINICIJE
from fazi.zakljucivanje import pokreni_fis
from neuronska_mreza.predikcija import pouzdanje_nn
from veb.prevodi_interfejsa import js_za_jezik, ucitaj_prevod, verzija_prevoda

KOREN = Path(__file__).parent
MAKS_DUŽINA_ZAHTEVA = 256 * 1024
MAKS_ANALIZIRANIH_ZNAKOVA = 10_000
# Ispod ove dužine četiri tekstualna signala nemaju dovoljno uzorka: tri
# uzvičnika daju interpunkciju od 100 procenata. Ocena se i dalje prikazuje,
# ali uz napomenu da nije pouzdana.
NAJMANJE_ZNAKOVA_ZA_PROCENU = 20

# Šabloni dodaju ?v=<mtime> na CSS i JS, pa statika može dugo da se kešira:
# novi sadržaj uvek dobija novi URL.
KEŠIRANJE_STATIKE_SEKUNDI = 365 * 24 * 60 * 60

BEZBEDNOSNA_ZAGLAVLJA = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Frame-Options": "DENY",
    # Aplikacija ne koristi kameru, mikrofon, lokaciju ni plaćanje.
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    # Sprečava da druga strana otvori aplikaciju u prozoru i komunicira sa njom.
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Security-Policy": (
        "default-src 'self'; base-uri 'none'; object-src 'none'; "
        "frame-ancestors 'none'; form-action 'self'; connect-src 'self'; "
        "img-src 'self' data:; font-src 'self'; "
        # Širine traka engine.js upisuje kroz CSSOM (element.style.width), što
        # CSP ne ograničava. Nijedan element zato ne nosi style atribut, pa
        # nema potrebe za 'unsafe-inline' ni za stilove.
        "style-src 'self'; script-src 'self'"
    ),
}

app = Flask(
    __name__,
    template_folder=str(KOREN / "veb" / "sabloni"),
    static_folder=str(KOREN / "veb" / "static"),
)
app.config["MAX_CONTENT_LENGTH"] = MAKS_DUŽINA_ZAHTEVA
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = KEŠIRANJE_STATIKE_SEKUNDI

# Host zaglavlje ulazi u canonical, OG i sitemap URL-ove. Bez spiska domena
# klijent bi mogao da podmetne svoj host i dobije ga u metapodacima. Spisak je
# prazan podrazumevano, da lokalni razvoj i testovi rade bez podešavanja:
#
#     FUZZY_GUARD_DOMENI=dusan86.pythonanywhere.com,127.0.0.1,localhost
#
# Werkzeug ignoriše port i prihvata poddomene ako ime počinje tačkom.
DOMENI = tuple(
    domen.strip()
    for domen in os.environ.get("FUZZY_GUARD_DOMENI", "").split(",")
    if domen.strip()
)
if DOMENI:
    app.config["TRUSTED_HOSTS"] = list(DOMENI)
elif not app.debug and not app.testing:
    # Bez spiska domena canonical, OG i sitemap preuzimaju Host zaglavlje.
    # PythonAnywhere presreće nepoznate hostove, ali druga okruženja ne moraju.
    app.logger.warning(
        "FUZZY_GUARD_DOMENI nije postavljen: canonical i sitemap URL-ovi "
        "preuzimaju Host zaglavlje. Postavite javni domen u produkciji."
    )

# Broj slojeva obrnutog proksija ispred aplikacije. Podrazumevano 0: tada se
# X-Forwarded-* ignorišu, pa klijent ne može da lažira svoju IP adresu i zaobiđe
# ograničenje zahteva. Na hostingu iza proksija postaviti na broj slojeva:
#
#     FUZZY_GUARD_PROXY_SLOJEVI=1
#
# Bez toga bi svi posetioci delili jednu IP adresu, a HSTS se ne bi slao.
PROXY_SLOJEVI = int(os.environ.get("FUZZY_GUARD_PROXY_SLOJEVI", "0"))
if PROXY_SLOJEVI > 0:
    app.wsgi_app = ProxyFix(
        app.wsgi_app, x_for=PROXY_SLOJEVI, x_proto=PROXY_SLOJEVI
    )
else:
    # X-Forwarded-* se ignorišu. Ovaj red pomaže pri proveri na hostingu: ako
    # svi zahtevi dele jednu adresu, proksij sloj treba podesiti. Poruka je
    # upozorenje zato što Flask podrazumevano ne prikazuje INFO nivo.
    app.logger.warning(
        "FUZZY_GUARD_PROXY_SLOJEVI=0: koristi se REMOTE_ADDR, "
        "X-Forwarded-For se ignoriše."
    )

# Gzip se primenjuje samo na tekstualne odgovore. Ispod ovog praga kompresija
# troši više bajtova na zaglavlja nego što uštedi.
MAKS_NEKOMPRESOVANO = 512
TIPOVI_ZA_KOMPRESIJU = frozenset({
    "text/html",
    "text/css",
    "text/plain",
    "text/javascript",
    "application/javascript",
    "application/json",
    "application/xml",
    "image/svg+xml",
})

# Jednostavan klizni prozor po IP adresi. Dovoljno za javni demo i zaštitu od
# slučajnog ili namernog spamovanja skupih endpointa. Granice se mogu podesiti
# bez izmene koda:
#
#     FUZZY_GUARD_GRANICA_ZAHTEVA=120
#     FUZZY_GUARD_PROZOR_ZAHTEVA=60
GRANICA_ZAHTEVA = int(os.environ.get("FUZZY_GUARD_GRANICA_ZAHTEVA", "120"))
PROZOR_ZAHTEVA = float(os.environ.get("FUZZY_GUARD_PROZOR_ZAHTEVA", "60"))
# Gornja granica broja IP korpi. Bez nje bi mreža jednokratnih klijenata
# trajno punila rečnik, jer se prazne korpe brišu samo kad ista IP ponovo dođe.
MAKS_IP_KORPI = 2000
_zahtevi_po_ip = OrderedDict()
_zahtevi_lock = Lock()


def _dozvoli_zahtev(ip_adresa: str) -> bool:
    sada = monotonic()
    with _zahtevi_lock:
        red = _zahtevi_po_ip.get(ip_adresa)
        if red is None:
            red = deque()
            _zahtevi_po_ip[ip_adresa] = red
        else:
            # LRU: aktivan klijent ide na kraj, pa se najstariji brišu prvi.
            _zahtevi_po_ip.move_to_end(ip_adresa)

        while red and sada - red[0] > PROZOR_ZAHTEVA:
            red.popleft()
        if len(red) >= GRANICA_ZAHTEVA:
            return False

        red.append(sada)
        while len(_zahtevi_po_ip) > MAKS_IP_KORPI:
            _zahtevi_po_ip.popitem(last=False)
        return True


def _odgovor_previse_zahteva():
    odgovor = jsonify({"greska": "Previše zahteva. Pokušajte ponovo kasnije."})
    odgovor.status_code = 429
    odgovor.headers["Retry-After"] = str(int(PROZOR_ZAHTEVA))
    return odgovor


def _jezik_za_zahtev() -> str:
    """Jezik stranice iz putanje: ``/sr/`` je srpski, sve ostalo engleski."""
    return "sr" if request.path == "/sr" or request.path.startswith("/sr/") else "en"


# Naslov, opis i naslov prvog nivoa po jeziku. Crawler ne izvršava skripte, pa
# ove vrednosti moraju da dođu iz šablona. Ostali tekst dolazi iz
# ``veb/prevodi/<jezik>.json``, koji server ugrađuje u HTML.
PREVODI_STRANICE = {
    "en": {
        "jezik": "en",
        "og_locale": "en_US",
        "naslov": "Fuzzy Guard — interpretable spam scoring",
        "opis": (
            "Fuzzy Guard scores an email for spam with a Mamdani fuzzy system "
            "and a small neural network. Every result shows the keywords, the "
            "inputs and the rules behind it."
        ),
        "h1": "Not a guess.\nA traceable score.",
    },
    "sr": {
        "jezik": "sr",
        "og_locale": "sr_RS",
        "naslov": "Fuzzy Guard — objašnjiva ocena spama",
        "opis": (
            "Fuzzy Guard ocenjuje email kao spam pomoću Mamdani fazi sistema "
            "i male neuronske mreže. Svaki rezultat prikazuje ključne reči, "
            "ulaze i pravila koji su ga proizveli."
        ),
        "h1": "Nije nagađanje.\nOcena koja se dokazuje.",
    },
}


@app.after_request
def bezbednosna_zaglavlja(odgovor):
    for ime, vrednost in BEZBEDNOSNA_ZAGLAVLJA.items():
        odgovor.headers.setdefault(ime, vrednost)
    if request.is_secure:
        odgovor.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    if request.endpoint in ("static", "favicon"):
        # Šabloni dodaju ?v=<mtime>, pa se ime fajla menja sa sadržajem.
        odgovor.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif request.endpoint in ("prevod_js", "robots", "sitemap"):
        # Ovi odgovori ne sadrže tekst emaila. Crawler ih sme da kešira.
        odgovor.headers["Cache-Control"] = "public, max-age=3600"
    else:
        # Odgovor može da sadrži tekst emaila, pa ga posrednici ne smeju da
        # čuvaju u kešu.
        odgovor.headers["Cache-Control"] = "no-store"
    return odgovor


@app.context_processor
def cache_busting():
    def verzija_fajla(putanja):
        try:
            puna_putanja = Path(app.static_folder) / putanja
            return int(puna_putanja.stat().st_mtime)
        except OSError:
            return 0
    return dict(
        verzija_fajla=verzija_fajla,
        verzija_prevoda=verzija_prevoda,
    )


# Keš kompresovane statike. URL nosi ?v=<mtime>, pa se sadržaj za isti URL ne
# menja; keš je ograničen da ne raste sa brojem fajlova.
MAKS_KEŠIRANIH_KOMPRESIJA = 32
_kompresije = OrderedDict()
_kompresije_lock = Lock()


def _treba_kompresiju(odgovor) -> bool:
    if not 200 <= odgovor.status_code < 300:
        return False
    if odgovor.headers.get("Content-Encoding"):
        return False
    if (odgovor.mimetype or "").lower() not in TIPOVI_ZA_KOMPRESIJU:
        return False
    # ``no-transform`` zabranjuje posrednicima da menjaju telo odgovora.
    return "no-transform" not in odgovor.headers.get("Cache-Control", "")


@app.after_request
def kompresuj_odgovor(odgovor):
    """Gzip za tekstualne odgovore, uključujući statiku.

    Waitress ne kompresuje sam, a HTML, CSS i JS su najveći prenos na prvom
    učitavanju. ``Vary`` se postavlja i kada klijent ne šalje ``Accept-Encoding``,
    da keš ne bi servirao gzip verziju klijentu koji je ne razume.
    """
    if not _treba_kompresiju(odgovor):
        return odgovor

    odgovor.headers["Vary"] = "Accept-Encoding"

    if "gzip" not in request.accept_encodings:
        return odgovor

    # Samo odgovori čiji URL nosi verziju smeju da se keširaju po URL-u.
    keš_kljuc = None
    if request.endpoint in ("static", "favicon", "prevod_js"):
        keš_kljuc = (request.endpoint, request.full_path)
        with _kompresije_lock:
            zapamceno = _kompresije.get(keš_kljuc)
            if zapamceno is not None:
                _kompresije.move_to_end(keš_kljuc)
        if zapamceno is not None:
            odgovor.set_data(zapamceno)
            odgovor.headers["Content-Encoding"] = "gzip"
            odgovor.headers.pop("ETag", None)
            return odgovor

    # Statika se šalje u passthrough režimu; telo mora prvo da se pročita.
    if odgovor.direct_passthrough:
        odgovor.direct_passthrough = False
    podaci = odgovor.get_data()
    if len(podaci) < MAKS_NEKOMPRESOVANO:
        return odgovor

    kompresovano = gzip.compress(podaci, compresslevel=6)
    if len(kompresovano) >= len(podaci):
        return odgovor

    if keš_kljuc is not None:
        with _kompresije_lock:
            _kompresije[keš_kljuc] = kompresovano
            while len(_kompresije) > MAKS_KEŠIRANIH_KOMPRESIJA:
                _kompresije.popitem(last=False)

    odgovor.set_data(kompresovano)
    odgovor.headers["Content-Encoding"] = "gzip"
    # ETag je izračunat za nekompresovano telo, pa više ne važi. Keširanje
    # statike ionako nosi ``immutable`` i verziju u URL-u.
    odgovor.headers.pop("ETag", None)
    return odgovor


@app.errorhandler(HTTPException)
def http_greska(greska):
    # Pregledač koji je otvorio pogrešan URL treba HTML stranicu. API klijenti
    # ne šalju ``Accept: text/html``, pa za njih odgovor ostaje JSON.
    if request.method in ("GET", "HEAD") and (
        request.accept_mimetypes.best == "text/html"
    ):
        return render_template(
            "greska.html", kod=greska.code, jezik=_jezik_za_zahtev()
        ), greska.code
    return jsonify({"greska": greska.description}), greska.code


@app.errorhandler(Exception)
def neocekivana_greska(greska):
    app.logger.exception("Neočekivana greška pri obradi zahteva")
    if request.method in ("GET", "HEAD") and (
        request.accept_mimetypes.best == "text/html"
    ):
        return render_template(
            "greska.html", kod=500, jezik=_jezik_za_zahtev()
        ), 500
    return jsonify({"greska": "Došlo je do interne greške."}), 500


def _poslednja_izmena() -> str:
    """Datum poslednje izmene šablona, statike i rečnika, za ``<lastmod>``."""
    putanje = [
        KOREN / "veb" / "sabloni" / "dashboard.html",
        *(KOREN / "veb" / "static").glob("*.js"),
        *(KOREN / "veb" / "static").glob("*.css"),
        *(KOREN / "podaci").glob("recnik_naucen_*.json"),
    ]
    vremena = []
    for putanja in putanje:
        try:
            vremena.append(putanja.stat().st_mtime)
        except OSError:
            continue
    vreme = max(vremena) if vremena else 0.0
    return datetime.fromtimestamp(vreme, tz=timezone.utc).strftime("%Y-%m-%d")


@app.route("/")
def index():
    return _prikazi_stranicu("en")


@app.route("/sr/")
def index_sr():
    return _prikazi_stranicu("sr")


@app.route("/healthz")
def healthz():
    """Brza provera da proces odgovara. Ne dira rečnike ni model."""
    return jsonify({"status": "ok"})


@app.route("/favicon.ico")
def favicon():
    """Pregledači i alati traže /favicon.ico; serviraj ikonu umesto 404."""
    return send_from_directory(
        app.static_folder,
        "ikona.svg",
        mimetype="image/svg+xml",
        max_age=KEŠIRANJE_STATIKE_SEKUNDI,
    )


@app.route("/robots.txt")
def robots():
    linije = [
        "User-agent: *",
        "Allow: /",
        "Disallow: /analiziraj",
        "Disallow: /primeri-svi",
        f"Sitemap: {url_for('sitemap', _external=True)}",
        "",
    ]
    return Response("\n".join(linije), mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap():
    adrese = {
        "en": url_for("index", _external=True),
        "sr": url_for("index_sr", _external=True),
    }
    izmena = _poslednja_izmena()
    delovi = ['<?xml version="1.0" encoding="UTF-8"?>']
    delovi.append(
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
        'xmlns:xhtml="http://www.w3.org/1999/xhtml">'
    )
    for jezik in ("en", "sr"):
        alternativni = "".join(
            f'    <xhtml:link rel="alternate" hreflang="{drugi}" '
            f'href="{adresa}"/>\n'
            for drugi, adresa in adrese.items()
        )
        delovi.append(
            "  <url>\n"
            f"    <loc>{adrese[jezik]}</loc>\n"
            f"    <lastmod>{izmena}</lastmod>\n"
            "    <changefreq>monthly</changefreq>\n"
            f"{alternativni}"
            f'    <xhtml:link rel="alternate" hreflang="x-default" '
            f'href="{adrese["en"]}"/>\n'
            "  </url>"
        )
    delovi.append("</urlset>\n")
    return Response("\n".join(delovi), mimetype="application/xml")


@app.route("/primeri-svi")
def primeri_svi():
    if not _dozvoli_zahtev(request.remote_addr or "nepoznat"):
        return _odgovor_previse_zahteva()
    jezik = request.args.get("jezik", "en")
    lista = ucitaj_sve_primere(jezik)
    return jsonify({"primeri": lista})


def _definicije_za_json(definicije: dict) -> list:
    return [
        {
            "ime": ime,
            "naziv": definicija["naziv"],
            "tip": definicija["tip"],
            "params": list(definicija["params"]),
            "kategorija": definicija["kategorija"],
        }
        for ime, definicija in definicije.items()
    ]


def _podaci_skupova() -> dict:
    """Definicije skupova kao JSON struktura. Koristi ih endpoint i stranica.

    Stranica ih upisuje u sebe, pa prvo učitavanje ne čeka dodatni zahtev.
    """
    izlazi = _definicije_za_json(IZLAZNI_SKUPOVI_DEFINICIJE)
    return {
        "univerzum": {"min": 0, "max": 100, "korak": 1},
        "ulazi": {
            ime: _definicije_za_json(definicije)
            for ime, definicije in ULAZNI_SKUPOVI_DEFINICIJE.items()
        },
        "izlazi": izlazi,
        # Zadržano zbog starijih klijenata/testova.
        "skupovi": izlazi,
    }


@app.route("/skupovi")
def skupovi():
    return jsonify(_podaci_skupova())


@app.route("/prevodi/<jezik>.js")
def prevod_js(jezik):
    """Prevodi interfejsa kao JS fajl, izveden iz JSON izvora."""
    if jezik not in ("en", "sr"):
        abort(404)
    odgovor = Response(js_za_jezik(jezik), mimetype="application/javascript")
    # URL nosi ?v=<mtime>, pa se sadržaj za isti URL nikad ne menja.
    odgovor.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return odgovor


# Oznaka u ``primeri.txt`` -> kategorija koju demo mora da prikaže.
KATEGORIJA_PO_OZNAKI = {
    "legitiman": "LEGITIMAN",
    "sumnjiv": "SUMNJIVO",
    "prevara": "SPAM",
}


def _analiziraj_tekst(tekst_emaila: str, nacin_recnika: str) -> dict:
    """Ceo pipeline: ulazi, neuronska mreža, fazi zaključivanje, objašnjenje.

    Deli ga ``/analiziraj`` i ugrađeni demo, pa prvo učitavanje stranice ne
    troši tri dodatna POST zahteva.
    """
    skraceno = len(tekst_emaila) > MAKS_ANALIZIRANIH_ZNAKOVA
    analizirani_tekst = tekst_emaila[:MAKS_ANALIZIRANIH_ZNAKOVA]

    ulazi = analiziraj_email(analizirani_tekst, nacin_recnik=nacin_recnika)

    # Mreža dobija iste četiri karakteristike i vraća samo peti ulaz. Ako
    # model ne postoji ili ne odgovara rečniku, vrednost je neutralna 50 i
    # sistem se ponaša kao čist fazi sistem.
    nn_pouzdanje = pouzdanje_nn(ulazi, ulazi.get("recnik", nacin_recnika))

    rezultat_fis = pokreni_fis(
        ulazi["kljucne_reci"],
        ulazi["broj_linkova"],
        ulazi["caps_procenat"],
        ulazi["interpunkcija"],
        nn_pouzdanje,
    )

    return {
        # Vidljivi tekst se šalje samo u objasnjenje.tekst; duplo slanje celog
        # teksta je na ulazu od 10.000 znakova pravilo odgovor većim za ~10 KB.
        "skraceno":        skraceno,
        "prekratak_tekst": len(tekst_emaila) < NAJMANJE_ZNAKOVA_ZA_PROCENU,
        "recnik":          ulazi.get("recnik", nacin_recnika),
        "kljucne_reci":    ulazi["kljucne_reci"],
        "broj_linkova":    ulazi["broj_linkova"],
        "caps_procenat":   ulazi["caps_procenat"],
        "interpunkcija":   ulazi["interpunkcija"],
        "nn_pouzdanje":    round(nn_pouzdanje, 2),
        "spam_score":      rezultat_fis["spam_score"],
        "kategorija":      rezultat_fis["kategorija"],
        "objasnjenje": {
            "tekst":           ulazi.get("vidljivi_tekst", ""),
            "pokrivene_reci":  ulazi.get("pokrivene_reci", []),
            "oznake":          ulazi.get("oznake", []),
            "aktivna_pravila": rezultat_fis.get("aktivna_pravila", []),
            "ulazi":           rezultat_fis.get("ulazi", {}),
        },
    }


def _verzija_podataka() -> tuple:
    """Vremena izmene rečnika i modela, da demo keš ne ostane zastareo."""
    putanje = [
        *(KOREN / "podaci").glob("recnik_naucen_*.json"),
        *(KOREN / "podaci").glob("model_nn_*.joblib"),
    ]
    verzije = []
    for putanja in putanje:
        try:
            verzije.append(int(putanja.stat().st_mtime))
        except OSError:
            verzije.append(0)
    return tuple(verzije)


@lru_cache(maxsize=8)
def _demo_primeri_kes(jezik: str, verzija: tuple) -> dict:
    primeri = ucitaj_sve_primere(jezik)
    izbor = {}
    for oznaka, ocekivana in KATEGORIJA_PO_OZNAKI.items():
        grupa = [primer for primer in primeri if primer["kategorija"] == oznaka]
        if not grupa:
            continue
        # Prvi primer čija se ocena poklapa sa oznakom. Time demo prikazuje
        # ono što interfejs obećava, a ne slučajan pogodak.
        izabran = None
        for primer in grupa:
            rezultat = _analiziraj_tekst(primer["tekst"], "auto")
            if izabran is None:
                izabran = (primer, rezultat)
            if rezultat["kategorija"] == ocekivana:
                izabran = (primer, rezultat)
                break
        primer, rezultat = izabran
        izbor[oznaka] = {
            "posaljilac": primer["posaljilac"],
            "tema": primer["tema"],
            "tekst": primer["tekst"],
            "rezultat": rezultat,
        }
    return izbor


def _demo_primeri(jezik: str) -> dict:
    return _demo_primeri_kes(jezik, _verzija_podataka())


def _prikazi_stranicu(jezik: str):
    """Renderuje dashboard na traženom jeziku.

    Crawler ne izvršava skripte, pa ceo početni HTML dolazi iz JSON prevoda.
    ``engine.js`` posle preuzima dinamične delove.
    """
    prevod = PREVODI_STRANICE[jezik]
    kanonski = url_for("index" if jezik == "en" else "index_sr", _external=True)
    alternative = {
        "en": url_for("index", _external=True),
        "sr": url_for("index_sr", _external=True),
    }
    og_slika = url_for("static", filename="og-kartica.png", _external=True)
    # Stranici ne treba ``skupovi`` (alias za ``izlazi``); endpoint ga zadržava
    # zbog starijih klijenata, ali u ugrađenom JSON-u bi bio duplikat.
    skupovi_podaci = _podaci_skupova()
    skupovi_podaci.pop("skupovi", None)
    strukturirani_podaci = {
        "@context": "https://schema.org",
        "@type": "WebApplication",
        "name": "Fuzzy Guard",
        "url": kanonski,
        "description": prevod["opis"],
        "applicationCategory": "SecurityApplication",
        "operatingSystem": "Any",
        "inLanguage": jezik,
        "isAccessibleForFree": True,
        "license": "https://creativecommons.org/licenses/by-nc-sa/4.0/",
        "image": og_slika,
    }
    return render_template(
        "dashboard.html",
        maks_znakova=MAKS_ANALIZIRANIH_ZNAKOVA,
        stranica=prevod,
        prevedi=ucitaj_prevod(jezik),
        kanonski=kanonski,
        alternative=alternative,
        og_slika=og_slika,
        strukturirani_podaci=strukturirani_podaci,
        skupovi_podaci=skupovi_podaci,
        demo_podaci=_demo_primeri(jezik),
        naslovi_jezika={
            "en": PREVODI_STRANICE["en"]["naslov"],
            "sr": PREVODI_STRANICE["sr"]["naslov"],
        },
        opisi_jezika={
            "en": PREVODI_STRANICE["en"]["opis"],
            "sr": PREVODI_STRANICE["sr"]["opis"],
        },
    )


@app.route("/analiziraj", methods=["POST"])
def analiziraj():
    if not _dozvoli_zahtev(request.remote_addr or "nepoznat"):
        return _odgovor_previse_zahteva()

    if request.is_json:
        podaci = request.get_json(silent=True)
        if not isinstance(podaci, dict):
            return jsonify({"greska": "Telo zahteva mora biti JSON objekat."}), 400
    else:
        podaci = request.form

    tekst_emaila = podaci.get("tekst", "")
    nacin_recnika = podaci.get("recnik", "auto")

    if not isinstance(tekst_emaila, str):
        return jsonify({"greska": "Tekst emaila mora biti string."}), 400
    if nacin_recnika not in VALIDNI_RECNICI:
        nacin_recnika = "auto"

    tekst_emaila = tekst_emaila.strip()
    if not tekst_emaila:
        return jsonify({"greska": "Tekst emaila je prazan."}), 400

    return jsonify(_analiziraj_tekst(tekst_emaila, nacin_recnika))


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(debug=False, host="127.0.0.1", port=port)
