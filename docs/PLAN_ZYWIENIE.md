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
  ryba czy sałatka z sosem nie). Śniadania na zimno (owsianka nocna, jaglanka)
  też mają 4 dni, bo inaczej żadne śniadanie nie wytrzyma planu 4-dniowego.
- `freezable`: zupy, gulasze, chili, kasze z sosem tak; makaron w sosie
  śmietanowym, surowe warzywa, jogurtowe śniadania nie.
- Sól jako jawna pozycja w gramach („sól: 1 g”), a nie „do smaku”, bo inaczej
  limit sodu nie ma sensu.

### Miejsce na „czego nie lubię”

Preferencje są per użytkownik i trzymam je w bazie (edycja w przeglądarce,
bez commitowania YAML-a na serwer):

```yaml
dislike_foods:                 # nie lubię: przepis dostaje zamiennik,
  seler_naciowy: "łykowaty"    # a bez zamiennika wypada z rotacji (powód opcjonalny)
never_foods:                   # nie jem (alergia, nietolerancja): zamiennikiem
  orzechy_wloskie: ""          # nie może być inny zablokowany produkt
dislike_traits:                # rodzaje jedzenia: produkt z cechą = „nie lubię”,
  pikantne: ""                 # a cecha całego dania (pikantne) wyklucza przepis
  owoce_morza: ""
dislike_recipes:
  jaglanka-kakaowa-z-bananem: "znudziła się"
recipe_notes:                  # adnotacje po zjedzeniu, widoczne na karcie przepisu
  chili-z-indykiem: "po mikrofali za suche - dolać 2 łyżki wody"
general_notes: "nie lubię kolendry"   # wolny tekst o produktach spoza bazy (trafi do generatora w Etapie 4)
```

Stan po Etapie 2: 54 produkty w `foods.yaml`, 9 przepisów (3 śniadania na
zimno, 3 obiady do mikrofali, 3 kolacje). Każdy ma ~1000 kcal (±3%) i
najwyżej 750 mg sodu na 1000 kcal, a najuboższy w potas zestaw przy
2400 kcal daje ≥ 4000 mg potasu (pilnują tego testy).

W interfejsie: na karcie przepisu przyciski 👎 „nie lubię” i ✏️ „notatka”, a
osobno lista składników do wykluczenia (podpowiedzi z `foods.yaml`). Jedno
kliknięcie, żadnych formularzy do wypełniania.

Cechy („Rodzaje jedzenia”): pikantne, owoce morza, ryby, mięso, drób,
wieprzowina, wołowina, nabiał z laktozą, gluten, orzechy, strączki, grzyby,
kokos. Produkty mają je w `foods.yaml` (`traits`), a cechy całego dania
(pikantne – tylko dania naprawdę ostre, z chili czy cayenne; obecne przepisy są łagodne) są w przepisie. W Etapie 4 trafią też do
generatora propozycji.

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
   gotowania z datą „zjeść do” (3 miesiące). (Zastąpione przez rotację i listę zamrażarki – niżej.)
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

### Rotacja dań i zamrażarka (po uwagach z grudnia 2026)

„Trzy dni chili z rzędu” odpada. Zamiast jednego obiadu i jednej kolacji
na cały plan:

- **Śniadania:** dwa garnki na zmianę (np. jaglanka / owsianka).
- **Obiad i kolacja to jedna pula** 1–3 dań. Układacz rozkłada pudełka tak,
  żeby to samo danie nie było dwa razy w jednym dniu ani (o ile się da)
  dzień po dniu. Trzeci dzień z rzędu jest prawie wykluczony.
- **Pierwszy plan (pusta zamrażarka):** domyślnie 3 dania, a z każdego
  garnka połowa idzie do zamrażarki. Każdy garnek jest więc większy, ale
  na bieżący plan przypada z niego mniej pudełek.
- **Kolejne plany:** domyślnie 2 dania, a resztę slotów uzupełniają porcje
  z zamrażarki, najpierw najstarsze i różne. Porcje z zamrażarki mają stałe
  kcal, a świeże pudełka domykają cel dnia. Gdy zapas wystarcza na cały
  plan, nic nowego się nie mrozi.
- **Zamrażarka jest listą automatyczną, nie inwentaryzacją:** porcje
  dopisują się same z planu (z datą „zjeść do” = +90 dni), a plan, który
  je bierze, rezerwuje je na konkretny dzień. Ręcznie są tylko „wyjęte”
  i „wyrzucone”. Zjedzona porcja (dzień minął) znika sama, a „na mieście”
  w miejsce porcji z zamrażarki oddaje ją z powrotem.
