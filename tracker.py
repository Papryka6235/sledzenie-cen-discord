#!/usr/bin/env python3
"""Śledzenie cen produktów dla zadanych fraz i powiadomienia na Discordzie.

Źródła: RTV Euro AGD (REST API sklepu), MediaMarkt (strona wyników),
Media Expert (strona wyników), Allegro (oficjalne API Allegro, gdy ustawione
sekrety ALLEGRO_CLIENT_ID/ALLEGRO_CLIENT_SECRET; w przeciwnym razie próba
odczytu strony wyników). Dla każdej frazy z config.json skrypt:
  * pobiera produkty i ceny ze sklepów,
  * wysyła na webhook Discorda powiadomienie o nowych produktach poniżej
    progu max_price,
  * wysyła powiadomienie, gdy cena znanego produktu spadnie o drop_percent,
  * wysyła powiadomienie, gdy najniższa cena dla frazy spadnie o drop_percent
    względem poprzedniego sprawdzenia,
  * zapisuje stan w state.json (widziane produkty, ostatnie ceny).

Uruchomienie:  python3 tracker.py [--dry-run]
Webhook: zmienna środowiskowa DISCORD_WEBHOOK_URL (w GitHub Actions: secret).
Bez webhooka (albo z --dry-run) powiadomienia są tylko wypisywane.
"""

import argparse
import base64
import json
import os
import re
import sys
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
CONFIG_PATH = BASE / "config.json"
STATE_PATH = BASE / "state.json"

UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "pl-PL,pl;q=0.9",
}


def fetch(url, headers=None, timeout=25, data=None, method=None):
    req = urllib.request.Request(
        url, headers={**UA, **(headers or {})}, data=data, method=method
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "ignore")


def parse_price(text):
    """'1 299,00' / '1299.00' -> 1299.0; None gdy się nie da."""
    if text is None:
        return None
    cleaned = str(text).replace("\u00a0", "").replace(" ", "").replace(",", ".")
    try:
        value = float(cleaned)
    except ValueError:
        return None
    return value if value > 0 else None


def slugify(text):
    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = "".join(c for c in normalized if not unicodedata.combining(c))
    ascii_text = ascii_text.replace("ł", "l").replace("Ł", "L")
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")


def clean_html_text(fragment):
    text = re.sub(r"<[^>]+>", " ", fragment or "")
    return re.sub(r"\s+", " ", text).strip()


# ---------------------------------------------------------------- źródła

EURO_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://www.euro.com.pl",
    "Referer": "https://www.euro.com.pl/",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
}


def _euro_products(params):
    url = "https://www.euro.com.pl/rest/api/products/search?" + urllib.parse.urlencode(params)
    data = json.loads(fetch(url, headers=EURO_HEADERS))
    offers = []
    for product in data.get("results", []):
        identifiers = product.get("identifiers") or {}
        prices = product.get("prices") or {}
        promo = prices.get("promotionalPrice") or {}
        price = parse_price(promo.get("price")) or parse_price(prices.get("mainPrice"))
        if price is None or not product.get("name"):
            continue
        group = identifiers.get("productGroupLinkName", "")
        link_name = identifiers.get("productLinkName", "")
        image = None
        for img in product.get("images") or []:
            if img.get("url"):
                image = img["url"]
                break
        offers.append(
            {
                "id": f"euro-{identifiers.get('plu') or link_name}",
                "source": "RTV Euro AGD",
                "title": product["name"].strip(),
                "price": price,
                "url": f"https://www.euro.com.pl/{group}/{link_name}" if link_name else "https://www.euro.com.pl/",
                "image": image,
                "location": None,
            }
        )
    return offers


def fetch_euro(phrase, limit=40):
    base = {"startFrom": 0, "numberOfItems": min(limit, 50), "developSearchMode": "false"}
    offers = _euro_products({**base, "keyword": phrase})
    if not offers:
        offers = _euro_products({**base, "category": slugify(phrase)})
    return offers


