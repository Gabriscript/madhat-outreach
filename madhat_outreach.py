"""
MADHAT OUTREACH — Monolite Completo (Maps + Turbo Email Extractor + PagineGialle/Social + Gmail Drafts)
Compatibile al 100% con output/outreach.db esistente e con Google Apps Script.

Uso interattivo (Menu a schermo):
    venv\\Scripts\\python madhat_outreach.py

Uso automatico (Windows Task Scheduler / CLI):
    venv\\Scripts\\pythonw.exe madhat_outreach.py prepara
    venv\\Scripts\\python madhat_outreach.py raccogli
    venv\\Scripts\\python madhat_outreach.py estrai
    venv\\Scripts\\python madhat_outreach.py bozze
"""

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
from email.message import EmailMessage
from functools import lru_cache
from html import unescape
import os
import random
import re
import sqlite3
import sys
import time
from urllib.parse import quote_plus, urldefrag, urljoin, urlparse
import winreg

from bs4 import BeautifulSoup
import dns.exception
import dns.resolver
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
import pandas as pd
import requests
from selenium.common.exceptions import (
    NoSuchElementException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
import undetected_chromedriver as uc

# ==============================================================================
# 1. CONFIGURAZIONE E IMPOSTAZIONI (compatibili con settings.py)
# ==============================================================================
OUTPUT_PATH = "output/"
DB_PATH = OUTPUT_PATH + "outreach.db"
LISTS_PATH = "liste/"
GMAIL_CLIENT_SECRET = "client_secret.json"
GMAIL_TOKEN = "token.json"

DAILY_DRAFTS = 120          # Bozze preparate al giorno (Apps Script ne invia ~80/giorno)
SEARCHES_PER_DAY = 4        # Ricerche Google Maps al giorno nella routine automatica
STOCK_DAYS = 10             # Cerca su Maps solo se hai meno di N giorni di contatti pronti
CARD_PAUSE = (1.5, 4.0)     # Pausa tra una scheda Maps e l'altra (più veloce: non apre i siti qui!)
SEARCH_PAUSE = (45, 120)    # Pausa tra due ricerche Maps
EXTRACTOR_WORKERS = 25      # Connessioni parallele per estrarre tutte le email in blocco
INTERACTIVE = True          # Diventa False se lanciato da Task Scheduler con "prepara"

# ==============================================================================
# 2. I 2 TEMPLATE EMAIL (Scelta 2A: Restyling Sito vs Creazione Nuovo Sito)
# ==============================================================================

# TEMPLATE 1: Per chi HA GIÀ un sito web (campaign = 'sito')
SUBJECT_SITO = "Un nuovo look per il sito di {name}"
BODY_SITO = """Buongiorno,

sono Gabriele di MadHat Works. Rinnovo i siti web delle piccole attività locali: li rendo moderni, veloci e comodi da usare anche da cellulare, con hosting e manutenzione inclusi a partire da 29€/mese + IVA.

Il sito è spesso la prima cosa che un nuovo cliente vede di voi: se è curato, trasmette professionalità e fiducia ancora prima del primo contatto.

Se vi interessa, preparo un'anteprima di come potrebbe diventare il vostro, senza impegno.

Vi va di vederla?

A presto,
Gabriele — MadHat Works
www.madhatworks.com"""

# TEMPLATE 2: Per chi NON HA un sito o usa solo Facebook/Instagram (campaign = 'senza_sito')
SUBJECT_SENZA_SITO = "Un sito web per {name}"
BODY_SENZA_SITO = """Buongiorno,

sono Gabriele di MadHat Works. Cercando {name} su Google Maps ho notato che al momento non avete un sito web ufficiale collegato alla scheda.

Realizzo siti web per le attività locali: moderni, veloci e comodi da consultare da cellulare, pensati per farsi trovare subito su Google anche da chi non usa i social, con hosting e manutenzione inclusi a partire da 29€/mese + IVA.

Se vi interessa, preparo un'anteprima gratuita di come potrebbe venire il vostro sito, senza alcun impegno.

Vi va di vederla?

A presto,
Gabriele — MadHat Works
www.madhatworks.com"""

# ==============================================================================
# 3. REGEX, FILTRI E DOMINI CONDIVISI / SOCIAL
# ==============================================================================
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "it-IT,it;q=0.9,en-US;q=0.8,en;q=0.7",
}

EMAIL_RE = re.compile(r"[a-zA-Z0-9._+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")

JUNK_EMAIL_RE = re.compile(
    r"\.(png|jpe?g|gif|webp|svg|ico|css|js|woff2?|ttf|pdf)$"
    r"|@(example|domain|dominio|email|sentry|wixpress|seat\.it|italiaonline\.it)\."
    r"|sentry|wixpress|noreply|no-reply|donotreply"
    r"|@(.+\.)?(pec|legalmail|postecert|postacert|arubapec|registerpec|sicurezzapostale|pecimprese)\.",
    re.I,
)

BOOKING_RE = re.compile(
    r"miodottore|treatwell|fresha|booksy|uala\.|doctolib|appuntamentionline|prenotazionionline|calendly",
    re.I,
)

# Domini che NON sono un vero sito aziendale (se presenti su Maps -> campagna 'senza_sito')
NON_WEBSITE_DOMAINS = (
    "facebook.com", "fb.com", "fb.me", "instagram.com", "linktr.ee", "miodottore.it",
    "doctolib.it", "treatwell.it", "thefork.it", "tripadvisor.it", "tripadvisor.com",
    "paginegialle.it", "wa.me", "whatsapp.com", "t.me", "tiktok.com", "youtube.com",
)

