# Moduł żywieniowy – plan dostosowany do aplikacji

Cel bez zmian: pudełka na 3 dni (śniadanie na zimno, obiad jednogarnkowy do
mikrofali, kolacja) dopasowane do wydatku energii z Garmina, w duchu DASH
(mało sodu, dużo potasu), z jedną listą zakupów do wydruku.

Zasada nadrzędna: **plan ma pomagać, a nie wymagać ekwilibrystyki.** Nic nie
kontroluje lodówki, nic nie każe ważyć pojedynczych gramów, nic nie wymaga
codziennego wpisywania posiłków.

---

## Co zmieniam względem pierwotnego planu i dlaczego

| Pierwotnie | Teraz | Za | Przeciw |
|---|---|---|---|
| Osobne repo `~/projekty/diet_planner` | Pakiet `nutrition/` w tej aplikacji | Wspólna baza SQLite, logowanie, ochrona przed banem (`Gateway`: tempo, budżet, przerwa po 429), testy, CI, wdrożenie na mikr.us | Moduł jest związany z dashboardem (osobno go nie odpalisz) |
| `.env` z hasłem do Garmina | Bez `.env` – to samo logowanie co dashboard, tokeny w `data/tokens` | Aplikacja celowo nie trzyma hasła na serwerze; `.env` cofnąłby to | Dane pobierają się tylko wtedy, gdy się zalogujesz |
| `fetch_garmin.py` + `garmin_cache.json` | Nowa grupa dzienna `energy` w `sync.py`/`store.py` | Każdy dzień pobrany raz i trzymany w bazie (jak HRV/waga); wielu użytkowników; jedno zapytanie zakresowe | – |
| Cron/systemd timer co rano | Rezygnuję | Plan generujesz co 3 dni i wtedy i tak się logujesz, więc sync „przy okazji” wystarcza; brak zapytań w tle = mniejsze ryzyko bana | Pierwsze generowanie po dłuższej przerwie trwa kilkanaście sekund dłużej |
| Masa ciała z API | Z bazy – waga już się synchronizuje (`daily.weight`) | Zero nowych zapytań | – |
| Dni treningowe: `activeKilocalories ≥ 300` | Dzień treningowy = zapisane aktywności (dowolny typ) ≥ 300 kcal, z aktywności już w bazie | Dzień z 12 tys. kroków w pracy nie staje się „treningowym” (Garmin wlicza kroki do `activeKilocalories`), godzinny marsz (~250 kcal) też nie; rower szosowy i siłownia się liczą, bo chodzi o energię, nie o rodzaj wysiłku | – |
| Okno 14 dni | 28 dni, konfigurowalne | W 14 dniach bywa 2–3 dni treningowe, czyli średnia z szumu | Wolniej reaguje na zmianę trybu życia |
| Makro i Na/K wpisane ręcznie w każdym przepisie | Baza produktów `foods.yaml` (na 100 g), przepis podaje tylko gramatury | Jedno źródło prawdy, wartości liczą się same, kategorie sklepowe i „nie lubię” działają na poziomie składnika | Trzeba raz wypełnić ~40–60 produktów (źródło: USDA FoodData Central, domena publiczna, albo tabele IŻŻ; do Twojej weryfikacji) |
| Skalowanie składników osobno na każdy dzień | Gotujesz **jeden garnek na 3 dni**, a różnicujesz **wagę pudełka** | Tak naprawdę wygląda batch cooking: ważysz pudełko na gotowo („dzień 2, trening: 540 g”), a nie kaszę na każdy dzień | Wymaga zważenia pustego garnka (tara) – raz |
| Zaokrąglanie do 5 g | 5 g dla sypkich, sztuki dla sztukowych (1 cebula), opakowania na liście zakupów (puszka 400 g, 500 g kaszy) | Lista zakupów zgodna z półką w sklepie | Część opakowania zostaje (zaznaczone „zostanie ~150 g”) |
| Markdown / LaTeX | Wydruk A4 z przeglądarki, tak jak istniejący „Raport PDF” | Bez nowych zależności na serwerze; ten sam mechanizm co raport | – |
| LLM generujący przepisy z zawartości lodówki | LLM jako **generator propozycji do przeglądania** (bez lodówki), patrz Etap 4 | Baza przepisów rośnie bez ręcznego przepisywania; wartości i tak liczy nasz silnik, a nie model | Klucz API na serwerze, drobny koszt za wywołanie |
| `batch_days: 3` | Plan na 3 albo 4 dni + oznaczenie, co można mrozić | Dzień 4 bezpiecznie z zamrażarki, a mrożenie daje luz na „coś mi wypadło” | Trzeba pamiętać o rozmrożeniu wieczór wcześniej (jest to na wydruku) |

