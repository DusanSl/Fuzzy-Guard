"""Regresioni testovi za fazi sistem.

Pokretanje iz korena projekta:

    python -m pytest
"""

from pathlib import Path

import skfuzzy as fuzz

from obrada_teksta.analizator import analiziraj_email, detektuj_jezik, ucitaj_nauceni_recnik
from obrada_teksta.analizator import _izracunaj_kljucne_reci
from obrada_teksta.podudaranje import pronadji_poklapanja
from neuronska_mreza.legacy_recnik import SPAM_RECNIK_RECI, termini as legacy_termini
from neuronska_mreza.predikcija import NEUTRALNO, pouzdanje_nn
from fazi.pravila import fuzzifikuj, sastavi_pravila
from fazi.zakljucivanje import pokreni_fis
from fazi.skupovi import x_spam_score, izlazni_skupovi, KATEGORIJA_PO_SKUPU

PUTANJA_PRIMERI = Path(__file__).parent.parent / "primeri.txt"


def ucitaj_primere() -> list:
    sadrzaj = PUTANJA_PRIMERI.read_text(encoding="utf-8")
    blokovi = [blok.strip() for blok in sadrzaj.split("---") if blok.strip()]
    return [blok.split("\n", 1)[1] for blok in blokovi]


def analiziraj_tekst(tekst: str) -> dict:
    ulazi = analiziraj_email(tekst)
    nn = pouzdanje_nn(ulazi, "kombinovano")
    return pokreni_fis(
        ulazi["kljucne_reci"],
        ulazi["broj_linkova"],
        ulazi["caps_procenat"],
        ulazi["interpunkcija"],
        nn,
    )


def izracunaj_kategoriju(spam_score: float) -> str:
    clanstva = {
        ime: float(fuzz.interp_membership(x_spam_score, skup, spam_score))
        for ime, skup in izlazni_skupovi.items()
    }
    if max(clanstva.values()) == 0:
        return "SUMNJIVO"
    return KATEGORIJA_PO_SKUPU[max(clanstva, key=clanstva.get)]


def test_pokrivenost_celog_univerzuma():
    """Nijedna kombinacija ulaza ne sme da ostavi nijedno pravilo neaktivno."""
    for kljucne_reci in range(0, 11):
        for broj_linkova in range(0, 11):
            for caps_procenat in range(0, 101, 10):
                for interpunkcija in range(0, 101, 10):
                    for nn in (0, 50, 100):
                        mu = fuzzifikuj(
                            kljucne_reci, broj_linkova, caps_procenat,
                            interpunkcija, nn,
                        )
                        jacine = [jacina for _, jacina, _, _ in sastavi_pravila(mu)]
                        assert max(jacine) > 0.0, (
                            "nijedno pravilo nije aktivno za",
                            kljucne_reci, broj_linkova, caps_procenat,
                            interpunkcija, nn,
                        )


def test_kategorija_je_saglasna_sa_skorom():
    for tekst in ucitaj_primere():
        rezultat = analiziraj_tekst(tekst)
        assert rezultat["kategorija"] == izracunaj_kategoriju(rezultat["spam_score"])


def test_skor_ostaje_u_opsegu():
    for tekst in ucitaj_primere():
        rezultat = analiziraj_tekst(tekst)
        assert 0.0 <= rezultat["spam_score"] <= 100.0


def test_rupa_izmedju_35_i_45_procenata_velikih_slova():
    """Nekad je skok sa 30% na 40% velikih slova obarao skor sa ~87 na 47."""
    na_trideset = pokreni_fis(3, 1, 30, 0, 50)
    na_cetrdeset = pokreni_fis(3, 1, 40, 0, 50)
    assert abs(na_trideset["spam_score"] - na_cetrdeset["spam_score"]) < 10


def test_ocigledan_spam_je_spam():
    rezultat = analiziraj_tekst(
        "DEAR SIR, YOUR MORTGAGE SETTLEMENT IS GUARANTEED! CLICK LINK "
        "http://a.com http://b.com http://c.com NOW!!!"
    )
    assert rezultat["kategorija"] == "SPAM"
    assert rezultat["spam_score"] >= 70


def test_obican_email_je_legitiman():
    rezultat = analiziraj_tekst(
        "Hi, just wanted to confirm our meeting tomorrow at 3pm. "
        "Let me know if that works for you."
    )
    assert rezultat["kategorija"] == "LEGITIMAN"
    assert rezultat["spam_score"] < 20


def test_interpunkcija_ne_okida_agresivno_previse_rano():
    """12% interpunkcije nekad je davalo 'agresivnu' pripadnost 0.67."""
    rezultat = pokreni_fis(0, 0, 30, 12, 50)
    assert rezultat["kategorija"] == "LEGITIMAN"
    assert rezultat["spam_score"] < 25


def test_primeri_daju_dovoljno_razlicitih_skorova():
    skorovi = {round(analiziraj_tekst(tekst)["spam_score"], 2) for tekst in ucitaj_primere()}
    assert len(skorovi) >= 25