FREEMAIL = {
    "gmail.com", "googlemail.com", "libero.it", "hotmail.it", "hotmail.com", "outlook.it", "outlook.com",
    "live.it", "live.com", "msn.com", "yahoo.it", "yahoo.com", "icloud.com", "me.com", "alice.it", "tin.it",
    "tiscali.it", "virgilio.it", "email.it", "inwind.it", "fastwebnet.it", "aol.com", "ymail.com",
}


def log(msg):
    """Stampa a video se interattivo e scrive sempre in output/automatico.log."""
    os.makedirs(OUTPUT_PATH, exist_ok=True)
    timestamp = time.strftime("%Y-%m-%d %H:%M")
    if INTERACTIVE:
        print(f"[{timestamp}] {msg}")
    with open(OUTPUT_PATH + "automatico.log", "a", encoding="utf-8") as f:
        f.write(f"{timestamp}   {msg}\n")


# ==============================================================================
# 4. DATABASE SQLITE (100% compatibile con outreach.db + code per batch)
# ==============================================================================
SCHEMA = """
CREATE TABLE IF NOT EXISTS searches (
    query TEXT PRIMARY KEY, started_at TEXT, done_at TEXT, attempts INTEGER DEFAULT 0, found INTEGER);

CREATE TABLE IF NOT EXISTS leads (
    email TEXT PRIMARY KEY, domain TEXT, name TEXT, category TEXT, city TEXT, phone TEXT, website TEXT,
    campaign TEXT, site_old INTEGER DEFAULT 0, added_at TEXT);

CREATE UNIQUE INDEX IF NOT EXISTS one_business_per_domain ON leads(domain) WHERE domain IS NOT NULL;

CREATE TABLE IF NOT EXISTS events (email TEXT, domain TEXT, kind TEXT, at TEXT, thread TEXT);
CREATE INDEX IF NOT EXISTS events_by_email ON events(email);
CREATE INDEX IF NOT EXISTS events_by_domain ON events(domain);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

-- Nuove tabelle di supporto per estrazione batch e attività senza email
CREATE TABLE IF NOT EXISTS raw_cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT, category TEXT, city TEXT, phone TEXT, website TEXT, gmaps_url TEXT,
    processed INTEGER DEFAULT 0, added_at TEXT,
    UNIQUE(name, city, phone)
);

CREATE TABLE IF NOT EXISTS no_email_leads (
    name TEXT, category TEXT, city TEXT, phone TEXT, website TEXT, gmaps_url TEXT, added_at TEXT,
    UNIQUE(name, city, phone)
);
"""

BLOCKED_SQL = "EXISTS (SELECT 1 FROM events e WHERE e.email = {email} OR e.domain = {domain})"
PICK_SQL = f"""
SELECT l.email, l.name, COALESCE(l.campaign, 'sito') as campaign
FROM leads l
WHERE NOT {BLOCKED_SQL.format(email="l.email", domain="l.domain")}
ORDER BY CASE WHEN l.campaign = 'senza_sito' THEN 1 ELSE 0 END DESC, l.site_old DESC, l.added_at
LIMIT :limit
"""


def connect_db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    db = sqlite3.connect(DB_PATH, isolation_level=None, timeout=30)
    db.executescript(SCHEMA)
    return db


def now_str():
    return time.strftime("%Y-%m-%d %H:%M")


def today_str():
    return time.strftime("%Y-%m-%d")


def own_domain(email):
    domain = email.rsplit("@", 1)[1].lower()
    return None if domain in FREEMAIL else domain


def record_event(db, email, kind, at=None, thread=None):
    db.execute(
        "INSERT INTO events VALUES (?, ?, ?, ?, ?)",
        (email.lower(), own_domain(email), kind, at or now_str(), thread),
    )


def can_pitch(db, email):
    query = "SELECT " + BLOCKED_SQL.format(email=":email", domain=":domain")
    return not db.execute(query, {"email": email.lower(), "domain": own_domain(email)}).fetchone()[0]


def pick_leads(db, limit=-1, campaign_filter=None):
    """Restituisce [(email, name, campaign)] pronti da contattare."""
    if campaign_filter in ("sito", "senza_sito"):
        sql = f"""
        SELECT l.email, l.name, COALESCE(l.campaign, 'sito')
        FROM leads l
        WHERE COALESCE(l.campaign, 'sito') = :camp
          AND NOT {BLOCKED_SQL.format(email="l.email", domain="l.domain")}
        ORDER BY l.site_old DESC, l.added_at
        LIMIT :limit
        """
        return db.execute(sql, {"camp": campaign_filter, "limit": limit}).fetchall()
    return db.execute(PICK_SQL, {"limit": limit}).fetchall()


def drafted_today(db):
    return db.execute(
        "SELECT COUNT(*) FROM events WHERE kind IN ('promemoria', 'sito', 'senza_sito') AND at >= ?",
        (today_str(),),
    ).fetchone()[0]


def read_list(name):
    path = os.path.join(LISTS_PATH, name)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip() and not line.startswith("#")]


def search_queue():
    return [
        (f"{category} {city}", category, city)
        for city in read_list("citta.txt")
        for category in read_list("sito.txt")
    ]


