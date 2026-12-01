import html
import json
import os
import re
from itertools import chain, islice
from pathlib import Path
from typing import Optional

from obrada_teksta.podudaranje import pronadji_poklapanja

PUTANJA_PRIMERI = Path(__file__).parent.parent / "primeri.txt"
PUTANJA_RECNICI = Path(__file__).parent.parent / "podaci"

# Naučeni rečnici po jeziku. Runtime koristi njih; ručni rečnik postoji samo
# u neuronska_mreza/legacy_recnik.py za evaluacioni baseline.
RECNICI_PO_JEZIKU = {
    "en": PUTANJA_RECNICI / "recnik_naucen_en.json",
    "sr": PUTANJA_RECNICI / "recnik_naucen_sr.json",
}

# en         - samo engleski naučeni rečnik
# sr         - samo srpski naučeni rečnik
# kombinovano - oba
# auto       - jezik se određuje iz same poruke; kratak/mešovit tekst koristi oba
VALIDNI_RECNICI = ("en", "sr", "kombinovano", "auto")
NACIN_RECNIKA = os.environ.get("FUZZY_GUARD_RECNIK", "kombinovano").strip().lower()

_RECNICI_KEŠ = {}

# --- detekcija jezika poruke ---------------------------------------------

_SRPSKA_SLOVA = frozenset("čćšžđ")
_SRPSKE_RECI = frozenset("""
    i je na za da se ne su u sa od do koji koja koje ovo ovaj ova vas vaš
    vasa vaša vase vaše molimo postovani poštovani dragi gospodine gospodjo
    obavestenje obaveštenje paket isporuka uplata racun račun kliknite ponuda
    nagrada besplatno hitno proverite proveriti obavezno rok danas sutra poruka
    adresa podaci nalog novac isplata zarada dobitak potvrdite posaljite
    pošaljite otvorite kupite jeftino tablete sada ograniceno ograničeno
    dobitnik gotovina garancija investicija kredit prihod odobreno primite
    kontaktirajte cena porucite poručite bezbednost banka poklon
""".split())

_ENGLESKE_RECI = frozenset("""
    the and you your to of is are this that with for from click link offer
    free prize urgent account verify payment today limited dear sir guarantee
    guaranteed investment mortgage loan credit profit reward approved income
    dollars receive contact buy cheap pills now winner cash bonus message
    please here will can not have price order shipping delivery confirm
    update security bank pay money gift
""".split())


def detektuj_jezik(tekst: str) -> str:
    """Vraća ``en``, ``sr`` ili ``kombinovano`` za dati tekst.

    Kratak ili nejasan tekst pada na oba rečnika, da se ne izgubi pogodak
    samo zato što detekcija nije sigurna.
    """
    tekst = (tekst or "").lower()
    slova = [karakter for karakter in tekst if karakter.isalpha()]
    if len(slova) < 20:
        return "kombinovano"

    reci = re.findall(r"[a-zčćšžđ]+", tekst)
    srpski_poeni = 3 * sum(1 for karakter in tekst if karakter in _SRPSKA_SLOVA)
    srpski_poeni += sum(1 for rec in reci if rec in _SRPSKE_RECI)
    engleski_poeni = sum(1 for rec in reci if rec in _ENGLESKE_RECI)

    if srpski_poeni >= engleski_poeni + 2 and srpski_poeni >= 2:
        return "sr"
    if engleski_poeni >= srpski_poeni + 2 and engleski_poeni >= 2:
        return "en"
    return "kombinovano"

# --- normalizacija teksta -------------------------------------------------