def test_srpski_recnik_je_naucen():
    """Srpski rečnik je naučen iz hibridnog srpskog korpusa, ne ručno."""
    recnik = ucitaj_nauceni_recnik("sr")
    assert len(recnik) > 50
    assert any(
        any(znak in termin for znak in "čćšžđ")
        for termin in recnik
    )


def test_nauceni_recnici_se_ucitavaju():
    for jezik in ("en", "sr"):
        recnik = ucitaj_nauceni_recnik(jezik)
        assert isinstance(recnik, dict)
        assert len(recnik) > 0
        assert all(tezina > 0 for tezina in recnik.values())


def test_detektuje_engleski_tekst():
    tekst = (
        "Dear sir, your account will be closed. Click the link and verify "
        "your payment today to receive your prize."
    )
    assert detektuj_jezik(tekst) == "en"


def test_detektuje_srpski_tekst():
    tekst = (
        "Poštovani, vaš paket čeka na isporuku. Proverite podatke naloga "
        "i potvrdite uplatu danas."
    )
    assert detektuj_jezik(tekst) == "sr"


def test_kratak_tekst_koristi_oba_recnika():
    assert detektuj_jezik("Hi") == "kombinovano"
    assert detektuj_jezik("Dear sir, vaš paket") == "kombinovano"


def test_kombinovani_recnik_spaja_oba_jezika():
    en = set(ucitaj_nauceni_recnik("en"))
    sr = set(ucitaj_nauceni_recnik("sr"))
    assert en
    assert sr
    assert en != sr
    zajednicki = en & sr
    # Termini koji se poklope ne smeju da se saberu dvaput.
    for termin in list(zajednicki)[:5]:
        assert _izracunaj_kljucne_reci(termin, "kombinovano")[0] <= 2.0


def test_legacy_baseline_radi_bez_naucenog_recnika():
    """Stari ručni rečnik ostaje dostupan samo za evaluaciju."""
    recnik = dict((termin, tezina) for termin, tezina, _ in legacy_termini())
    assert _izracunaj_kljucne_reci(
        "free prize", "legacy", legacy_recnik=recnik
    )[0] == 1.0
    assert "free" in SPAM_RECNIK_RECI


def test_fraza_ne_sabira_svoje_delove():
    termini = [("free", 1.0, "en"), ("prize", 1.0, "en"), ("free prize", 1.0, "en")]
    evidencija, pogodci = pronadji_poklapanja("free prize", termini)
    assert evidencija == 1.0
    assert [p["rec"] for p in pogodci] == ["free prize"]


def test_fraza_ne_prelazi_granicu_recenice():
    termini = [("click here", 1.0, "en")]
    assert pronadji_poklapanja("click. Here is a link", termini)[0] == 0.0
    assert pronadji_poklapanja("click, here please", termini)[0] == 1.0


def test_pozicije_rade_kada_lower_promeni_duzinu():
    rezultat = analiziraj_email("\u0130stanbul dear sir")
    pozicije = rezultat["pokrivene_reci"][0]["pozicije"][0]
    assert rezultat["vidljivi_tekst"][pozicije[0]:pozicije[1]] == "dear sir"


def test_html_se_uklanja_pre_analize():
    obican = analiziraj_email("DEAR SIR mortgage guaranteed")
    html = analiziraj_email("<html><body><p>DEAR <b>SIR</b> mortgage guaranteed</p></body></html>")
    assert obican["kljucne_reci"] == html["kljucne_reci"]
    assert obican["caps_procenat"] == html["caps_procenat"]


def test_leet_speak_se_prepoznaje():
    assert analiziraj_email("gu4r4nt33d")["kljucne_reci"] >= 1


def test_homoglifi_se_prepoznaju():
    assert analiziraj_email("guarant\u0435\u0435d")["kljucne_reci"] >= 1


def test_www_i_hxxp_linkovi_se_broje():
    assert analiziraj_email("visit www.example.com and hxxp://evil.net")["broj_linkova"] == 2


def test_link_iz_href_atributa():
    assert analiziraj_email('<a href="http://x.com">click</a>')["broj_linkova"] == 1


def test_api_vraca_objasnjenje():
    from main import app
    klijent = app.test_client()
    odgovor = klijent.post(
        "/analiziraj", json={"tekst": "Dear sir, this mortgage settlement is guaranteed."}
    ).get_json()
    assert "objasnjenje" in odgovor
    assert odgovor["objasnjenje"]["pokrivene_reci"]
    assert "aktivna_pravila" in odgovor["objasnjenje"]


def test_objasnjenje_sadrzi_ulaze_pozicije_i_uslove():
    from main import app
    klijent = app.test_client()
    odgovor = klijent.post(
        "/analiziraj", json={"tekst": "Dear sir, this mortgage settlement is guaranteed."}
    ).get_json()
    objasnjenje = odgovor["objasnjenje"]

    assert objasnjenje["tekst"]
    assert set(objasnjenje["ulazi"]) == {
        "kljucne_reci", "broj_linkova", "caps_procenat", "interpunkcija",
        "nn_pouzdanje",
    }
    assert objasnjenje["pokrivene_reci"]
    prvo = objasnjenje["pokrivene_reci"][0]
    assert prvo["pozicije"]
    pocetak, kraj = prvo["pozicije"][0]
    assert objasnjenje["tekst"][pocetak:kraj].lower() == prvo["rec"]

    assert objasnjenje["aktivna_pravila"]
    assert objasnjenje["aktivna_pravila"][0]["uslov_sr"]
    assert objasnjenje["aktivna_pravila"][0]["uslov_en"]