def next_search(db):
    skip = {
        q for (q,) in db.execute(
            "SELECT query FROM searches WHERE done_at IS NOT NULL OR started_at >= ? OR attempts >= 3",
            (today_str(),),
        )
    }
    return next((s for s in search_queue() if s[0] not in skip), None)


# ==============================================================================
# 5. PARSER EMAIL VELOCE, SOCIAL & PAGINEGIALLE (1A)
# ==============================================================================
def is_real_website(url):
    """True se l'URL è un vero sito proprietario, False se è vuoto o è un link social/directory."""
    if not url or not str(url).strip():
        return False
    host = (urlparse(str(url)).hostname or "").lower().removeprefix("www.")
    if not host:
        return False
    return not any(host == d or host.endswith("." + d) for d in NON_WEBSITE_DOMAINS)


def site_signals(page_html, url):
    notice = " ".join(re.findall(r"(?:©|&copy;|&#169;|copyright)([^<]{0,30})", page_html, re.I))
    years = [int(y) for y in re.findall(r"(?:19|20)\d\d", notice)]
    old_year = bool(years) and max(years) <= time.localtime().tm_year - 3
    score = int(url.startswith("http:")) + int("viewport" not in page_html.lower()) + int(old_year)
    return bool(BOOKING_RE.search(page_html)), score


def extract_emails(page_html):
    """Estrae email da testo, mailto, entità HTML, JSON unicode (Facebook \\u0040) e Cloudflare."""
    if not page_html:
        return []
    # Decodifica sequenze \u0040 tipiche del JSON interno di Facebook/Instagram
    cleaned = page_html.replace("\\u0040", "@").replace("\\/", "/")
    found = EMAIL_RE.findall(unescape(cleaned))

    # Decodifica Cloudflare email protection
    for hexstr in re.findall(r'(?:data-cfemail="|email-protection#)([0-9a-fA-F]+)', page_html):
        if len(hexstr) >= 4:
            key = int(hexstr[:2], 16)
            decoded = "".join(chr(int(hexstr[i : i + 2], 16) ^ key) for i in range(2, len(hexstr), 2))
            found += EMAIL_RE.findall(decoded)

    return list(dict.fromkeys(e.lower() for e in found if not JUNK_EMAIL_RE.search(e)))


def contact_links(page_html, base_url):
    host = (urlparse(base_url).hostname or "").removeprefix("www.")
    links = (
        urldefrag(urljoin(base_url, a["href"].strip()))[0].rstrip("/")
        for a in BeautifulSoup(page_html, "html.parser").find_all("a", href=True)
    )
    return list(
        dict.fromkeys(
            link
            for link in links
            if (urlparse(link).hostname or "").removeprefix("www.") == host
            and re.search(r"contac?t|kontakt|chi-siamo|info", link, re.I)
        )
    )


@lru_cache(maxsize=4096)
def domain_accepts_mail(domain):
    try:
        dns.resolver.resolve(domain, "MX", lifetime=4)
        return True
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.resolver.NoNameservers):
        return False
    except dns.exception.DNSException:
        return True


def fetch_html(url, timeout=(4, 8)):
    with requests.get(url, headers=HEADERS, timeout=timeout, stream=True) as resp:
        ctype = resp.headers.get("Content-Type", "html").lower()
        is_html = "html" in ctype or "json" in ctype or "text" in ctype
        return (resp.text if is_html else ""), resp.url


def search_paginegialle_email(name, city):
    """
    Cerca l'attività su PagineGialle.it per Nome + Città quando non ha un sito web
    o quando su Maps ha solo Facebook/Instagram senza email visibile.
    """
    if not name or not city:
        return []
    clean_name = re.sub(r"[^\w\s]", " ", name).strip()
    words = [w.lower() for w in clean_name.split() if len(w) > 2]
    if not words:
        return []

    search_url = f"https://www.paginegialle.it/ricerca/{quote_plus(clean_name)}/{quote_plus(city)}"
    try:
        html, _ = fetch_html(search_url, timeout=(4, 6))
        if not html:
            return []
        soup = BeautifulSoup(html, "html.parser")
        # Cerca i blocchi dei risultati di PagineGialle
        cards = soup.select(".search-itm, article, .vcard, .list-element")
        for card in cards[:3]:
            card_text = card.get_text(" ", strip=True).lower()
            # Verifica che almeno la parola principale del nome sia nel risultato
            if not any(w in card_text for w in words[:2]):
                continue
            card_html = str(card)
            emails = extract_emails(card_html)
            if emails:
                return [e for e in emails if domain_accepts_mail(e.rsplit("@", 1)[1])]
            # Se c'è il link alla scheda dettaglio di PagineGialle, aprilo per leggere l'email
            detail_a = card.select_one("a[href*='paginegialle.it/']")
            if detail_a:
                d_html, _ = fetch_html(detail_a["href"], timeout=(4, 6))
                emails = extract_emails(d_html)
                if emails:
                    return [e for e in emails if domain_accepts_mail(e.rsplit("@", 1)[1])]
    except Exception:
        pass
    return []