---

## Dane z Garmina (Etap 1)

- **Wydatek dzienny:** `get_calories_daily(od, do)` z `garminconnect`
  (kalorie aktywne + BMR). To ten sam endpoint co tętno spoczynkowe, więc
  **jedno zapytanie na cały zakres**. Ostatnie dni odświeżają się co 15 min,
  tak jak HRV.
- **Dzień dzisiejszy pomijam** w średnich, bo nie jest jeszcze skończony.
  Dni z 0 kcal aktywnych (zegarek nienoszony) też.
- **Wynik:** średnia dla dnia bazowego i dla treningowego (mediana zamiast
  średniej, żeby jedno 30-kilometrowe wybieganie w górach nie zawyżało).
  Jeśli dni treningowych w oknie jest mniej niż 3, wynik to: dzień bazowy +
  mediana kcal z ostatnich treningów.
- **Korekta Garmina:** współczynnik w konfiguracji (domyślnie 1,0). Zegarki
  często zawyżają wydatek; jeśli waga rośnie przy jedzeniu „na zero”,
  zmieniasz jedną liczbę.
- **Cel:** jedno pole z trzema ustawieniami:
  - `utrzymanie`,
  - `redukcja` (tempo: −10% albo −15% wydatku),
  - `wg Garmin Connect`: jeśli w Connect jest ustawiona waga docelowa,
    a aktualna jest od niej wyższa o więcej niż 1 kg, to redukcja w wybranym
    tempie, a w przeciwnym razie utrzymanie. Gdy osiągniesz cel,
    plan sam przejdzie na utrzymanie. Źródło: `get_weight_goal(od, do)`.
    Format odpowiedzi jest nieudokumentowany, więc parser szuka `goalValue`
    ostrożnie (gramy → kg, odrzuca wartości spoza 30–250 kg). Jeśli Connect
    jej nie zwraca, liczę utrzymanie, a opcja jest wyszarzona z wyjaśnieniem.
    Pobranie raz na dobę.
- **Waga:** mediana z ważeń z ostatnich 7 dni (a jeśli ich nie ma, ostatnie ważenie z 28 dni).

## Przepisy, produkty, „nie lubię” (Etap 2)

```
nutrition/
  config.yaml          # białko 1,7 g/kg, tłuszcz 25%, Na < 1800 mg, K > 4000 mg,
                       # podział kcal: śniadanie 25%, obiad 40%, kolacja 35%
  foods.yaml           # produkt: kcal, B, T, W, Na, K na 100 g, kategoria sklepowa,
                       # opakowanie (np. 400 g), sztuka (np. cebula = 110 g)
  recipes/*.yaml       # 6–9 przepisów: składniki w gramach na 1000 kcal,
                       # posiłek, fridge_days (3 albo 4), freezable + freezer_tip,
                       # microwave_tip, opcjonalne zamienniki
  schema.py            # Pydantic (jest już razem z FastAPI): walidacja YAML w testach
```

- Wartości odżywcze przepisu **liczą się z `foods.yaml`**; test w CI pilnuje,
  że każdy przepis ma ~1000 kcal (±3%), składniki istnieją w bazie, a
  `fridge_days ≥ 3`.
- `fridge_days` domyślnie 3. Ugotowane jedzenie w lodówce to bezpiecznie
  3–4 dni, więc 4 dni tylko dla przepisów, które to znoszą (gulasz, chili tak,
  ryba czy sałatka z sosem nie).