_UZORAK_LINKA = re.compile(r"(?i)\b(?:https?://|hxxps?://|www\.)[^\s<>\"']+")
_UZORAK_HREF = re.compile(r"(?i)href\s*=\s*[\"']([^\"']+)[\"']")
# Oznaka koja otvara ``<script>`` ili ``<style>``. ``[^<>]`` ne prelazi preko
# druge otvorene zagrade, pa se na ulazu punom znakova "<" ne skenira do kraja
# teksta za svaku poziciju. Sa ``[^>]*`` je 10.000 znakova "<script>" trošilo
# preko sekunde procesora po zahtevu, a ``/analiziraj`` je javni endpoint.
_UZORAK_SKRIPT_OTVARANJE = re.compile(r"(?i)<(script|style)\b[^<>]*>")
# Oznaka mora da počne slovom posle "<" ili "</". Bez toga bi poređenje
# "Price < 100 EUR and quantity > 5" izgledalo kao oznaka i ceo komad teksta
# bi nestao iz analize.
_UZORAK_TAG = re.compile(r"(?s)</?[A-Za-z][^<>]*>")
_UZORAK_PREKIDA = re.compile(r"(?i)<br\s*/?>|</p>|</div>|</li>|</tr>|</h[1-6]>")
_UZORAK_CAPS = re.compile(r"\b[A-Z\u010c\u0106\u0160\u017d\u0110]{3,}\b")
_UZORAK_INTERPUNKCIJA = re.compile(r"[!?]+")


def _ukloni_skriptove(tekst: str) -> str:
    """Uklanja sadržaj ``<script>`` i ``<style>`` blokova u jednom prolazu.

    ``str.find`` pomera poziciju napred posle svakog bloka, pa je ukupan rad
    linearan. Lenji ``.*?`` regularni izraz je na nezatvorenom bloku skenirao
    do kraja teksta za svako otvaranje.
    """
    tekst_mali = tekst.lower()
    if "</script" not in tekst_mali and "</style" not in tekst_mali:
        # Nema nijedne zatvarajuće oznake, pa nema šta da se ukloni.
        return tekst

    delovi = []
    pozicija = 0
    for poklapanje in _UZORAK_SKRIPT_OTVARANJE.finditer(tekst):
        if poklapanje.start() < pozicija:
            # Ovo otvaranje je već uklonjeno zajedno sa svojim blokom.
            continue
        ime_oznake = poklapanje.group(1).lower()
        pocetak_zatvaranja = tekst_mali.find("</" + ime_oznake, poklapanje.end())
        if pocetak_zatvaranja == -1:
            # Blok nije zatvoren: oznaka se briše kao obična oznaka, a tekst
            # posle nje ostaje vidljiv.
            continue
        kraj_zatvaranja = tekst_mali.find(">", pocetak_zatvaranja)
        if kraj_zatvaranja == -1:
            kraj_zatvaranja = len(tekst) - 1
        delovi.append(tekst[pozicija:poklapanje.start()])
        pozicija = kraj_zatvaranja + 1

    delovi.append(tekst[pozicija:])
    return " ".join(delovi)


def _ocisti_html(tekst: str) -> str:
    """Uklanja HTML i vraća vidljivi tekst.

    Redosled je bitan. Oznake se uklanjaju pre dekodiranja entiteta, pa
    poređenje sa ``<`` i ``>`` ostaje u tekstu. Posle dekodiranja se prolaz
    ponavlja, jer entitet može da sakrije oznaku (``&lt;b&gt;``). Bez drugog
    prolaza bi takva oznaka ostala u tekstu i kvarno uticala na brojanje
    interpunkcije i velikih slova.
    """
    tekst = _ukloni_skriptove(tekst)
    tekst = _UZORAK_PREKIDA.sub(" ", tekst)
    tekst = _UZORAK_TAG.sub(" ", tekst)
    tekst = html.unescape(tekst)
    tekst = _ukloni_skriptove(tekst)
    tekst = _UZORAK_TAG.sub(" ", tekst)
    return re.sub(r"\s+", " ", tekst).strip()


def _izvuci_linkove(tekst: str) -> list:
    """Vraća najviše 10 jedinstvenih linkova iz teksta i href atributa.

    Broj linkova se ionako ograničava na 10, pa nema smisla materializovati
    sve pogotke u tekstu od 10.000 znakova.
    """
    ocisceni = []
    vidjeni = set()
    kandidati = chain(
        (poklapanje.group(1) for poklapanje in _UZORAK_HREF.finditer(tekst)),
        (poklapanje.group(0) for poklapanje in _UZORAK_LINKA.finditer(tekst)),
    )
    for link in kandidati:
        link = html.unescape(link).strip().rstrip(".,;:!?)]}>\"'")
        if not link:
            continue
        link = re.sub(r"(?i)^hxxp", "http", link)
        if link.lower().startswith("www."):
            link = "http://" + link
        link = link.lower()
        if link in vidjeni:
            continue
        vidjeni.add(link)
        ocisceni.append(link)
        if len(ocisceni) >= 10:
            break
    return ocisceni