def fetch_mediamarkt(phrase, limit=40):
    q = urllib.parse.quote(phrase)
    html = fetch(f"https://mediamarkt.pl/pl/search.html?query={q}")
    offers = []
    seen = set()
    for card in re.split(r'data-test="mms-cofr-product-card"', html)[1:]:
        link = re.search(r'href="(/pl/product/([^"]+))"', card)
        if not link:
            continue
        product_key = link.group(2)
        if product_key in seen:
            continue
        price = None
        # MediaMarkt zapisuje ceny m.in. jako "45,99 zł" oraz "319,– zł"
        m = re.search(r'aria-hidden="true"[^>]*>([0-9][0-9\s\u00a0.,–-]*)\s*zł</span>', card)
        if m:
            price = parse_price(m.group(1).replace("–", "0").replace("-", "0"))
        if price is None:
            m = re.search(r'>([0-9][0-9\s\u00a0.,]*)zł</span>', card)
            price = parse_price(m.group(1)) if m else None
        if price is None:
            m = re.search(r'"price":([0-9.]+)', card)
            price = parse_price(m.group(1)) if m else None
        if price is None:
            continue
        title = None
        m = re.search(r'<a[^>]+href="/pl/product/[^"]+"[^>]*>(.*?)</a>', card, re.DOTALL)
        if m and clean_html_text(m.group(1)):
            title = clean_html_text(m.group(1))
        if not title:
            m = re.search(r'aria-label="Dodaj do koszyka ([^"]{8,160})"', card)
            title = m.group(1) if m else phrase
        img = re.search(r'<img[^>]+src="([^"]+)"', card)
        seen.add(product_key)
        offers.append(
            {
                "id": f"mediamarkt-{product_key}",
                "source": "MediaMarkt",
                "title": clean_html_text(title),
                "price": price,
                "url": "https://mediamarkt.pl" + link.group(1),
                "image": img.group(1).replace("&amp;", "&") if img else None,
                "location": None,
            }
        )
        if len(offers) >= limit:
            break
    return offers


def fetch_mediaexpert(phrase, limit=40):
    q = urllib.parse.quote(phrase)
    html = fetch(
        f"https://www.mediaexpert.pl/search?query%5Bmenu_item%5D=&query%5Bquerystring%5D={q}"
    )
    offers = []
    seen = set()
    # Karty produktów Media Expert: link do produktu + cena "… zł" w pobliżu.
    for match in re.finditer(r'href="(/[^"#?]+)"', html):
        path = match.group(1)
        if path in seen or path.count("/") < 2:
            continue
        chunk = html[match.start() : match.start() + 3000]
        price_match = re.search(r"([0-9][0-9\s\u00a0]*(?:[.,][0-9]{2})?)\s*zł", chunk)
        price = parse_price(price_match.group(1)) if price_match else None
        if price is None:
            continue
        name_match = re.search(r'class="[^"]*offer-box__name[^"]*"[^>]*>([^<]+)<', chunk)
        if not name_match:
            name_match = re.search(r'title="([^"]{8,160})"', chunk)
        if not name_match:
            name_match = re.search(r'<img[^>]+alt="([^"]{8,160})"', chunk)
        if not name_match:
            continue
        img = re.search(r'<img[^>]+src="([^"]+)"', chunk)
        seen.add(path)
        offers.append(
            {
                "id": f"mediaexpert-{slugify(path)}",
                "source": "Media Expert",
                "title": clean_html_text(name_match.group(1)),
                "price": price,
                "url": "https://www.mediaexpert.pl" + path,
                "image": img.group(1) if img else None,
                "location": None,
            }
        )
        if len(offers) >= limit:
            break
    return offers


_allegro_token = None