- `freezable`: zupy, gulasze, chili, kasze z sosem tak; makaron w sosie
  śmietanowym, surowe warzywa, jogurtowe śniadania nie.
- Sól jako jawna pozycja w gramach („sól: 1 g”), a nie „do smaku”, bo inaczej
  limit sodu nie ma sensu.

### Miejsce na „czego nie lubię”

Preferencje są per użytkownik i trzymam je w bazie (edycja w przeglądarce,
bez commitowania YAML-a na serwer):

```yaml
nie_lubie_skladnikow:          # przepisy z tym składnikiem wypadają z rotacji,
  - seler naciowy              # chyba że przepis ma zamiennik -> podmiana
  - ciecierzyca: "wzdęcia"     # opcjonalny powód, tylko dla Ciebie
nie_jem:                       # twarde wykluczenia (alergia, nietolerancja)
  - orzechy
nie_lubie_przepisow:
  - owsianka-z-jablkiem: "znudziła się"
notatki_do_przepisow:          # adnotacje po zjedzeniu, widoczne na karcie przepisu
  chili-z-indykiem: "po mikrofali za suche - dolać 2 łyżki wody"
```

W interfejsie: na karcie przepisu przyciski 👎 „nie lubię” i ✏️ „notatka”, a
osobno lista składników do wykluczenia (podpowiedzi z `foods.yaml`). Jedno
kliknięcie, żadnych formularzy do wypełniania.

## Plan na 3 dni i lista zakupów (Etap 3)

1. **Wybór dni:** plan na 3 albo 4 dni, każdy dzień z przełącznikiem
   Baza/Trening. Domyślne ustawienie zgaduję z Twojego typowego tygodnia
   (np. sobota zwykle treningowa), więc zwykle wystarczy kliknąć „Generuj”.
2. **Wybór przepisów:** po jednym śniadaniu, obiedzie i kolacji na cały
   plan (jeden garnek każdego). Rotacja wybiera najdawniej jedzone, pomija
   „nie lubię”. Przycisk „inny” podmienia pojedynczy posiłek.
3. **Liczenie:** kcal dnia × udział posiłku → waga pudełka na gotowo.
   Garnek = suma pudełek, a składniki zaokrąglam do 5 g / sztuk.
4. **Lodówka czy zamrażarka (instrukcja, bez śledzenia):** jeśli plan ma
   4 dni, a przepis wytrzymuje w lodówce 3, to pudełko na dzień 4 jest
   oznaczone „❄ zamroź w dniu gotowania, przełóż do lodówki wieczór
   wcześniej”. Przepisy, których nie da się mrozić, przy planie 4-dniowym
   wypadają z wyboru, albo dostają tylko dni 1–3, a dzień 4 bierze inny
   przepis (do decyzji przy implementacji, domyślnie pierwsze). Opcjonalnie
   „ugotuj +2 porcje do zamrażarki”: dochodzą do listy zakupów i karty
   gotowania z datą „zjeść do” (3 miesiące). Aplikacja **nie prowadzi
   stanu zamrażarki**, tylko drukuje etykietę na pudełko.
5. **Walidacja dnia:** suma Na i K oraz białko vs cel. Przekroczenie sodu i
   niedobór potasu dają **ostrzeżenie z podpowiedzią** (np. „dorzuć banana i
   kefir = +600 mg K”), a nie blokadę.
6. **Wydruk A4:**
   - strona 1: lista zakupów wg kategorii (Warzywa i owoce · Mięso i nabiał ·
     Suche i sypkie · Przyprawy i tłuszcze) z kratkami i rozmiarami opakowań,
   - strona 2: karta do kuchni: 3 przepisy (gramatury na cały garnek) i
     tabela pudełek („Dzień 1 Baza: śniadanie 310 g · obiad 480 g · kolacja
     390 g”), plus wskazówki do mikrofali i rozmrażania,
   - opcjonalnie: etykiety na pudełka do zamrażarki (nazwa, porcja, „zjeść do”).