- Ponowne ułożenie planu od tego samego dnia cofa jego rezerwacje i
  porcje do zamrożenia, więc nic się nie dubluje.
- Format planu ma wersję 2. Plany zapisane wcześniej są pomijane, więc po
  wdrożeniu trzeba raz ułożyć plan od nowa.

### Zjedzone i „na mieście”

Dziennik posiłków z Garmina wymaga płatnego planu, więc go nie używamy, a
MyFitnessPal nie ma publicznego API. Spożycie zapisujemy u siebie:

- **„Ptaszek”** przy każdym pudełku z dzisiejszego planu i jeden przycisk
  „cały dzień wg planu”. Zapisują się dokładne wartości tego pudełka (kcal,
  białko, sód, potas), bo znamy gramaturę i skład. Brak „ptaszka” niczego
  nie psuje: dzień jest po prostu bez danych.
- **„Na mieście”** zamiast pudełka (albo dodatkowo): nazwa posiłku i kcal
  (opcjonalnie sód). Wartości wpisujesz z aplikacji restauracji albo, w
  Etapie 4, wyszukuje je szukacz.
- **Co to oznacza:** liczy nasz silnik, deterministycznie, nie model:
  - nadwyżka kcal = posiłek − pudełko, które zastąpił (a gdy był dodatkowy, cały
    posiłek). Kanapka zamiast obiadu o podobnej kaloryczności daje nadwyżkę ≈ 0,
  - opcjonalne **rozłożenie** nadwyżki na kolejne dni: najwyżej −10% celu
    dziennie i nigdy poniżej BMR. Wynik to np. „2 dni lżej o ~200 kcal”,
    **nigdy „nie jedz”**. Domyślnie tylko informacja; przycisk „rozłóż”
    zmienia wagi pudełek w kolejnych dniach planu,
  - **sód:** pokazuję % dziennego limitu. Sodu nie „odrabia się” głodówką:
    wystarczy wrócić do planu (i tak jest niskosodowy) i nie dosalać,
  - **niezjedzone pudełko:** podpowiedź „❄ zamroź” (jeśli przepis się mrozi)
    albo „zjedz jutro” (jeśli mieści się w `fridge_days`). Bez śledzenia
    lodówki.

API: `POST /api/nutrition/plan` (to samo logowanie co `/api/analyze`, ta sama
blokada „jedna analiza naraz”), `GET/POST /api/nutrition/prefs`.
Zależności: dochodzi tylko `PyYAML` (Etap 4: `anthropic`).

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
    Gramatury skalujemy do 1000 kcal; propozycja z sodem > 750 mg na
    1000 kcal albo z czymś, czego nie lubisz, dostaje ⚠ i nie da się jej
    przyjąć. Produktów spoza bazy model w ogóle nie może wybrać (schemat
    JSON ma listę id z `foods.yaml`).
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
- ✅ **Szukacz „na mieście”.** Wpisujesz np. „WieśMac Podwójny”, a Claude
  API z narzędziem wyszukiwania w sieci szuka oficjalnej tabeli wartości
  odżywczych (najpierw strona sieci restauracji) i zwraca kcal, białko,
  tłuszcz, węglowodany i sód **ze źródłem (link)** oraz oznaczeniem „dane
  oficjalne” albo „szacunek”. Przed zapisem widzisz wartości i możesz je
  poprawić. Wynik trafia do pamięci podręcznej w bazie, więc ten sam posiłek
  drugi raz nie kosztuje nic, a lista „ostatnio na mieście” daje go jednym
  kliknięciem. Ten sam klucz API co generator przepisów; bez klucza zostaje
  ręczne wpisanie kcal.
  - *Rozważone:* Open Food Facts (darmowe, dobre dla produktów z kodem
    kreskowym, słabe dla fast foodów) jako opcjonalne pierwsze źródło
    później; scraping tabel restauracji odpada (kruche).
- 💡 **Opcjonalnie, później: samokalibracja wydatku.** Jeśli jesz według
  planu, to wiadomo, ile zjadłeś, a waga jest w bazie. Po 4–6 tygodniach
  trend wagi vs plan pozwala policzyć realną korektę zegarka, bez
  wpisywania czegokolwiek. Ma sens dopiero, gdy plan faktycznie jest w
  użyciu; to ten sam pomysł co samokalibrujące się VDOT.

