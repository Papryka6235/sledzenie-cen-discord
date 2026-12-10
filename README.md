# Śledzenie cen → Discord

Bot, który co 30 minut sprawdza ceny produktów dla wybranych fraz
(np. „słuchawki”, „smartfon”) w sklepach **RTV Euro AGD, MediaMarkt,
Media Expert i Allegro** i wysyła powiadomienia na kanał Discorda:

- 🆕 **nowy produkt** poniżej ustawionego progu ceny (`max_price`),
- 📉 **spadek ceny** znanego produktu o co najmniej `drop_percent` procent,
- 🏆 **nowa najniższa cena** dla frazy (spadek o `drop_percent` względem
  poprzedniego sprawdzenia).

Działa w całości na GitHub Actions — bez własnego serwera i bez kosztów
(w repozytorium publicznym minuty Actions są nielimitowane).

## Konfiguracja (jednorazowo, ok. 3 minuty)

### 1. Utwórz webhook na Discordzie

1. Otwórz ustawienia kanału, na który mają trafiać powiadomienia
   (ikona zębatki przy nazwie kanału).
2. **Integracje → Webhooki → Nowy webhook**.
3. Skopiuj adres webhooka (zaczyna się od `https://discord.com/api/webhooks/`).
   Traktuj go jak hasło — kto go zna, może pisać na Twój kanał.

### 2. Dodaj webhook jako secret w repozytorium

1. Na GitHubie otwórz to repozytorium: **Settings → Secrets and variables →
   Actions → New repository secret**.
2. Nazwa: `DISCORD_WEBHOOK_URL`, wartość: adres webhooka z kroku 1.

### 3. (Opcjonalnie) Klucze API Allegro

Allegro blokuje odczyt strony wyników przez boty, więc niezawodna droga to
oficjalne API Allegro:

1. Załóż darmową aplikację na https://apps.developer.allegro.pl
   (typ: „Aplikacja webowa” / client credentials wystarczą do odczytu ofert).
2. Dodaj jako secrety repozytorium: `ALLEGRO_CLIENT_ID` i `ALLEGRO_CLIENT_SECRET`.

Bez tych kluczy bot spróbuje odczytać stronę wyników Allegro — zwykle kończy
się to blokadą 403 i Allegro po prostu nie wnosi ofert (pozostałe sklepy
działają normalnie).

### 4. Ustaw śledzone frazy

Edytuj plik `config.json`. Każda pozycja w `tracked` to jedna fraza:

```json
{
  "phrase": "smartfon",
  "brands": ["iphone", "samsung", "xiaomi", "motorola", "pixel"],
  "max_price": 2500,
  "min_price": 300,
  "drop_percent": 5,
  "sources": ["euro", "mediamarkt", "mediaexpert", "allegro"],
  "limit": 40
}
```

- `phrase` — fraza wyszukiwania, dokładnie tak, jak wpisałbyś ją w sklepie,
- `brands` — opcjonalny filtr marek: powiadomienia tylko o produktach, których
  nazwa zawiera którąś z marek (np. telefony znanych marek),
- `max_price` — powiadamiaj o nowych produktach do tej ceny (zł); `null` = wszystkie,
- `min_price` — odrzucaj produkty tańsze niż ta kwota (domyślnie 1 zł),
- `drop_percent` — próg spadku ceny (%), który wywołuje alert 📉/🏆,
- `sources` — sklepy: `euro`, `mediamarkt`, `mediaexpert`, `allegro`,
- `limit` — ile produktów pobierać z każdego sklepu przy jednym sprawdzeniu.

Pierwsze sprawdzenie po dodaniu frazy tylko zapisuje bazę (widziane produkty
i ich ceny) i **nie wysyła powiadomień** — inaczej dostałbyś lawinę alertów
o istniejących produktach. Powiadomienia zaczynają się od drugiego sprawdzenia.

## Jak to działa

- Workflow `.github/workflows/track.yml` uruchamia `tracker.py` co 30 minut
  oraz na żądanie (zakładka **Actions → Śledzenie cen → Run workflow**).
- Stan (widziane produkty, ostatnie ceny) trzyma `state.json`, commitowany
  z powrotem do repozytorium po każdym sprawdzeniu.
- Częstotliwość zmienisz, edytując `cron` w pliku workflow, np. `"0 * * * *"`
  = co godzinę.
- Źródła danych: RTV Euro AGD — REST API sklepu
  (`/rest/api/products/search`); MediaMarkt i Media Expert — publiczne strony
  wyników wyszukiwania; Allegro — oficjalne API (z kluczami) albo strona
  wyników. Błąd jednego sklepu nie przerywa pozostałych — szczegóły w logach
  zakładki Actions.

## Test lokalny

```bash
python3 tracker.py --dry-run   # wypisuje powiadomienia zamiast wysyłać
DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..." python3 tracker.py
```

Wymagany jest tylko Python 3.10+ (biblioteka standardowa, bez zależności).

## Uwagi

- Sklepy mogą blokować zapytania z adresów centrów danych (403) — wtedy dane
  źródło zgłosi błąd w logu i bot będzie działał na pozostałych sklepach.
  Dla Allegro rozwiązaniem są klucze API z kroku 3.
- Bot pobiera publiczne wyniki wyszukiwania z normalną częstotliwością
  (co 30 minut); nie omija zabezpieczeń ani nie loguje się na konta.
- Ceny i dostępność zawsze zweryfikuj na stronie sklepu przed zakupem.