def process_single_business(item):
    """
    Eseguito in parallelo dai worker del ThreadPoolExecutor.
    Determina la campagna ('sito' vs 'senza_sito'), cerca l'email sul sito/social
    e usa PagineGialle come fallback per chi non ha sito o non espone email sui social.
    """
    name = item.get("name") or ""
    city = item.get("city") or ""
    url = (item.get("website") or "").strip()

    has_real_site = is_real_website(url)
    campaign = "sito" if has_real_site else "senza_sito"
    emails = []
    site_old = 0

    # 1. Se c'è un URL (sito vero oppure pagina Facebook / Linktree), proviamo a leggerlo
    if url:
        try:
            page, final_url = fetch_html(url)
            emails = extract_emails(page)
            if has_real_site:
                _, site_old = site_signals(page, final_url)
                if not emails:
                    for link in contact_links(page, final_url)[:3]:
                        sub_html, _ = fetch_html(link)
                        emails = extract_emails(sub_html)
                        if emails:
                            break
        except Exception:
            # Se il sito è completamente rotto/irraggiungibile, trattiamolo comunque con cautela
            pass

    valid_emails = [e for e in emails if domain_accepts_mail(e.rsplit("@", 1)[1])]

    # 2. Se NON abbiamo trovato email (perché non ha sito, o ha FB/IG bloccato), cerchiamo su PagineGialle
    if not valid_emails:
        valid_emails = search_paginegialle_email(name, city)

    return {
        **item,
        "email": valid_emails[0] if valid_emails else None,
        "all_emails": ", ".join(valid_emails),
        "campaign": campaign,
        "site_old": site_old,
    }


def extract_all_pending_emails():
    """
    Prende tutte le schede grezze in raw_cards (processed = 0) e lancia l'estrazione
    parallela ultra-veloce su EXTRACOR_WORKERS thread.
    """
    db = connect_db()
    rows = db.execute(
        "SELECT id, name, category, city, phone, website, gmaps_url FROM raw_cards WHERE processed = 0"
    ).fetchall()
    if not rows:
        log("Nessuna scheda in attesa di estrazione email.")
        db.close()
        return 0

    items = [
        {
            "id": r[0], "name": r[1], "category": r[2], "city": r[3],
            "phone": r[4], "website": r[5], "gmaps_url": r[6],
        }
        for r in rows
    ]

    log(f"Avvio Turbo-Estrattore su {len(items)} attività ({EXTRACTOR_WORKERS} connessioni in parallelo)...")
    added_with_email = 0
    added_no_email = 0

    with ThreadPoolExecutor(max_workers=EXTRACTOR_WORKERS) as pool:
        futures = {pool.submit(process_single_business, item): item for item in items}
        for done_count, future in enumerate(as_completed(futures), 1):
            res = future.result()
            db.execute("UPDATE raw_cards SET processed = 1 WHERE id = ?", (res["id"],))

            if res["email"]:
                email = res["email"].lower()
                inserted = db.execute(
                    "INSERT OR IGNORE INTO leads "
                    "(email, domain, name, category, city, phone, website, campaign, site_old, added_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        email, own_domain(email), res["name"], res["category"], res["city"],
                        res["phone"], res["website"], res["campaign"], res["site_old"], now_str(),
                    ),
                ).rowcount
                added_with_email += inserted
            else:
                db.execute(
                    "INSERT OR IGNORE INTO no_email_leads VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        res["name"], res["category"], res["city"],
                        res["phone"], res["website"], res["gmaps_url"], now_str(),
                    ),
                )
                added_no_email += 1

            if done_count % 25 == 0 or done_count == len(items):
                log(
                    f"  Analizzate {done_count}/{len(items)} attività -> "
                    f"Nuove email: {added_with_email} | Senza email (solo tel): {added_no_email}"
                )

    db.close()
    log(f"Estrazione completata: {added_with_email} nuovi contatti con email salvati in outreach.db.")
    return added_with_email


# ==============================================================================
# 6. SCRAPER GOOGLE MAPS (Raccoglie solo le schede, veloce e anti-captcha)
# ==============================================================================
def chrome_major():
    """Versione principale del Chrome installato, None se ignota (come in app/scraper/scraper.py). Senza, uc scarica
    il driver dell'ultima Stable, che non parte finché l'aggiornamento di Chrome non è arrivato su questo PC."""
    # ponytail: dopo un aggiornamento il registro può restare indietro di un avvio di Chrome; se capita,
    # leggere "Current browser version is N" dall'errore e riprovare
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Google\Chrome\BLBeacon") as key:
            return int(winreg.QueryValueEx(key, "version")[0].split(".")[0])
    except (OSError, ValueError):
        return None


def create_driver(headless=True):
    options = uc.ChromeOptions()
    if headless:
        options.add_argument("--headless=new")
    options.add_argument("--disable-gpu")
    options.add_argument("--no-sandbox")
    options.add_argument("--lang=it-IT")
    return uc.Chrome(options=options, version_main=chrome_major())


def reject_google_cookies(driver):
    if "consent.google" not in driver.current_url:
        return
    try:
        button = driver.find_element(
            By.XPATH, "//form[.//input[@name='set_eom' and @value='true']]//button"
        )
        driver.execute_script("arguments[0].click();", button)
        WebDriverWait(driver, 15).until(lambda d: "consent.google" not in d.current_url)
    except Exception:
        pass