# --- naučeni rečnici ------------------------------------------------------

def ucitaj_nauceni_recnik(jezik: str = "en") -> dict:
    """Učitava naučeni rečnik za jezik. Vraća {} ako ga nema.

    Keš se osvežava kada se fajl promeni (mtime), pa retreniranje rečnika ne
    zahteva restart servera.
    """
    putanja = RECNICI_PO_JEZIKU.get(jezik)
    if putanja is None:
        return {}

    try:
        vreme = putanja.stat().st_mtime
    except OSError:
        _RECNICI_KEŠ.pop(jezik, None)
        return {}

    keširan = _RECNICI_KEŠ.get(jezik)
    if keširan and keširan[0] == vreme:
        return keširan[1]

    try:
        podaci = json.loads(putanja.read_text(encoding="utf-8"))
        recnik = {
            termin: float(tezina)
            for termin, tezina in podaci.get("tezine", {}).items()
        }
    except (OSError, ValueError, AttributeError):
        recnik = {}

    _RECNICI_KEŠ[jezik] = (vreme, recnik)
    return recnik


def _termini_za_nacin(nacin_recnik: str, legacy_recnik=None) -> list:
    """Vraća listu (termin, tezina, izvor) za izabrani rečnik."""
    if nacin_recnik == "legacy":
        if legacy_recnik is None:
            from neuronska_mreza.legacy_recnik import termini as legacy_termini
            legacy_recnik = dict(
                (termin, tezina) for termin, tezina, _ in legacy_termini()
            )
        return [(termin, tezina, "rucni") for termin, tezina in legacy_recnik.items()]

    jezici = ("en", "sr") if nacin_recnik == "kombinovano" else (nacin_recnik,)
    termini = []
    for jezik in jezici:
        for termin, tezina in ucitaj_nauceni_recnik(jezik).items():
            termini.append((termin, tezina, jezik))
    return termini


def _izracunaj_kljucne_reci(tekst: str, nacin_recnik: str, legacy_recnik=None):
    """Vraća (evidencija 0-10, lista najjačih pogodaka za objašnjenje)."""
    return pronadji_poklapanja(
        tekst,
        _termini_za_nacin(nacin_recnik, legacy_recnik),
        keš_kljuc=_kljuc_indeksa(nacin_recnik, legacy_recnik),
    )


def _kljuc_indeksa(nacin_recnik: str, legacy_recnik=None):
    """Ključ keša terminskog indeksa; menja se kada se rečnik promeni.

    ``legacy`` rečnik može da bude proizvoljan dict, pa se za njega indeks ne
    kešira. Za naučene rečnike mtime je dovoljan: fajl se menja samo pri
    ponovnom treniranju.
    """
    if nacin_recnik == "legacy" or legacy_recnik is not None:
        return None

    jezici = ("en", "sr") if nacin_recnik == "kombinovano" else (nacin_recnik,)
    delovi = []
    for jezik in jezici:
        putanja = RECNICI_PO_JEZIKU.get(jezik)
        if putanja is None:
            return None
        try:
            delovi.append((jezik, putanja.stat().st_mtime))
        except OSError:
            return None
    return (nacin_recnik, tuple(delovi))


# --- analiza --------------------------------------------------------------