def test_oznake_za_link_caps_i_interpunkciju():
    from main import app
    tekst = "CONGRATULATIONS!!! Visit http://example.com NOW!"
    objasnjenje = app.test_client().post(
        "/analiziraj", json={"tekst": tekst}
    ).get_json()["objasnjenje"]

    grupe = {grupa["tip"]: grupa["pozicije"] for grupa in objasnjenje["oznake"]}
    assert grupe["link"] and grupe["caps"] and grupe["interpunkcija"]

    for pozicije in grupe.values():
        for pocetak, kraj in pozicije:
            assert objasnjenje["tekst"][pocetak:kraj]

    pocetak, kraj = grupe["link"][0]
    assert "http://example.com" in objasnjenje["tekst"][pocetak:kraj]

    pocetak, kraj = grupe["caps"][0]
    assert objasnjenje["tekst"][pocetak:kraj].isupper()

    pocetak, kraj = grupe["interpunkcija"][0]
    assert set(objasnjenje["tekst"][pocetak:kraj]) <= set("!?")


def test_svako_pravilo_ima_opis():
    from fazi.pravila import OPISI_PRAVILA, sastavi_pravila
    mu = fuzzifikuj(5, 1, 20, 10, 50)
    for naziv, _, _, _ in sastavi_pravila(mu):
        assert naziv in OPISI_PRAVILA
        assert OPISI_PRAVILA[naziv]["sr"]
        assert OPISI_PRAVILA[naziv]["en"]


def test_nn_ne_odlucuje_sam():
    """Visoko pouzdanje mreže samo po sebi nikad ne daje SPAM."""
    for nn in (55, 75, 99, 100):
        rezultat = pokreni_fis(0, 0, 5, 0, nn)
        assert rezultat["kategorija"] != "SPAM"

    # Umeren dokaz iz teksta (tri linka) i dalje nije dovoljan za SPAM.
    assert pokreni_fis(0, 3, 5, 0, 100)["kategorija"] != "SPAM"


def test_n_pravila_traze_dokaz_iz_teksta():
    """Bez reči i linkova nijedno n pravilo se ne aktivira."""
    mu = fuzzifikuj(0, 0, 0, 0, 100)
    aktivna = {naziv for naziv, jacina, _, _ in sastavi_pravila(mu) if jacina > 0}
    assert not ({"n01", "n02"} & aktivna)


def test_nisko_pouzdanje_ublazava_samo_linkove():
    """Isti linkovi, niže pouzdanje mreže -> niža ocena (n02)."""
    nisko = pokreni_fis(0, 9, 5, 0, 10)
    visoko = pokreni_fis(0, 9, 5, 0, 90)
    assert nisko["spam_score"] < visoko["spam_score"]


def test_nn_pouzdanje_je_u_opsegu_i_neutralno_bez_modela():
    ulazi = {
        "kljucne_reci": 0.0,
        "broj_linkova": 0.0,
        "caps_procenat": 5.0,
        "interpunkcija": 0.0,
    }
    for nacin in ("en", "sr", "kombinovano"):
        assert 0.0 <= pouzdanje_nn(ulazi, nacin) <= 100.0
    # legacy nema model: uvek neutralno, pa se n pravila ne aktiviraju.
    assert pouzdanje_nn(ulazi, "legacy") == NEUTRALNO


def test_nn_polje_u_api_odgovoru():
    from main import app
    odgovor = app.test_client().post(
        "/analiziraj", json={"tekst": "Dear sir, this mortgage settlement is guaranteed."}
    ).get_json()
    assert 0.0 <= odgovor["nn_pouzdanje"] <= 100.0
    assert "nn_pouzdanje" in odgovor["objasnjenje"]["ulazi"]


def test_skupovi_endpoint_vraca_sest_skupova():
    from main import app
    podaci = app.test_client().get("/skupovi").get_json()
    assert len(podaci["izlazi"]) == 6
    for skup in podaci["izlazi"]:
        assert skup["tip"] in ("trimf", "trapmf")
        assert len(skup["params"]) in (3, 4)
        assert skup["kategorija"] in ("LEGITIMAN", "SUMNJIVO", "SPAM")
        assert skup["naziv"]


def test_dashboard_ima_nove_elemente():
    from main import app
    html = app.test_client().get("/").get_data(as_text=True)
    for element in ("spektar", "rezultat", "pogled-sadrzaj", "tema-dugme", "istorija-lista"):
        assert element in html
    assert "uzorak-indikator" not in html


def test_srpski_primeri_imaju_dijakritike():
    from obrada_teksta.analizator import ucitaj_sve_primere
    primer = next(
        p for p in ucitaj_sve_primere("sr") if "Osvojili ste" in p["tekst"]
    )
    assert "Čestitamo" in primer["tekst"]
    assert "?" not in primer["tekst"]