def scrape_google_maps_query(driver, query, category, city):
    """
    Cerca su Google Maps, scorre tutta la lista e salva TUTTE le schede
    (sia chi ha il sito sia chi non ce l'ha) nella tabella raw_cards.
    Non apre i siti web delle aziende qui dentro, così impiega meno della metà del tempo!
    """
    db = connect_db()
    db.execute(
        "INSERT INTO searches (query, started_at, attempts) VALUES (?, ?, 1) "
        "ON CONFLICT(query) DO UPDATE SET started_at = excluded.started_at, attempts = attempts + 1",
        (query, now_str()),
    )

    url = f"https://www.google.com/maps/search/{quote_plus(query)}?hl=it"
    log(f"Cerco su Google Maps: «{query}»...")
    driver.get(url)
    if "/sorry/" in driver.current_url:
        db.close()
        raise RuntimeError("Google ha mostrato un captcha: ricerche sospese fino a domani.")

    reject_google_cookies(driver)

    # Scorri l'elenco laterale di Google Maps fino in fondo
    links = []
    completed_list = False
    try:
        WebDriverWait(driver, 15).until(
            lambda d: d.find_elements(By.CSS_SELECTOR, 'div[role="feed"], a.hfpxzc')
        )
        stagnant_rounds = 0
        last_count = 0
        while stagnant_rounds < 6:
            elements = driver.find_elements(By.CSS_SELECTOR, "a.hfpxzc")
            links = list(dict.fromkeys(el.get_attribute("href") for el in elements if el.get_attribute("href")))
            # Controlla se siamo arrivati a fine elenco ("Hai raggiunto la fine dell'elenco")
            page_src = driver.page_source
            if "HlvSq" in page_src or "fine dell'elenco" in page_src or "end of the list" in page_src:
                completed_list = True
                break
            if len(links) == last_count:
                stagnant_rounds += 1
            else:
                stagnant_rounds = 0
                last_count = len(links)
            driver.execute_script(
                'const feed = document.querySelector(\'div[role="feed"]\'); '
                "if (feed) feed.scrollBy(0, 1200);"
            )
            time.sleep(1.8)
    except TimeoutException:
        log(f"Nessun elenco trovato per «{query}».")

    log(f"Trovate {len(links)} schede su Maps per «{query}». Lettura dati schede...")
    saved_cards = 0
    failed_in_a_row = 0

    for idx, link in enumerate(links, 1):
        try:
            driver.get(link)
            if "/sorry/" in driver.current_url:
                raise RuntimeError("Captcha rilevato durante la lettura delle schede.")

            info_sheet = WebDriverWait(driver, 12).until(
                lambda d: d.execute_script(
                    "return document.querySelector(\"[role='main'] h1\") && document.querySelector(\"[role='main']\")"
                )
            )
            soup = BeautifulSoup(info_sheet.get_attribute("outerHTML"), "html.parser")

            name_el = soup.select_one(".tAiQdd h1.DUwDvf") or soup.select_one("h1")
            name = name_el.get_text(strip=True) if name_el else None

            phone_el = soup.select_one('[data-item-id^="phone:tel:"] .rogA2c')
            phone = phone_el.get_text(strip=True) if phone_el else None

            web_el = soup.select_one('a[data-item-id="authority"]')
            website = web_el.get("href") if web_el else None

            if name:
                db.execute(
                    "INSERT OR IGNORE INTO raw_cards "
                    "(name, category, city, phone, website, gmaps_url, processed, added_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                    (name, category, city, phone, website, link, now_str()),
                )
                saved_cards += 1
            failed_in_a_row = 0
        except RuntimeError:
            db.close()
            raise
        except Exception:
            failed_in_a_row += 1
            if failed_in_a_row == 5:  # non è una scheda storta ma Chrome caduto o rete giù: la ricerca resta da rifare
                db.close()
                raise

        time.sleep(random.uniform(*CARD_PAUSE))

    db.execute(
        "UPDATE searches SET found = coalesce(found, 0) + ?, done_at = ? WHERE query = ?",
        (saved_cards, now_str() if (completed_list or saved_cards > 0) else None, query),
    )
    db.close()
    log(f"Ricerca «{query}» terminata: {saved_cards} schede salvate in coda per l'estrazione email.")
    return saved_cards


# ==============================================================================
# 7. INTEGRAZIONE GMAIL E GENERAZIONE BOZZE (con doppio Template automatico)
# ==============================================================================
SCOPES = [
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.metadata",
]
RETRIES = 8
SCAN_LIMIT = 3000
INBOX_SCAN = 2000
BOUNCE_LABEL = "Rimbalzi"

OLD_SUBJECTS = {
    "Un restyling per il sito": "sito",
    "Il vostro sito": "sito",
    "Proposta sito web": "sito",
    "Promemoria WhatsApp per gli appuntamenti di ": "promemoria",
    "Un nuovo look per il sito di ": "sito",
    "Un sito web per ": "senza_sito",
}


def gmail_service():
    creds = Credentials.from_authorized_user_file(GMAIL_TOKEN, SCOPES) if os.path.exists(GMAIL_TOKEN) else None
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError:
            creds = None
    if not creds or not creds.valid:
        if not INTERACTIVE:
            raise RuntimeError("Login Gmail scaduto: avvia madhat_outreach.py dal terminale per riautenticarti.")
        creds = InstalledAppFlow.from_client_secrets_file(GMAIL_CLIENT_SECRET, SCOPES).run_local_server(port=0)
    with open(GMAIL_TOKEN, "w", encoding="utf-8") as token:
        token.write(creds.to_json())
    return build("gmail", "v1", credentials=creds)


