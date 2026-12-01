/* Primenjuje sačuvanu temu pre prvog iscrtavanja, da stranica ne bi treperila.
   Jezik se ne pamti ovde: o njemu odlučuje putanja (/ ili /sr/), pa se <html
   lang> već slaže sa sadržajem koji je poslao server. Fajl je odvojen od
   dashboard.html zato što Content-Security-Policy dozvoljava samo skripte sa
   istog porekla (script-src 'self'). */

try {
    var sacuvanaTema = localStorage.getItem('fg-prototip-tema-v2');
    if (sacuvanaTema === 'light' || sacuvanaTema === 'dark') {
        document.documentElement.dataset.theme = sacuvanaTema;
    }
} catch (greska) { /* zadrži podrazumevano */ }