def test_svaka_kategorija_ima_primere():
    from obrada_teksta.analizator import ucitaj_sve_primere
    for jezik in ("en", "sr"):
        lista = ucitaj_sve_primere(jezik)
        for kategorija in ("legitiman", "sumnjiv", "prevara"):
            assert any(p["kategorija"] == kategorija for p in lista)


def test_ocigledan_spam_nije_u_legitiman_grupi():
    from obrada_teksta.analizator import ucitaj_sve_primere
    sve = ucitaj_sve_primere("en") + ucitaj_sve_primere("sr")
    legit = " ".join(p["tekst"] for p in sve if p["kategorija"] == "legitiman").lower()
    assert "ticket 4471" not in legit
    assert "lucky holder" not in legit
    assert "uplatu do petka" not in legit
    assert "magacinu" not in legit


def test_analiziraj_prihvata_recnik():
    from main import app
    klijent = app.test_client()
    tekst = "mortgage"

    en = klijent.post(
        "/analiziraj", json={"tekst": tekst, "recnik": "en"}
    ).get_json()
    sr = klijent.post(
        "/analiziraj", json={"tekst": tekst, "recnik": "sr"}
    ).get_json()
    kombinovano = klijent.post(
        "/analiziraj", json={"tekst": tekst, "recnik": "kombinovano"}
    ).get_json()

    assert en["kljucne_reci"] > 0.0
    assert kombinovano["kljucne_reci"] >= en["kljucne_reci"]
    assert sr["kljucne_reci"] >= 0.0


def test_analiziraj_auto_bi_vraca_izabrani_recnik():
    from main import app
    klijent = app.test_client()
    tekst = (
        "Poštovani, vaš paket čeka na isporuku. Proverite podatke naloga "
        "i potvrdite uplatu danas."
    )
    odgovor = klijent.post(
        "/analiziraj", json={"tekst": tekst, "recnik": "auto"}
    ).get_json()
    assert odgovor["recnik"] == "sr"


def test_rate_limit_vraca_429(monkeypatch):
    from main import _zahtevi_po_ip, app

    _zahtevi_po_ip.clear()
    monkeypatch.setattr("main.GRANICA_ZAHTEVA", 2)
    klijent = app.test_client()
    tekst = "Dear sir, this mortgage settlement is guaranteed."

    try:
        assert klijent.post("/analiziraj", json={"tekst": tekst}).status_code == 200
        assert klijent.post("/analiziraj", json={"tekst": tekst}).status_code == 200
        odgovor = klijent.post("/analiziraj", json={"tekst": tekst})
        assert odgovor.status_code == 429
        assert odgovor.headers["Retry-After"] == "60"
    finally:
        _zahtevi_po_ip.clear()


def test_rate_limit_ogranicava_broj_ip_korpi(monkeypatch):
    from main import _dozvoli_zahtev, _zahtevi_po_ip

    _zahtevi_po_ip.clear()
    monkeypatch.setattr("main.MAKS_IP_KORPI", 3)

    try:
        for indeks in range(10):
            assert _dozvoli_zahtev(f"ip-{indeks}")
        assert len(_zahtevi_po_ip) == 3
        # Najnoviji klijent ostaje, najstariji se brišu.
        assert "ip-9" in _zahtevi_po_ip
        assert "ip-0" not in _zahtevi_po_ip
    finally:
        _zahtevi_po_ip.clear()


def test_bezbednosna_zaglavlja_i_kesiranje_statike():
    from main import app

    klijent = app.test_client()
    stranica = klijent.get("/")
    assert stranica.headers["X-Content-Type-Options"] == "nosniff"
    assert stranica.headers["X-Frame-Options"] == "DENY"
    assert "camera=()" in stranica.headers["Permissions-Policy"]
    assert stranica.headers["Cross-Origin-Opener-Policy"] == "same-origin"
    assert stranica.headers["Cache-Control"] == "no-store"

    statika = klijent.get("/static/izgled.css")
    assert statika.status_code == 200
    assert "immutable" in statika.headers["Cache-Control"]


def test_indeks_recnika_se_kesira():
    from obrada_teksta import podudaranje

    podudaranje._INDEKS_KEŠ.clear()
    try:
        prvi = podudaranje.pronadji_poklapanja(
            "free prize", [("free prize", 1.0, "en")], keš_kljuc=("test", 1)
        )
        assert prvi[0] == 1.0
        assert ("test", 1) in podudaranje._INDEKS_KEŠ

        # Isti ključ vraća isti indeks, i kada se prosledi drugi iterabil.
        drugi = podudaranje.pronadji_poklapanja(
            "free prize", [("nesto drugo", 2.0, "en")], keš_kljuc=("test", 1)
        )
        assert drugi[0] == 1.0
    finally:
        podudaranje._INDEKS_KEŠ.clear()


def test_kljuc_indeksa_zavisi_od_recnika():
    from obrada_teksta.analizator import _kljuc_indeksa

    assert _kljuc_indeksa("legacy") is None
    assert _kljuc_indeksa("en") != _kljuc_indeksa("kombinovano")