def import_gmail_history(service, db):
    messages = service.users().messages()
    checked = 0
    for label in ("DRAFT", "SENT"):
        request = messages.list(userId="me", labelIds=[label], maxResults=500)
        start = checked
        while request is not None and checked - start < SCAN_LIMIT:
            response = request.execute(num_retries=RETRIES)
            for item in response.get("messages", []):
                msg = messages.get(
                    userId="me", id=item["id"], format="metadata", metadataHeaders=["To", "Subject"]
                ).execute(num_retries=RETRIES)
                headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
                subject = headers.get("subject", "").strip()
                kind = next(
                    (k for prefix, k in OLD_SUBJECTS.items() if subject.startswith(prefix)),
                    "altro" if subject else "sito",
                )
                at = time.strftime("%Y-%m-%d %H:%M", time.localtime(int(msg["internalDate"]) / 1000))
                for email in EMAIL_RE.findall(headers.get("to", "")):
                    record_event(db, email.lower(), kind, at, item["threadId"])
                checked += 1
                if checked % 200 == 0:
                    log(f"Controllati {checked} messaggi storici in Gmail...")
            request = messages.list_next(request, response)
    db.execute("INSERT OR REPLACE INTO meta VALUES ('gmail_importato', ?)", (now_str(),))


def scan_replies(service, db):
    ours = dict(
        db.execute(
            "SELECT thread, email FROM events "
            "WHERE thread IS NOT NULL AND kind IN ('promemoria', 'sito', 'senza_sito')"
        )
    )
    known = {email for (email,) in db.execute("SELECT email FROM events WHERE kind = 'risposta'")}
    labels = service.users().labels().list(userId="me").execute(num_retries=RETRIES).get("labels", [])
    target_labels = ["INBOX"] + [lbl["id"] for lbl in labels if lbl["name"] == BOUNCE_LABEL]

    for label in target_labels:
        request = service.users().messages().list(userId="me", labelIds=[label], maxResults=500)
        seen = 0
        while request is not None and seen < INBOX_SCAN:
            response = request.execute(num_retries=RETRIES)
            for item in response.get("messages", []):
                email = ours.get(item["threadId"])
                if email and email not in known:
                    record_event(db, email, "risposta", thread=item["threadId"])
                    known.add(email)
                    log(f"Nuova risposta/rimbalzo rilevato da {email}: bloccato per invii futuri.")
            seen += len(response.get("messages", []))
            request = service.users().messages().list_next(request, response)


def create_single_draft(service, db, email, name, campaign):
    """Crea la bozza su Gmail scegliendo automaticamente tra Template 1 (Restyling) e Template 2 (Nuovo Sito)."""
    clean_name = " ".join(str(name or "Spettabile Attività").split())
    msg = EmailMessage()

    if campaign == "senza_sito":
        msg.set_content(BODY_SENZA_SITO.format(name=clean_name))
        msg["Subject"] = SUBJECT_SENZA_SITO.format(name=clean_name)
        kind = "senza_sito"
    else:
        msg.set_content(BODY_SITO.format(name=clean_name))
        msg["Subject"] = SUBJECT_SITO.format(name=clean_name)
        kind = "sito"

    msg["To"] = email
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    created = (
        service.users()
        .drafts()
        .create(userId="me", body={"message": {"raw": raw}})
        .execute(num_retries=RETRIES)
    )
    record_event(db, email, kind, thread=created["message"]["threadId"])


def generate_gmail_drafts(limit=None, campaign_filter=None):
    db = connect_db()
    try:
        service = gmail_service()
        row = db.execute("SELECT value FROM meta WHERE key = 'gmail_importato'").fetchone()
        if not row:
            log("Primo utilizzo: importo storico Gmail (Inviate e Bozze)...")
            import_gmail_history(service, db)
        scan_replies(service, db)

        if limit is None:
            limit = max(DAILY_DRAFTS - drafted_today(db), 0)
        if limit <= 0:
            log(f"Quota giornaliera di {DAILY_DRAFTS} bozze già raggiunta oggi.")
            return

        todo = pick_leads(db, limit=limit, campaign_filter=campaign_filter)
        if not todo:
            log("Nessun nuovo contatto disponibile in archivio per generare bozze.")
            return

        log(f"Creazione di {len(todo)} bozze su Gmail in corso...")
        created_sito, created_no_sito = 0, 0
        for email, name, camp in todo:
            try:
                create_single_draft(service, db, email, name, camp)
                if camp == "senza_sito":
                    created_no_sito += 1
                else:
                    created_sito += 1
            except HttpError as e:
                log(f"Errore creando bozza per {email}: {e}")

        log(
            f"Fatto! Bozze create su Gmail: {created_sito + created_no_sito} "
            f"(Restyling sito: {created_sito} | Nuovo sito: {created_no_sito})."
        )
    finally:
        db.close()