## Rozszerzona baza i ceny (grudzień 2026)

- **Produkty:** 54 → 102. Nabiał wg asortymentu Biedronki i Lidla (skyr, twaróg
  chudy, kefir wysokobiałkowy, serek wiejski lekki, mozzarella light…), reszta
  głównie z Auchan. Potasu nie ma na etykietach, więc jest z tabel (USDA).
- **Przepisy:** 9 → 25 (7 śniadań, 9 obiadów, 9 kolacji), te same granice: ~1000 kcal,
  najwyżej 750 mg sodu na 1000 kcal, ≥ 3 dni w lodówce.
- **Świadomie poza bazą (za słone):** ser sałatkowy / feta, sery żółte, wędliny, ryby
  wędzone, kiszonki, tofu wędzone, passata z solą, kukurydza i groszek konserwowy.
- **Ceny:** `nutrition/prices.yaml`, osobno od `foods.yaml`, bo zmieniają się częściej.
  Pierwsza oferta = cena odniesienia, dalej inne sklepy i promocje. `waste_pct`
  dolicza obierki i pestki. Pozycje `source: szacunek` wymagają wpisania ceny.
- **Koszt:** `catalog.cost({id: gramy})` = koszt zużytych składników (nie paragon). ✅ W planie:
  - garnek: koszt jego składników (z porcjami do zamrażarki); pudełko = garnek × udział;
    dzień = suma pudełek;
  - porcja do zamrażarki zapisuje swój koszt w bazie (JSON porcji); porcje sprzed
    wprowadzenia cen dają „+ N bez ceny” zamiast 0 zł;
  - lista zakupów: osobno **szacunek paragonu** wg ceny odniesienia: pakowane =
    całe opakowania (5% luzu), „na wagę”/„luz” i ceny szacunkowe = za masę, w obu
    przypadkach z obierkami (`waste_pct`); przyprawy i tłuszcze z szafki pominięte;
  - `*` = w koszcie jest cena `szacunek` (przy garnkach tylko produkty z listy zakupów,
    przyprawy wymienione zbiorczo);
  - zapisane wcześniej plany nie mają kosztu – UI go wtedy nie pokazuje
    (`PLAN_VERSION` bez zmian).
- **Nie pobierać cen automatycznie:** Biedronka nie podaje cen na stronie, a sklep
  Auchan blokuje seryjne zapytania (HTTP 405). Aktualizacja ręczna, z paragonu.

## Szafka (grudzień 2026)

Pierwszy paragon pokazał, że bez stanu zapasów lista zakupów każe co tydzień kupować
makaron i przyprawy, które już leżą w domu. Szafka liczy więc **tylko to, co leży
tygodniami**: kategorie „Suche i sypkie”, „Przyprawy i tłuszcze” i mrożonki
(`catalog.tracked`). Lodówki dalej nie pilnujemy: świeże kupujesz pod plan.

- **Stan nieznany ≠ 0 g.** Produktu bez wpisu w szafce aplikacja nie liczy – lista
  zakupów działa jak dawniej (przyprawy: „sprawdź w szafce”). 0 g = „skończyło się”.
- **Lista zakupów** odejmuje znany stan: „masz w szafce” albo tylko brakująca część;
  szacunek paragonu liczy już tylko to, co trzeba dokupić.
- **„Kupione”** przy pozycji: produkt z szafki dostaje całe opakowania z paragonu
  (`pantry.bought_grams`), świeży tylko ptaszek. Odznaczenie cofa dokładnie tyle samo.
- **„Ugotowane”** przy planie zdejmuje ze szafki składniki garnków – tylko produkty
  o znanym stanie; odznaczenie oddaje to, co zdjęto (`plan["cooked"]`).
- **Planer woli zapasy, bez przymusu:** przepis, którego śledzone składniki (bez przypraw)
  masz w szafce, „udaje” w rotacji, że jedliśmy go do 7 dni wcześniej
  (`planner.rotation_key`, `STOCK_BONUS_DAYS`).
- **Paragon ze zdjęcia** (Claude, jedno zapytanie): przeglądarka zmniejsza zdjęcie,
  Claude zwraca pozycje dopasowane do bazy (structured output), Ty poprawiasz produkt,
  ilość i „do szafki”. Zapis dodaje zaznaczone pozycje do szafki i zapisuje ceny w tabeli
  `price_obs` (wspólnej – cena w sklepie jest dla wszystkich ta sama): półkową i osobno
  „po rabacie” (`promo`). `catalog.prices()` stawia je przed `prices.yaml`, więc ceny
  z paragonu stają się cenami odniesienia. Towar na wagę: cena za kg, liczony za masę.