def test_nn_meta_provera():
    import sklearn

    from neuronska_mreza.predikcija import _meta_odgovara

    class LaznaMreza:
        hidden_layer_sizes = (16, 8)

    assert _meta_odgovara(
        LaznaMreza(), {"sklearn": sklearn.__version__, "arhitektura": [16, 8]}
    )[0]
    assert not _meta_odgovara(
        LaznaMreza(), {"sklearn": "0.0", "arhitektura": [16, 8]}
    )[0]
    assert not _meta_odgovara(
        LaznaMreza(), {"sklearn": sklearn.__version__, "arhitektura": [8, 8]}
    )[0]


def test_skupovi_endpoint_vraca_ulaze_i_izlaze():
    from main import app
    podaci = app.test_client().get("/skupovi").get_json()
    assert set(podaci["ulazi"]) == {
        "kljucne_reci", "broj_linkova", "caps_procenat", "interpunkcija",
        "nn_pouzdanje",
    }
    assert len(podaci["izlazi"]) == 6
    assert "skupovi" not in podaci
    for grupa in podaci["ulazi"].values():
        assert grupa
        for skup in grupa:
            assert skup["tip"] in ("trimf", "trapmf")
            assert len(skup["params"]) in (3, 4)


def test_izlazni_skupovi_pokrivaju_celi_univerzum():
    for skor in range(0, 101):
        # Tacno 22 je granica gde energicno zavrsava (trimf [10,13,22]), a
        # blago_sumnjiv pocinje (trimf [22,30,42]); pokreni_fis tada vraca
        # SUMNJIVO kroz eksplicitni fallback.
        if skor == 22:
            continue
        pripadnosti = [
            float(fuzz.interp_membership(x_spam_score, skup, skor))
            for skup in izlazni_skupovi.values()
        ]
        assert max(pripadnosti) > 0, f"nijedan izlazni skup nije aktivan na {skor}"


def test_analiziraj_odbija_neispravan_ulaz():
    from main import app
    klijent = app.test_client()

    assert klijent.post("/analiziraj", json={"tekst": None}).status_code == 400
    assert klijent.post("/analiziraj", json={"tekst": 123}).status_code == 400
    assert klijent.post("/analiziraj", json={"tekst": "   "}).status_code == 400


def test_analiziraj_odbija_json_koji_nije_objekat():
    from main import app
    klijent = app.test_client()

    assert klijent.post("/analiziraj", json=["tekst"]).status_code == 400
    assert klijent.post("/analiziraj", json="tekst").status_code == 400
    assert klijent.post("/analiziraj", json=42).status_code == 400


def test_iskljucena_n_pravila_ne_uticu_na_skor():
    """Sa ``nn_pravila=()`` peti ulaz ne sme da promeni ocenu.

    Isto ponašanje koristi evaluacija za red "čist fazi sistem", pa ovaj test
    čuva tu pretpostavku.
    """
    from fazi.zakljucivanje import pokreni_fis

    bez_mreze = pokreni_fis(4, 2, 10, 3, 0.0, nn_pravila=())
    sa_maksimalnom_mrezom = pokreni_fis(4, 2, 10, 3, 100.0, nn_pravila=())

    assert bez_mreze["spam_score"] == sa_maksimalnom_mrezom["spam_score"]
    assert not any(
        pravilo["pravilo"].startswith("n")
        for pravilo in sa_maksimalnom_mrezom["aktivna_pravila"]
    )


def test_izbor_n_pravila_menja_samo_n_pravila():
    from fazi.pravila import fuzzifikuj, sastavi_pravila

    mu = fuzzifikuj(6, 4, 30, 8, 90.0)
    bez_n = sastavi_pravila(mu, nn_pravila=())
    samo_n02 = sastavi_pravila(mu, nn_pravila=("n02",))
    sva = sastavi_pravila(mu)

    assert [naziv for naziv, _, _, _ in bez_n if naziv.startswith("n")] == []
    assert [naziv for naziv, _, _, _ in samo_n02 if naziv.startswith("n")] == ["n02"]
    assert [naziv for naziv, _, _, _ in sva if naziv.startswith("n")] == ["n01", "n02"]

    # p pravila ne smeju da zavise od izbora n pravila.
    assert [pravilo for pravilo in bez_n if not pravilo[0].startswith("n")] == [
        pravilo for pravilo in sva if not pravilo[0].startswith("n")
    ]


def test_kompresija_statike_se_kesira():
    from main import _kompresije, app

    _kompresije.clear()
    try:
        klijent = app.test_client()
        prvi = klijent.get("/static/izgled.css", headers={"Accept-Encoding": "gzip"})
        drugi = klijent.get("/static/izgled.css", headers={"Accept-Encoding": "gzip"})
        assert prvi.headers["Content-Encoding"] == "gzip"
        assert drugi.headers["Content-Encoding"] == "gzip"
        assert prvi.data == drugi.data
        assert _kompresije
    finally:
        _kompresije.clear()