def analiziraj_email(
    tekst: str,
    nacin_recnik: Optional[str] = None,
    legacy_recnik=None,
) -> dict:
    vidljivi_tekst = _ocisti_html(tekst)
    izabrani_recnik = (nacin_recnik or NACIN_RECNIKA).strip().lower()
    if izabrani_recnik == "auto":
        izabrani_recnik = detektuj_jezik(vidljivi_tekst)

    broj_kljucnih_reci, pogodjene_reci = _izracunaj_kljucne_reci(
        vidljivi_tekst,
        izabrani_recnik,
        legacy_recnik=legacy_recnik,
    )

    pronadjeni_linkovi = _izvuci_linkove(tekst)
    broj_linkova = min(len(pronadjeni_linkovi), 10)

    tekst_bez_linkova = _UZORAK_LINKA.sub(" ", vidljivi_tekst)

    sva_slova = [karakter for karakter in tekst_bez_linkova if karakter.isalpha()]
    if sva_slova:
        velika_slova = sum(1 for karakter in sva_slova if karakter.isupper())
        caps_procenat = (velika_slova / len(sva_slova)) * 100
    else:
        caps_procenat = 0.0

    broj_uzvika = tekst_bez_linkova.count('!')
    broj_upitnika = tekst_bez_linkova.count('?')
    ukupno_karaktera = len(tekst_bez_linkova.replace(' ', ''))
    if ukupno_karaktera > 0:
        interpunkcija = round(((broj_uzvika + broj_upitnika) / ukupno_karaktera) * 100, 2)
    else:
        interpunkcija = 0.0

    oznake = [
        {
            "tip": "link",
            "pozicije": [
                list(poklapanje.span())
                for poklapanje in islice(_UZORAK_LINKA.finditer(vidljivi_tekst), 50)
            ],
        },
        {
            "tip": "caps",
            "pozicije": [
                list(poklapanje.span())
                for poklapanje in islice(_UZORAK_CAPS.finditer(vidljivi_tekst), 50)
            ],
        },
        {
            "tip": "interpunkcija",
            "pozicije": [
                list(poklapanje.span())
                for poklapanje in islice(_UZORAK_INTERPUNKCIJA.finditer(vidljivi_tekst), 50)
            ],
        },
    ]

    return {
        "recnik":        izabrani_recnik,
        "kljucne_reci":  float(broj_kljucnih_reci),
        "broj_linkova":  float(broj_linkova),
        "caps_procenat": round(caps_procenat, 2),
        "interpunkcija": float(interpunkcija),
        "pokrivene_reci": pogodjene_reci,
        "oznake": oznake,
        "vidljivi_tekst": vidljivi_tekst,
    }


def _izdvoji_metapodatke(linije: list) -> tuple:
    posaljilac = tema = kategorija = ""
    ostatak = []

    for linija in linije:
        if not ostatak:
            if linija.startswith("From:"):
                posaljilac = linija[5:].strip()
                continue
            if linija.startswith("Subject:"):
                tema = linija[8:].strip()
                continue
            if linija.startswith("Category:"):
                kategorija = linija[9:].strip()
                continue
        ostatak.append(linija)

    return posaljilac, tema, kategorija, "\n".join(ostatak).strip()


_KEŠ_PRIMERA = {}


def _ucitaj_primere() -> dict:
    """Vraća ``{"en": [...], "sr": [...]}`` i kešira rezultat po mtime-u.

    Parsiranje ``primeri.txt`` je čitanje celog fajla i deljenje na blokove.
    Endpoint ``/primeri-svi`` je javni, pa bez keša svaki zahtev plaća taj rad.
    """
    if not PUTANJA_PRIMERI.exists():
        return {"en": [], "sr": []}

    try:
        vreme = PUTANJA_PRIMERI.stat().st_mtime
    except OSError:
        _KEŠ_PRIMERA.clear()
        return {"en": [], "sr": []}

    keširan = _KEŠ_PRIMERA.get("sve")
    if keširan and keširan[0] == vreme:
        return keširan[1]

    primeri_en = []
    primeri_sr = []
    try:
        sadrzaj = PUTANJA_PRIMERI.read_text(encoding="utf-8")
        blokovi = [b.strip() for b in sadrzaj.split("---") if b.strip()]

        for blok in blokovi:
            linije = blok.split("\n")
            if len(linije) < 2:
                continue
            tag = linije[0].strip().lower()

            posaljilac, tema, kategorija, tekst = _izdvoji_metapodatke(linije[1:])
            if not tekst:
                continue

            zapis = {
                "posaljilac": posaljilac,
                "tema": tema,
                "kategorija": kategorija,
                "tekst": tekst,
            }

            if tag.startswith("[en]"):
                primeri_en.append(zapis)
            elif tag.startswith("[sr]"):
                primeri_sr.append(zapis)
    except Exception:
        return {"en": [], "sr": []}

    podaci = {"en": primeri_en, "sr": primeri_sr}
    _KEŠ_PRIMERA["sve"] = (vreme, podaci)
    return podaci


def ucitaj_sve_primere(jezik: str = "en") -> list:
    return _ucitaj_primere().get(jezik, [])