def _get_allegro_token():
    global _allegro_token
    if _allegro_token:
        return _allegro_token
    client_id = os.environ.get("ALLEGRO_CLIENT_ID", "").strip()
    client_secret = os.environ.get("ALLEGRO_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        return None
    basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    body = fetch(
        "https://allegro.pl/auth/oauth/token?grant_type=client_credentials",
        headers={"Authorization": f"Basic {basic}"},
        data=b"",
        method="POST",
    )
    _allegro_token = json.loads(body).get("access_token")
    return _allegro_token


def fetch_allegro(phrase, limit=40):
    token = _get_allegro_token()
    if token:
        params = urllib.parse.urlencode(
            {"phrase": phrase, "sort": "+price", "limit": min(limit, 60)}
        )
        data = json.loads(
            fetch(
                f"https://api.allegro.pl/offers/listing?{params}",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.allegro.public.v1+json",
                },
            )
        )
        offers = []
        items = (data.get("items") or {}).get("regular", []) + (data.get("items") or {}).get(
            "promoted", []
        )
        for item in items:
            price = parse_price(((item.get("sellingMode") or {}).get("price") or {}).get("amount"))
            if price is None or not item.get("name"):
                continue
            images = item.get("images") or []
            offers.append(
                {
                    "id": f"allegro-{item.get('id')}",
                    "source": "Allegro",
                    "title": item["name"].strip(),
                    "price": price,
                    "url": f"https://allegro.pl/oferta/{item.get('id')}",
                    "image": images[0].get("url") if images else None,
                    "location": None,
                }
            )
        return offers
    # Bez kluczy API: próba odczytu strony wyników (Allegro często ją blokuje).
    q = urllib.parse.quote(phrase)
    html = fetch(f"https://allegro.pl/listing?string={q}&order=p", timeout=20)
    offers = []
    seen = set()
    pattern = re.compile(
        r'"name":"([^"]{5,140})","price":\{"amount":"([0-9.]+)"[^}]*\}.*?"id":"(\d+)"',
        re.DOTALL,
    )
    for match in pattern.finditer(html):
        offer_id = match.group(3)
        if offer_id in seen:
            continue
        price = parse_price(match.group(2))
        if price is None:
            continue
        seen.add(offer_id)
        offers.append(
            {
                "id": f"allegro-{offer_id}",
                "source": "Allegro",
                "title": match.group(1).strip(),
                "price": price,
                "url": f"https://allegro.pl/oferta/{offer_id}",
                "image": None,
                "location": None,
            }
        )
        if len(offers) >= limit:
            break
    return offers


SOURCES = {
    "euro": fetch_euro,
    "mediamarkt": fetch_mediamarkt,
    "mediaexpert": fetch_mediaexpert,
    "allegro": fetch_allegro,
}


# ---------------------------------------------------------------- discord

def format_price(value):
    return f"{value:,.2f}".replace(",", " ").replace(".", ",") + " zł"


def _valid_url(url):
    return isinstance(url, str) and re.match(r"^https?://[^\s]+$", url) is not None


def _sanitize_embed(embed):
    """Przytnij pola do limitów Discorda i usuń nieprawidłowe adresy URL
    (Discord odrzuca cały payload błędem 400 przy jednym złym polu)."""
    embed = dict(embed)
    embed["title"] = (embed.get("title") or "")[:256]
    embed["description"] = (embed.get("description") or "")[:4096]
    if not _valid_url(embed.get("url")):
        embed.pop("url", None)
    thumb = (embed.get("thumbnail") or {}).get("url")
    if not _valid_url(thumb):
        embed.pop("thumbnail", None)
    footer = embed.get("footer") or {}
    if footer.get("text"):
        embed["footer"] = {"text": footer["text"][:2048]}
    return embed


def _post_webhook(webhook, payload):
    req = urllib.request.Request(
        webhook,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **UA},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status in (200, 204), ""
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "ignore")[:500]
        return False, f"HTTP {exc.code}: {body}"
    except Exception as exc:
        return False, str(exc)


def send_discord(webhook, embeds, dry_run):
    # Discord przyjmuje maks. 10 embedów w jednej wiadomości
    embeds = [_sanitize_embed(e) for e in embeds]
    for start in range(0, len(embeds), 10):
        chunk = embeds[start : start + 10]
        payload = {"embeds": chunk, "allowed_mentions": {"parse": []}}
        if dry_run or not webhook:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            continue
        ok, err = _post_webhook(webhook, payload)
        if ok:
            continue
        print(f"Discord webhook odrzucił embedy: {err}", file=sys.stderr)
        # Awaryjnie wyślij te same alerty jako zwykły tekst
        lines = []
        for e in chunk:
            lines.append(f"{e['title']}\n{e['description']}\n{e.get('url', '')}".strip())
        ok, err = _post_webhook(webhook, {"content": "\n\n".join(lines)[:2000]})
        if not ok:
            print(f"Discord webhook odrzucił też wiadomość tekstową: {err}", file=sys.stderr)