def test_gzip_kompresuje_html_i_statiku():
    import gzip

    from main import app
    klijent = app.test_client()

    stranica = klijent.get("/", headers={"Accept-Encoding": "gzip"})
    assert stranica.headers.get("Content-Encoding") == "gzip"
    assert "Accept-Encoding" in stranica.headers.get("Vary", "")
    assert b"Fuzzy Guard" in gzip.decompress(stranica.data)

    # CSS se šalje u passthrough režimu; kompresija mora i tu da radi.
    stil = klijent.get("/static/izgled.css", headers={"Accept-Encoding": "gzip"})
    assert stil.headers.get("Content-Encoding") == "gzip"
    assert b"--pozadina" in gzip.decompress(stil.data)

    # Bez zaglavlja nema kompresije, ali Vary ostaje.
    obican = klijent.get("/")
    assert "Content-Encoding" not in obican.headers
    assert "Accept-Encoding" in obican.headers.get("Vary", "")


def test_healthz_robots_i_sitemap():
    from main import app
    klijent = app.test_client()

    assert klijent.get("/healthz").get_json() == {"status": "ok"}

    robots = klijent.get("/robots.txt")
    assert robots.status_code == 200
    assert robots.mimetype == "text/plain"
    assert "User-agent: *" in robots.get_data(as_text=True)
    assert "Sitemap:" in robots.get_data(as_text=True)

    sitemap = klijent.get("/sitemap.xml")
    assert sitemap.status_code == 200
    assert sitemap.mimetype == "application/xml"
    assert "<urlset" in sitemap.get_data(as_text=True)


def test_404_vraca_html_pregledacu_a_json_klijentu():
    from main import app
    klijent = app.test_client()

    pregledac = klijent.get("/nema-ove-stranice", headers={"Accept": "text/html"})
    assert pregledac.status_code == 404
    assert pregledac.mimetype == "text/html"
    assert "not found" in pregledac.get_data(as_text=True).lower()

    # API klijent ne šalje Accept: text/html, pa ostaje JSON.
    api = klijent.get("/nema-ove-stranice")
    assert api.status_code == 404
    assert api.mimetype == "application/json"
    assert "greska" in api.get_json()


def test_dashboard_ima_preskoci_link_i_meta_opis():
    from main import app
    tekst = app.test_client().get("/").get_data(as_text=True)

    assert 'class="preskoci"' in tekst
    assert 'href="#naslov-poruke"' in tekst
    assert 'name="description"' in tekst
    assert 'property="og:title"' in tekst
    assert 'rel="canonical"' in tekst


def test_stranica_učitava_samo_jedan_prevod_i_ugrađuje_skupove():
    from main import app
    klijent = app.test_client()

    en = klijent.get("/").get_data(as_text=True)
    assert "/prevodi/en.js" in en
    assert "/prevodi/sr.js" not in en
    assert 'id="podaci-skupova"' in en
    assert 'type="application/json"' in en

    sr = klijent.get("/sr/").get_data(as_text=True)
    assert "/prevodi/sr.js" in sr
    assert "/prevodi/en.js" not in sr


def test_srpska_stranica_ima_preveden_html():
    """Crawler ne izvršava skripte, pa telo mora da bude prevedeno na serveru."""
    from main import app

    sr = app.test_client().get("/sr/").get_data(as_text=True)
    assert ">Poruka<" in sr
    assert "Nalepite tekst emaila ovde" in sr
    assert ">Procena<" in sr
    assert ">Pokreni analizu<" in sr
    # Engleske oznake iz ranijeg šablona ne smeju da ostanu u telu.
    assert ">Message<" not in sr
    assert "Paste the email text here" not in sr

    en = app.test_client().get("/").get_data(as_text=True)
    assert ">Message<" in en
    assert ">Poruka<" not in en


def test_prevodi_imaju_iste_kljuceve():
    from veb.prevodi_interfejsa import ucitaj_prevod

    en = ucitaj_prevod("en")
    sr = ucitaj_prevod("sr")
    assert set(en) == set(sr)
    for kljuc in ("legenda", "kategorije", "opisiKategorija", "signali", "jedinice", "skupovi"):
        assert set(en[kljuc]) == set(sr[kljuc])
    assert en["skupovi"]["caps_blago_povisen"]
    assert sr["skupovi"]["caps_blago_povisen"]


def test_prevod_js_servira_prevod_kao_skriptu():
    from main import app
    klijent = app.test_client()

    odgovor = klijent.get("/prevodi/en.js")
    assert odgovor.status_code == 200
    assert odgovor.mimetype == "application/javascript"
    telo = odgovor.get_data(as_text=True)
    assert "window.prevodi.en =" in telo
    assert '"poruka": "Message"' in telo
    assert "max-age=3600" in odgovor.headers["Cache-Control"]

    assert klijent.get("/prevodi/xx.js").status_code == 404


def test_manifest_po_jeziku():
    from main import app
    klijent = app.test_client()

    en = klijent.get("/").get_data(as_text=True)
    assert "manifest_en.webmanifest" in en
    sr = klijent.get("/sr/").get_data(as_text=True)
    assert "manifest_sr.webmanifest" in sr


def test_entiteti_i_poređenja_ne_gube_tekst():
    """``Price < 100`` nije HTML oznaka i ne sme da nestane iz analize."""
    assert (
        analiziraj_email("Price < 100 EUR and quantity > 5 units.")["vidljivi_tekst"]
        == "Price < 100 EUR and quantity > 5 units."
    )
    assert (
        analiziraj_email("5 &lt; 10 and 20 &gt; 15")["vidljivi_tekst"]
        == "5 < 10 and 20 > 15"
    )