# ==============================================================================
# 8. ESPORTAZIONE EXCEL COMPLETA E IMPORTAZIONE DA CSV ESTERNO
# ==============================================================================
def export_excel():
    db = connect_db()
    os.makedirs(OUTPUT_PATH, exist_ok=True)
    excel_path = OUTPUT_PATH + "contatti.xlsx"
    try:
        df_leads = pd.read_sql(
            """
            SELECT l.name AS Nome, l.email AS Email, l.category AS Categoria, l.city AS "Città",
                   l.phone AS Telefono, l.website AS Sito, l.campaign AS "Campagna (sito / senza_sito)",
                   l.site_old AS "Sito datato (0-3)",
                   (SELECT group_concat(e.kind || ' ' || substr(e.at, 1, 10), ', ')
                    FROM events e WHERE e.email = l.email) AS Storia
            FROM leads l ORDER BY l.added_at DESC
            """,
            db,
        )
        df_no_email = pd.read_sql(
            """
            SELECT name AS Nome, category AS Categoria, city AS "Città",
                   phone AS Telefono, website AS "Link Social/Maps", gmaps_url AS "Scheda Google Maps",
                   added_at AS "Data"
            FROM no_email_leads ORDER BY added_at DESC
            """,
            db,
        )
        with pd.ExcelWriter(excel_path, engine="openpyxl") as writer:
            df_leads.to_excel(writer, sheet_name="Contatti con Email", index=False)
            df_no_email.to_excel(writer, sheet_name="Senza Email (WhatsApp-Tel)", index=False)
        log(f"File Excel aggiornato in: {excel_path} ({len(df_leads)} con email, {len(df_no_email)} solo telefono).")
    finally:
        db.close()


def import_external_file_to_queue(filepath):
    """Importa un CSV/Excel esterno (es. Outscraper o vecchi file) in raw_cards ed estrae tutte le email."""
    if not os.path.exists(filepath):
        log(f"File non trovato: {filepath}")
        return
    ext = os.path.splitext(filepath)[1].lower()
    df = pd.read_excel(filepath) if ext == ".xlsx" else pd.read_csv(filepath, sep=None, engine="python", encoding="utf-8-sig")

    db = connect_db()
    added = 0
    for row in df.fillna("").to_dict("records"):
        name = row.get("Name") or row.get("name") or row.get("Nome") or ""
        city = row.get("City") or row.get("city") or row.get("Città") or ""
        category = row.get("Category") or row.get("category") or row.get("Categoria") or ""
        phone = row.get("Phone") or row.get("phone") or row.get("Telefono") or ""
        website = row.get("Website") or row.get("website") or row.get("Sito") or ""
        email_col = row.get("email") or row.get("Email") or ""

        # Se nel CSV c'è già l'email, la inserisce subito in leads; altrimenti la mette in coda per il Turbo-Estrattore
        match = EMAIL_RE.search(str(email_col))
        if match:
            email = match.group().lower()
            camp = "sito" if is_real_website(website) else "senza_sito"
            added += db.execute(
                "INSERT OR IGNORE INTO leads VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
                (email, own_domain(email), name, category, city, phone, website, camp, now_str()),
            ).rowcount
        elif name:
            db.execute(
                "INSERT OR IGNORE INTO raw_cards (name, category, city, phone, website, gmaps_url, processed, added_at) "
                "VALUES (?, ?, ?, ?, ?, '', 0, ?)",
                (name, category, city, phone, website, now_str()),
            )
            added += 1
    db.close()
    log(f"Importate {added} righe da {filepath}. Avvio estrazione email mancanti...")
    extract_all_pending_emails()


# ==============================================================================
# 9. ROUTINE GIORNALIERA AUTOMATICA (per Task Scheduler) & MENU INTERATTIVO (4B)
# ==============================================================================
def run_daily_routine():
    db = connect_db()
    ready_count = len(pick_leads(db))
    searches_done_today = db.execute(
        "SELECT COUNT(*) FROM searches WHERE started_at >= ?", (today_str(),)
    ).fetchone()[0]
    db.close()

    if ready_count < DAILY_DRAFTS * STOCK_DAYS and searches_done_today < SEARCHES_PER_DAY:
        todo_searches = SEARCHES_PER_DAY - searches_done_today
        driver = None
        try:  # se Chrome non parte si fermano solo le ricerche: estrazione e bozze vanno avanti
            driver = create_driver(headless=True)
            for i in range(todo_searches):
                db = connect_db()
                nxt = next_search(db)
                db.close()
                if not nxt:
                    break
                if i > 0:
                    time.sleep(random.uniform(*SEARCH_PAUSE))
                query, category, city = nxt
                scrape_google_maps_query(driver, query, category, city)
        except Exception as e:
            log(f"Stop ricerche Maps: {e}")
        finally:
            if driver:
                driver.quit()

    extract_all_pending_emails()
    generate_gmail_drafts()
    export_excel()


def print_status():
    db = connect_db()
    total_leads = db.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
    ready_sito = len(pick_leads(db, campaign_filter="sito"))
    ready_no_sito = len(pick_leads(db, campaign_filter="senza_sito"))
    raw_pending = db.execute("SELECT COUNT(*) FROM raw_cards WHERE processed = 0").fetchone()[0]
    no_email_cnt = db.execute("SELECT COUNT(*) FROM no_email_leads").fetchone()[0]
    searches_done = db.execute("SELECT COUNT(*) FROM searches WHERE done_at IS NOT NULL").fetchone()[0]
    drafts_cnt = drafted_today(db)
    db.close()

    print("\n" + "=" * 72)
    print("  MADHAT OUTREACH — PANNELLO DI CONTROLLO")
    print("=" * 72)
    print(f"  • Contatti totali in DB (con email):   {total_leads}")
    print(f"  • Pronti da contattare (Con Sito):     {ready_sito}  [Template 1: Restyling]")
    print(f"  • Pronti da contattare (Senza Sito):   {ready_no_sito}  [Template 2: Nuovo Sito]")
    print(f"  • Schede in attesa di estrazione:      {raw_pending}")
    print(f"  • Attività senza email (solo Tel/WA):  {no_email_cnt}")
    print(f"  • Ricerche Maps completate:            {searches_done} / {len(search_queue())}")
    print(f"  • Bozze Gmail create oggi:             {drafts_cnt} / {DAILY_DRAFTS}")
    print("=" * 72)


