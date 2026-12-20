"""Ručni Playwright smoke test za UI.

Nije deo pytest kolekcije jer zahteva pokrenut server i instaliran browser.

    python main.py            # u drugom terminalu
    python tests/smoke_ui.py
"""

import os
import sys

from playwright.sync_api import sync_playwright

URL = os.environ.get("FUZZY_GUARD_URL", "http://127.0.0.1:5000")

# Eksplicitni rokovi da zaglavljena strana padne za nekoliko sekundi, a ne da
# CI visi do podrazumevanog Playwright roka.
ROK_KORAKA_MS = 15_000
ROK_UCITAVANJA_MS = 60_000


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_default_timeout(ROK_KORAKA_MS)
        page.set_default_navigation_timeout(ROK_UCITAVANJA_MS)

        # Skripte se učitavaju sa istog porekla; CSP prekršaj ili greška u
        # engine.js moraju da obore test, a ne da ostanu u konzoli.
        greske_konzole = []
        page.on(
            "console",
            lambda poruka: greske_konzole.append(poruka.text)
            if poruka.type == "error"
            else None,
        )

        # "domcontentloaded" je dovoljno: sve što test čeka posle ovoga ima
        # sopstveni uslov i rok, a "networkidle" ume da visi na sporoj mreži.
        page.goto(URL, wait_until="domcontentloaded")

        polje = page.get_by_role("textbox", name="Message")
        polje.wait_for()
        assert polje.count() == 1

        page.click('[data-uzorak="prevara"]')
        page.click('#pokreni-dugme')
        page.wait_for_function(
            "() => document.getElementById('status') && !document.getElementById('status').hidden"
        )

        # Status se prikazuje pre spektra, pa čekamo prvu iscrtanu putanju umesto
        # fiksnog sleep-a.
        page.locator("#spektar path").first.wait_for()
        kategorija = page.inner_text("#status-tekst").upper()
        skor = page.inner_text("#skor-broj")
        assert "SPAM" in kategorija or "PREVARA" in kategorija, (kategorija, skor)
        assert page.locator("#spektar path").count() >= 6

        page.click('[data-pogled="ulazi"]')
        assert page.locator("#pogled-sadrzaj .ulaz").count() == 5

        page.click('[data-pogled="pravila"]')
        assert page.locator("#pogled-sadrzaj .pravilo").count() >= 1

        page.click('[data-pogled="zasto"]')
        assert page.locator(".leksikon-status").count() == 1
        assert "(auto)" in page.locator(".leksikon-status").inner_text()
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")

        page.click('[data-otvori-metod]')
        assert page.locator("#metod").is_visible()
        assert page.locator("#spektar-metod path").count() >= 6
        page.click('[data-zatvori-metod]')

        # Promena jezika menja URL, <html lang> i tekst, a rezultat ostaje.
        score_pre = page.inner_text("#skor-broj")
        page.click("#jezik-dugme")
        page.wait_for_function("() => document.documentElement.lang === 'sr'")
        assert page.url.rstrip("/").endswith("/sr"), page.url
        assert page.inner_text("#pokreni-tekst").strip() == "Pokreni analizu"
        assert page.inner_text("#skor-broj").replace(",", ".") == score_pre.replace(",", ".")

        page.click("#jezik-dugme")
        page.wait_for_function("() => document.documentElement.lang === 'en'")
        assert not page.url.rstrip("/").endswith("/sr"), page.url

        # Ikona u zaglavlju nema pozadinsku kutiju; oblik prati boju teksta teme.
        page.click("#tema-dugme")
        page.wait_for_function("() => document.documentElement.dataset.theme === 'light'")
        ozadje = page.eval_on_selector(
            ".marka-znak", "el => getComputedStyle(el).backgroundColor"
        )
        assert ozadje in ("rgba(0, 0, 0, 0)", "transparent"), ozadje
        barva = page.eval_on_selector(
            ".marka-znak svg path", "el => getComputedStyle(el).fill"
        )
        assert barva == "rgb(29, 29, 31)", barva

        assert not greske_konzole, greske_konzole

        browser.close()
        print(f"UI smoke OK: {kategorija} {skor}")


if __name__ == "__main__":
    sys.exit(main())