def test_html_oznake_i_entiteti_se_uklanjaju():
    assert analiziraj_email("<p>Hello <b>world</b></p>")["vidljivi_tekst"] == "Hello world"
    assert analiziraj_email("&lt;p&gt;Hello&lt;/p&gt;")["vidljivi_tekst"] == "Hello"
    assert analiziraj_email("<script>alert(1)</script>Visible")["vidljivi_tekst"] == "Visible"
    assert analiziraj_email("&lt;script&gt;alert(1)&lt;/script&gt;Visible")["vidljivi_tekst"] == "Visible"


def test_kategorija_odgovara_prikazanom_zaokruzenom_skoru():
    """Kategorija se izvodi iz istog zaokruženog broja koji interfejs prikazuje."""
    import random

    random.seed(7)
    for _ in range(3000):
        rezultat = pokreni_fis(
            random.randint(0, 10),
            random.randint(0, 10),
            random.uniform(0, 100),
            random.uniform(0, 100),
            random.uniform(0, 100),
        )
        assert rezultat["kategorija"] == izracunaj_kategoriju(rezultat["spam_score"]), (
            rezultat["spam_score"],
            rezultat["kategorija"],
        )


def test_fuzzifikuj_koristi_puna_imena_skupova():
    from fazi.skupovi import ULAZNI_SKUPOVI_DEFINICIJE

    mu = fuzzifikuj(4, 2, 30, 8, 60)
    for ulaz, skupovi in mu.items():
        assert set(skupovi) == set(ULAZNI_SKUPOVI_DEFINICIJE[ulaz]), ulaz


def test_demo_odgovara_oznakama_iz_primera():
    from main import _demo_primeri

    for jezik in ("en", "sr"):
        demo = _demo_primeri(jezik)
        assert set(demo) == {"legitiman", "sumnjiv", "prevara"}
        for oznaka, ocekivana in (
            ("legitiman", "LEGITIMAN"),
            ("sumnjiv", "SUMNJIVO"),
            ("prevara", "SPAM"),
        ):
            assert demo[oznaka]["rezultat"]["kategorija"] == ocekivana, (jezik, oznaka)


def test_kratak_tekst_dobija_napomenu():
    from main import app
    klijent = app.test_client()

    kratak = klijent.post("/analiziraj", json={"tekst": "!!!"}).get_json()
    assert kratak["prekratak_tekst"] is True

    dug = klijent.post(
        "/analiziraj",
        json={"tekst": "Dear sir, this mortgage settlement is guaranteed."},
    ).get_json()
    assert dug["prekratak_tekst"] is False


def test_robots_i_sitemap_se_kesiraju():
    from main import app
    klijent = app.test_client()

    for putanja in ("/robots.txt", "/sitemap.xml"):
        odgovor = klijent.get(putanja)
        assert "max-age=3600" in odgovor.headers["Cache-Control"], putanja

    stranica = klijent.get("/")
    assert stranica.headers["Cache-Control"] == "no-store"



def test_nema_inline_stilova_u_markapu():
    from main import app
    klijent = app.test_client()

    for putanja in ("/", "/sr/"):
        telo = klijent.get(putanja).get_data(as_text=True)
        posle_body = telo.split("<body>", 1)[1]
        assert "style=" not in posle_body
        assert "'unsafe-inline'" not in telo


def test_srpska_stranica_ima_hreflang_canonical_i_json_ld():
    from main import app
    klijent = app.test_client()

    odgovor = klijent.get("/sr/")
    assert odgovor.status_code == 200
    tekst = odgovor.get_data(as_text=True)

    assert 'lang="sr"' in tekst
    assert 'hreflang="en"' in tekst
    assert 'hreflang="sr"' in tekst
    assert 'hreflang="x-default"' in tekst
    assert 'rel="canonical" href="http://localhost/sr/"' in tekst
    assert 'property="og:image"' in tekst
    assert "WebApplication" in tekst
    assert "Nije nagađanje" in tekst

    engleski = klijent.get("/").get_data(as_text=True)
    assert 'rel="canonical" href="http://localhost/"' in engleski
    assert 'lang="en"' in engleski


def test_trusted_hosts_odbija_tuđi_domen(monkeypatch):
    from main import app

    monkeypatch.setitem(app.config, "TRUSTED_HOSTS", ["primer.test"])
    klijent = app.test_client()

    dozvoljen = klijent.get("/", base_url="http://primer.test")
    assert dozvoljen.status_code == 200

    odbijen = klijent.get("/", base_url="http://zlikovac.test")
    assert odbijen.status_code == 400


def test_greska_500_je_html_za_pregledač_a_json_za_klijenta(monkeypatch):
    from main import app

    def pukni():
        raise RuntimeError("test")

    monkeypatch.setattr("main._podaci_skupova", pukni)
    klijent = app.test_client()

    pregledac = klijent.get("/", headers={"Accept": "text/html"})
    assert pregledac.status_code == 500
    assert pregledac.mimetype == "text/html"
    assert 'lang="en"' in pregledac.get_data(as_text=True)

    api = klijent.get("/skupovi")
    assert api.status_code == 500
    assert api.get_json()["greska"]