7. **Historia:** zapisuję wygenerowane plany (do rotacji i późniejszej
   kalibracji).

API: `POST /api/nutrition/plan` (to samo logowanie co `/api/analyze`, ta sama
blokada „jedna analiza naraz”), `GET/POST /api/nutrition/prefs`.
Zależności: dochodzi tylko `PyYAML`.

## Etap 4 – zostaje, odpada

- ✅ **Propozycje nowych przepisów do przeglądania.** Bez lodówki: nic nie
  pyta, co masz w domu.
  - Wejście (opcjonalne): krótki opis nastroju, np. „coś z soczewicą,
    rozgrzewające” albo „nowe śniadanie bez nabiału”. Puste pole = „zaskocz mnie”.
  - Model (Claude API ze strukturalnym wyjściem wg tego samego schematu
    Pydantic co `recipes/*.yaml`) dostaje: Twoje „nie lubię” / „nie jem”,
    listę produktów z `foods.yaml`, zasady DASH i wymogi pudełkowe
    (mikrofala, 3–4 dni, mrożenie). Zwraca 3 propozycje naraz.
  - **Wartości odżywcze liczy nasz silnik z `foods.yaml`, nie model.**
    Propozycja, która przekracza sód albo nie trzyma ~1000 kcal po
    przeliczeniu, jest odrzucana albo oznaczona. Produkt spoza bazy jest
    oznaczony „⚠ do uzupełnienia” i przepis nie wejdzie do rotacji, dopóki
    produkt nie trafi do bazy.
  - Przeglądasz karty propozycji: ✅ „biorę” (trafia do Twoich przepisów,
    w bazie SQLite, bo kod na serwerze jest tylko do odczytu), 👎 „nie”
    (opcjonalnie z powodem, który trafia do kolejnych zapytań), 🔁 „jeszcze raz”.
  - Klucz API: w pliku środowiska systemd poza repo (`/etc/biegam.env`,
    root, 600), ładowany przez `install.sh`. Bez klucza przycisk jest
    ukryty, a reszta modułu działa.
  - *Rozważone i odrzucone:* zewnętrzne bazy przepisów. Spoonacular i
    Edamam są płatne i amerykańskie (cup, oz, produkty z USA), TheMealDB nie
    ma gramatur ani wartości odżywczych, a polskie serwisy nie mają API
    (scraping odpada).
- ❌ **Cron/timer:** niepotrzebny (patrz tabela).
- 💡 **Opcjonalnie, później: samokalibracja wydatku.** Jeśli jesz według
  planu, to wiadomo, ile zjadłeś, a waga jest w bazie. Po 4–6 tygodniach
  trend wagi vs plan pozwala policzyć realną korektę zegarka, bez
  wpisywania czegokolwiek. Ma sens dopiero, gdy plan faktycznie jest w
  użyciu; to ten sam pomysł co samokalibrujące się VDOT.

## Uwagi zdrowotne (do stopki wydruku)

- Cel potasu > 4000 mg jest typowy dla DASH, ale **przy chorobie nerek albo
  lekach podnoszących potas** (np. inhibitory ACE, sartany, spironolakton)
  trzeba go ustalić z lekarzem. Próg jest w `config.yaml`.
- Wydatek kaloryczny z zegarka to szacunek. Plan go nie „wie”, tylko
  przelicza.

## Kolejność prac

1. Etap 1: grupa `energy` w sync + `nutrition/energy.py` + testy (FakeGarmin
   dostaje `get_user_summary`). Na koniec jedno sprawdzenie na prawdziwym koncie.
2. Etap 2: `foods.yaml`, 6–9 przepisów, schemat Pydantic, preferencje w bazie + testy.
3. Etap 3: planner (3–4 dni, mrożenie), endpointy, zakładka „Żywienie” w
   `index.html`, wydruk A4.
4. Etap 4: generator propozycji przepisów (Claude API), przeglądanie i akceptacja.

Każdy etap to osobny commit z testami; CI jak dotąd.