def interactive_menu():
    while True:
        print_status()
        print("  [1] Raccogli schede da Google Maps (dalla coda liste/ o ricerca libera)")
        print("  [2] TURBO ESTRATTORE: Estrai tutte le email in una volta sola (Siti + FB + PagineGialle)")
        print("  [3] Importa un file CSV/Excel esterno ed estrai tutte le email in blocco")
        print("  [4] Genera Bozze su Gmail (scegli quante e quale Template usare)")
        print("  [5] Esporta tutto in Excel (output/contatti.xlsx)")
        print("  [6] Esegui Routine Giornaliera Completa (Maps + Estrai + Bozze + Excel)")
        print("  [0] Esci")
        choice = input("\nScegli un'opzione [0-6]: ").strip()

        if choice == "1":
            mode = input("Vuoi (A) usare la coda automatica liste/ oppure (B) scrivere una ricerca specifica? [A/B]: ").strip().upper()
            driver = None
            try:
                driver = create_driver(headless=False)
                if mode == "B":
                    cat = input("Categoria (es. ristorante, dentista, idraulico): ").strip()
                    cit = input("Città (es. Roma, Firenze, Milano): ").strip()
                    if cat and cit:
                        scrape_google_maps_query(driver, f"{cat} {cit}", cat, cit)
                else:
                    n_str = input(f"Quante ricerche della coda vuoi eseguire ora? [default {SEARCHES_PER_DAY}]: ").strip()
                    n_runs = int(n_str) if n_str.isdigit() else SEARCHES_PER_DAY
                    crashes = 0
                    for i in range(n_runs):
                        db = connect_db()
                        nxt = next_search(db)
                        db.close()
                        if not nxt:
                            log("Coda ricerche completata!")
                            break
                        if i > 0:
                            pause = random.uniform(15, 35)
                            log(f"Pausa di {int(pause)} secondi prima della prossima ricerca...")
                            time.sleep(pause)
                        try:
                            scrape_google_maps_query(driver, *nxt)
                            crashes = 0
                        except RuntimeError:  # captcha: ci si ferma
                            raise
                        except Exception as e:  # Chrome caduto: lo riapro e vado avanti, la ricerca si rifà un altro giorno
                            crashes += 1
                            if crashes == 3:
                                raise
                            log(f"Chrome non risponde ({type(e).__name__}): lo riapro e passo alla ricerca successiva.")
                            driver.quit()
                            driver = create_driver(headless=False)
            except KeyboardInterrupt:
                log("Ricerche interrotte con Ctrl+C: le schede già lette restano salvate.")
            except Exception as e:  # captcha, o Chrome che non riparte
                log(f"Stop ricerche Maps: {e}")
            finally:
                if driver:
                    driver.quit()

            sub = input("\nVuoi estrarre subito tutte le email dalle schede appena raccolte? [S/n]: ").strip().lower()
            if sub != "n":
                extract_all_pending_emails()

        elif choice == "2":
            extract_all_pending_emails()

        elif choice == "3":
            path = input("Inserisci il percorso del file CSV o XLSX: ").strip().strip('"')
            import_external_file_to_queue(path)

        elif choice == "4":
            print("\nQuali contatti vuoi usare per le bozze?")
            print("  [A] Tutti (dà priorità a chi è Senza Sito e ai siti più vecchi)")
            print("  [B] Solo chi HA GIÀ un sito (Template 1: Restyling)")
            print("  [C] Solo chi NON HA un sito / ha solo Social (Template 2: Nuovo Sito)")
            t_choice = input("Scelta [A/B/C, default A]: ").strip().upper()
            camp_filter = "sito" if t_choice == "B" else ("senza_sito" if t_choice == "C" else None)

            n_str = input(f"Quante bozze vuoi generare? [invio per quota automatica di oggi, max {DAILY_DRAFTS}]: ").strip()
            limit = int(n_str) if n_str.isdigit() else None
            generate_gmail_drafts(limit=limit, campaign_filter=camp_filter)

        elif choice == "5":
            export_excel()

        elif choice == "6":
            run_daily_routine()

        elif choice == "0":
            print("Chiusura programma. A presto!")
            break


def run_menu():
    """Il menu: un errore in un'azione finisce nel log e si torna al menu, invece di chiudere il programma."""
    while True:
        try:
            interactive_menu()
            return
        except KeyboardInterrupt:
            print("\nChiusura programma. A presto!")
            return
        except Exception as e:
            log(f"Errore: {e}")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        cmd = sys.argv[1].lower()
        if cmd == "prepara":
            INTERACTIVE = False
            try:
                run_daily_routine()
            except Exception as e:
                log(f"Errore critico (prepara): {e}")
        elif cmd == "raccogli":
            driver = create_driver(headless=True)
            try:
                db = connect_db()
                nxt = next_search(db)
                db.close()
                if nxt:
                    scrape_google_maps_query(driver, *nxt)
            finally:
                driver.quit()
        elif cmd == "estrai":
            extract_all_pending_emails()
        elif cmd == "bozze":
            generate_gmail_drafts()
        elif cmd == "excel":
            export_excel()
        else:
            print("Comandi disponibili: prepara | raccogli | estrai | bozze | excel")
    else:
        run_menu()