def test_favicon_i_sitemap_alternate():
    from main import app
    klijent = app.test_client()

    ikona = klijent.get("/favicon.ico")
    assert ikona.status_code == 200
    assert ikona.mimetype == "image/svg+xml"
    assert "immutable" in ikona.headers["Cache-Control"]

    sitemap = klijent.get("/sitemap.xml").get_data(as_text=True)
    assert sitemap.count("<url>") == 2
    assert "<lastmod>" in sitemap
    assert sitemap.count('rel="alternate"') == 6


def test_primeri_se_kesiraju_i_ograničavaju(monkeypatch):
    from main import _zahtevi_po_ip, app
    from obrada_teksta.analizator import _ucitaj_primere

    prvi = _ucitaj_primere()
    drugi = _ucitaj_primere()
    assert prvi is drugi
    assert prvi["en"] and prvi["sr"]

    _zahtevi_po_ip.clear()
    monkeypatch.setattr("main.GRANICA_ZAHTEVA", 1)
    klijent = app.test_client()
    try:
        assert klijent.get("/primeri-svi").status_code == 200
        odgovor = klijent.get("/primeri-svi")
        assert odgovor.status_code == 429
        assert odgovor.headers["Retry-After"] == "60"
    finally:
        _zahtevi_po_ip.clear()


def test_naslov_stranice_je_samo_ime():
    from main import app
    klijent = app.test_client()
    for putanja in ("/", "/sr/"):
        html = klijent.get(putanja).get_data(as_text=True)
        assert "<title>Fuzzy Guard</title>" in html
        assert 'property="og:title" content="Fuzzy Guard"' in html
        assert "interpretable spam scoring" not in html
        assert "objašnjiva ocena spama" not in html


def test_primeri_nepoznat_jezik_pada_na_engleski():
    from main import _zahtevi_po_ip, app

    _zahtevi_po_ip.clear()
    klijent = app.test_client()
    try:
        engleski = klijent.get("/primeri-svi?jezik=en").get_json()["primeri"]
        nepoznat = klijent.get("/primeri-svi?jezik=de").get_json()["primeri"]
        assert engleski
        assert nepoznat == engleski
    finally:
        _zahtevi_po_ip.clear()


def test_aktivna_pravila_nisu_skracena():
    rezultat = pokreni_fis(2, 4, 10, 20, 0)
    mu = fuzzifikuj(2, 4, 10, 20, 0)
    ocekivana = {
        naziv for naziv, jacina, _, _ in sastavi_pravila(mu)
        if float(jacina) > 0.05
    }
    assert len(ocekivana) > 6
    assert {stavka["pravilo"] for stavka in rezultat["aktivna_pravila"]} == ocekivana


def test_promena_recnika_odbija_kesirani_model(tmp_path, monkeypatch):
    import json
    import os

    import joblib
    import sklearn

    from neuronska_mreza import predikcija

    recnik_en = tmp_path / "recnik_en.json"
    recnik_sr = tmp_path / "recnik_sr.json"
    recnik_en.write_text(json.dumps({"tezine": {"free": 1.0}}), encoding="utf-8")
    recnik_sr.write_text(json.dumps({"tezine": {}}), encoding="utf-8")
    putanja_modela = tmp_path / "model_nn_en.joblib"

    monkeypatch.setattr(
        predikcija, "PUTANJE_RECNIKA", {"en": recnik_en, "sr": recnik_sr}
    )
    monkeypatch.setattr(
        predikcija, "PUTANJE_MODELA",
        {"en": putanja_modela, "sr": tmp_path / "sr.joblib", "kombinovano": tmp_path / "k.joblib"},
    )
    monkeypatch.setattr(predikcija, "_MODELI_KEŠ", {})
    monkeypatch.setattr(predikcija, "_HASH_KEŠ", {})
    monkeypatch.setattr(predikcija, "_Upozoreno", set())

    podaci = dict(joblib.load(predikcija.KOREN / "podaci" / "model_nn_en.joblib"))
    meta = dict(podaci["meta"])
    meta["sklearn"] = sklearn.__version__
    meta["arhitektura"] = list(podaci["mreza"].hidden_layer_sizes)
    meta["recnik_hash"] = predikcija.recnik_hash("en")
    podaci["meta"] = meta
    joblib.dump(podaci, putanja_modela)

    ulazi = {
        "kljucne_reci": 3.0,
        "broj_linkova": 2.0,
        "caps_procenat": 10.0,
        "interpunkcija": 5.0,
    }
    assert predikcija.ucitaj_model("en") is not None

    recnik_en.write_text(json.dumps({"tezine": {"free": 2.0}}), encoding="utf-8")
    vreme = recnik_en.stat().st_mtime + 10
    os.utime(recnik_en, (vreme, vreme))

    assert predikcija.ucitaj_model("en") is None
    assert pouzdanje_nn(ulazi, "en") == NEUTRALNO