## Dania gotowe, mrożone (grudzień 2026)

Czasem zamiast gotować kupujemy mrożone dania (Chef Select z Lidla, 11–15 zł za
opakowanie na 2 porcje). Lista w `nutrition/ready.yaml`: wartości na 100 g z etykiety,
masa opakowania, liczba porcji, cena (na razie `szacunek` 13 zł), jak podgrzać, cechy.

- „Danie gotowe do zamrażarki” w karcie zamrażarki: opakowanie -> porcje w tabeli
  `freezer` (`recipe_id` = `gotowe:<id>`, `ready: true`, `source_plan` = `gotowe`,
  więc ponowne ułożenie planu ich nie kasuje). Termin: data z opakowania albo 3 miesiące.
- Planer bierze je jak własne porcje z zamrażarki (stałe kcal, świeże pudełka domykają
  dzień); najpierw idą porcje z krótszym terminem, więc gotowce czekają na „czasami”.
- Bez podpowiedzi „przełóż wieczorem do lodówki” – grzejesz z mrożonego wg opakowania.
- Sód z soli (1 g soli = 400 mg sodu): porcja ma ok. 1000–1100 mg – ostrzeżenia dnia
  działają jak przy przepisach. Potasu etykiety nie podają, liczony jako 0.
- Do dodania: paella (brak zdjęcia tabeli wartości odżywczych).

## Uwagi zdrowotne (do stopki wydruku)

- Cel potasu > 4000 mg jest typowy dla DASH, ale **przy chorobie nerek albo
  lekach podnoszących potas** (np. inhibitory ACE, sartany, spironolakton)
  trzeba go ustalić z lekarzem. Próg jest w `config.yaml`.
- Wydatek kaloryczny z zegarka to szacunek. Plan go nie „wie”, tylko
  przelicza.

## Kolejność prac

1. Etap 1: grupa `energy` w sync + `nutrition/energy.py` + testy (FakeGarmin
   dostaje `get_calories_daily`). ✅ Sprawdzone na prawdziwym koncie.
2. Etap 2: `foods.yaml`, 9 przepisów, schemat Pydantic, preferencje w bazie + testy. ✅
3. Etap 3: planner (3–4 dni, mrożenie), endpointy, zakładka „Żywienie” w
   `index.html`, wydruk A4;
   „ptaszki” zjedzonych pudełek, ręczne „na mieście” i rozłożenie nadwyżki. ✅
   Endpointy `/api/nutrition/*` bez zapytań do Garmina: analiza wydaje token
   sesji (12 h, w bazie tylko skrót), a przeglądarka i tak czyści hasło.
   Cel (Garmin / utrzymanie / redukcja i tempo) wybierany w zakładce, zapisany
   per użytkownik. Nadwyżka „na mieście” obniża tylko następny plan, najwyżej
   o 10% dziennie; resztę odpuszczamy.
4. Etap 4: generator propozycji przepisów i szukacz „na mieście” (Claude
   API), przeglądanie i akceptacja. ✅ (testy z atrapą API)
   - `nutrition/claude.py`: model `claude-opus-5-5`, fallback po odmowie
     (beta `server-side-fallback`: gdy model odmówi, serwer API sam pyta
     drugi model), limit 30 wywołań dziennie na użytkownika, timeout 150 s
     (gunicorn ma 180 s).
   - `nutrition/proposals.py`: strukturalne wyjście JSON, przeliczanie
     naszym silnikiem; przyjęte przepisy w tabeli `user_recipes` jako `u<id>`,
     od razu w rotacji, z notatkami i „nie lubię” jak przepisy z repo; można
     je usunąć z rotacji (zapisane plany zostają).
   - `nutrition/finder.py`: wyszukiwanie w sieci (`web_search`) i wynik przez
     narzędzie `report_nutrition`; pamięć w tabeli `out_lookup`; sód z
     szukacza trafia też do wpisu „na mieście”.
   - Wdrożenie: `ANTHROPIC_API_KEY=...` w `/etc/biegam.env` (root, 600),
     usługa ma `EnvironmentFile=-/etc/biegam.env`, zależność `anthropic`.

Każdy etap to osobny commit z testami; CI jak dotąd.
