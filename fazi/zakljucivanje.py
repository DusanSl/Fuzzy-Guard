import skfuzzy as fuzz

from fazi.pravila import (
    fuzzifikuj,
    kontroler_spam_score,
    sastavi_pravila,
    OPISI_PRAVILA,
)
from fazi.defazifikacija import defazifikuj
from fazi.skupovi import x_spam_score, izlazni_skupovi, KATEGORIJA_PO_SKUPU


def pokreni_fis(
    vrednost_kljucnih_reci:  float,
    vrednost_broja_linkova:  float,
    vrednost_caps_procenata: float,
    vrednost_interpunkcije:  float,
    vrednost_nn_pouzdanja:   float,
    nn_pravila=("n01", "n02"),
) -> dict:

    mu = fuzzifikuj(
        vrednost_kljucnih_reci,
        vrednost_broja_linkova,
        vrednost_caps_procenata,
        vrednost_interpunkcije,
        vrednost_nn_pouzdanja,
    )

    ulazi_objasnjenje = {
        "kljucne_reci": {
            "vrednost": round(float(vrednost_kljucnih_reci), 2),
            "pripadnosti": {ime: round(w, 3) for ime, w in mu["kljucne_reci"].items()},
        },
        "broj_linkova": {
            "vrednost": round(float(vrednost_broja_linkova), 2),
            "pripadnosti": {ime: round(w, 3) for ime, w in mu["broj_linkova"].items()},
        },
        "caps_procenat": {
            "vrednost": round(float(vrednost_caps_procenata), 2),
            "pripadnosti": {ime: round(w, 3) for ime, w in mu["caps_procenat"].items()},
        },
        "interpunkcija": {
            "vrednost": round(float(vrednost_interpunkcije), 2),
            "pripadnosti": {ime: round(w, 3) for ime, w in mu["interpunkcija"].items()},
        },
        "nn_pouzdanje": {
            "vrednost": round(float(vrednost_nn_pouzdanja), 2),
            "pripadnosti": {ime: round(w, 3) for ime, w in mu["nn_pouzdanje"].items()},
        },
    }

    agregirani_skup, alfe = kontroler_spam_score(mu, nn_pravila)

    # Ocena se zaokružuje pre izvođenja kategorije. Interfejs prikazuje dva
    # decimalna mesta, pa kategorija mora da se odredi iz istog, već zaokruženog
    # broja. U suprotnom bi 73,0662 prikazano kao 73,07 moglo da nosi oznaku
    # SUMNJIVO iako prikazana vrednost pripada skupu ``spam``.
    spam_score = round(defazifikuj(agregirani_skup), 2)

    if max(alfe.values()) == 0:
        # Nijedno pravilo nije aktivirano. Pravila bi trebalo da pokrivaju ceo
        # univerzum (testira se), pa je ovo samo zastita. Odsustvo dokaza nije
        # dokaz odsustva: takav email ide na proveru, nikako u LEGITIMAN.
        return {
            "spam_score": 47.0,
            "kategorija": "SUMNJIVO",
            "aktivna_pravila": [],
            "ulazi": ulazi_objasnjenje,
        }

    # Kategoriju izvodimo iz istog broja koji se prikazuje korisniku: gledamo
    # kojoj izlaznoj skupini defazifikovana vrednost najvise pripada. Time su
    # broj i oznaka po definiciji saglasni.
    clanstva = {
        ime: float(fuzz.interp_membership(x_spam_score, skup, spam_score))
        for ime, skup in izlazni_skupovi.items()
    }

    if max(clanstva.values()) == 0:
        # Zaštita: izlazni skupovi sada pokrivaju ceo univerzum, ali ako bi
        # nekim budućim podešavanjem nastao pojas bez pripadnosti, ne smemo
        # ga proglasiti legitimnim. Odsustvo dokaza nije dokaz odsustva.
        kategorija_rezultata = "SUMNJIVO"
    else:
        najjaci_skup = max(clanstva, key=clanstva.get)
        kategorija_rezultata = KATEGORIJA_PO_SKUPU[najjaci_skup]

    # Najjaca aktivna pravila, za prikaz "zasto" u interfejsu i odbranu.
    aktivna_pravila = [
        {
            "pravilo": naziv,
            "jacina": round(float(jacina), 3),
            "kategorija": kategorija,
            "uslov_sr": OPISI_PRAVILA.get(naziv, {}).get("sr", ""),
            "uslov_en": OPISI_PRAVILA.get(naziv, {}).get("en", ""),
        }
        for naziv, jacina, _, kategorija in sastavi_pravila(mu, nn_pravila)
        if float(jacina) > 0.05
    ]
    aktivna_pravila.sort(key=lambda stavka: stavka["jacina"], reverse=True)

    return {
        "spam_score": spam_score,
        "kategorija": kategorija_rezultata,
        "aktivna_pravila": aktivna_pravila[:6],
        "ulazi": ulazi_objasnjenje,
    }