def offer_embed(phrase, offer, kind, old_price=None):
    titles = {
        "new": "🆕 Nowy produkt poniżej progu",
        "drop": "📉 Spadek ceny produktu",
        "cheapest": "🏆 Nowa najniższa cena",
    }
    lines = [f"**{offer['title']}**"]
    if kind == "drop" and old_price:
        lines.append(
            f"Cena: ~~{format_price(old_price)}~~ → **{format_price(offer['price'])}**"
        )
    else:
        lines.append(f"Cena: **{format_price(offer['price'])}**")
    embed = {
        "title": f"{titles[kind]}: {phrase}",
        "description": "\n".join(lines),
        "url": offer["url"],
        "color": {"new": 0x2ECC71, "drop": 0xE74C3C, "cheapest": 0xF1C40F}[kind],
        "footer": {"text": f"Sklep: {offer['source']}"},
    }
    if offer.get("image"):
        embed["thumbnail"] = {"url": offer["image"]}
    return embed


# ---------------------------------------------------------------- logika

def check_phrase(cfg, state, webhook, dry_run):
    phrase = cfg["phrase"]
    max_price = cfg.get("max_price")
    min_price = cfg.get("min_price", 1.0)
    drop_percent = cfg.get("drop_percent", 10)
    sources = cfg.get("sources", ["euro", "mediamarkt", "mediaexpert", "allegro"])
    brands = [b.lower() for b in cfg.get("brands", [])]
    limit = cfg.get("limit", 40)

    offers = []
    for name in sources:
        fn = SOURCES.get(name.lower())
        if fn is None:
            print(f"[{phrase}] nieznane źródło: {name}", file=sys.stderr)
            continue
        try:
            found = fn(phrase, limit=limit)
            print(f"[{phrase}] {name}: {len(found)} produktów z ceną")
            offers.extend(found)
        except Exception as exc:  # jeden sklep nie może zabić reszty
            print(f"[{phrase}] {name}: błąd pobierania: {exc}", file=sys.stderr)

    offers = [o for o in offers if o["price"] >= min_price]
    if brands:
        offers = [o for o in offers if any(b in o["title"].lower() for b in brands)]
    if not offers:
        print(f"[{phrase}] brak produktów po filtrach — pomijam")
        return

    offers.sort(key=lambda o: o["price"])
    cheapest = offers[0]
    entry = state.setdefault(
        phrase, {"seen_ids": [], "prices": {}, "last_min_price": None}
    )
    seen_ids = set(entry.get("seen_ids", []))
    old_prices = entry.get("prices", {})
    first_run = entry.get("last_min_price") is None

    embeds = []
    if not first_run:
        for offer in offers:
            if offer["id"] not in seen_ids:
                if max_price is None or offer["price"] <= max_price:
                    embeds.append(offer_embed(phrase, offer, "new"))
            else:
                old = old_prices.get(offer["id"])
                if old and offer["price"] < old * (1 - drop_percent / 100):
                    embeds.append(offer_embed(phrase, offer, "drop", old_price=old))
        last_min = entry["last_min_price"]
        if cheapest["price"] < last_min * (1 - drop_percent / 100):
            embeds.append(offer_embed(phrase, cheapest, "cheapest"))
    else:
        print(
            f"[{phrase}] pierwsze sprawdzenie — zapisuję bazę bez powiadomień "
            f"(najniższa cena: {format_price(cheapest['price'])})"
        )

    if embeds:
        send_discord(webhook, embeds, dry_run)
        print(f"[{phrase}] wysłano {len(embeds)} powiadomień")

    entry["seen_ids"] = sorted(seen_ids | {o["id"] for o in offers})[-1000:]
    merged_prices = {**old_prices, **{o["id"]: o["price"] for o in offers}}
    entry["prices"] = dict(list(merged_prices.items())[-1000:])
    entry["last_min_price"] = cheapest["price"]
    entry["last_check"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    entry["offers_found"] = len(offers)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="nie wysyłaj na Discord, tylko wypisz powiadomienia",
    )
    args = parser.parse_args()

    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    state = {}
    if STATE_PATH.exists():
        state = json.loads(STATE_PATH.read_text(encoding="utf-8") or "{}")

    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook and not args.dry_run:
        print("Brak DISCORD_WEBHOOK_URL — działam w trybie podglądu.", file=sys.stderr)

    for cfg in config.get("tracked", []):
        check_phrase(cfg, state, webhook, args.dry_run)

    STATE_PATH.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("Stan zapisany w state.json")


if __name__ == "__main__":
    main()
