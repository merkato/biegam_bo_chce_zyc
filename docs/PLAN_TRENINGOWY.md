# Moduł treningowy – własny plan zamiast „Sugestii na dziś”

Stan: **etapy 1–4 gotowe** (28.12.2026), reszta to projekt.

Cel: aplikacja sama układa tydzień treningów i codziennie mówi, co dziś zrobić i dlaczego.
Bierze pod uwagę aktualną formę i zmęczenie, pogodę oraz czas, jaki zostawia praca.

Zasada nadrzędna: **sytuacja dnia może trening złagodzić, skrócić albo przełożyć, ale nigdy
go nie zaostrzy.** Plan ma pomagać biegać regularnie i zdrowo, a nie rozliczać z wykonania.

To nie jest porada medyczna. O powrocie do biegania i o limicie tętna decyduje lekarz.

---

## Decyzje do potwierdzenia

Projekt zakłada odpowiedzi z kolumny „Przyjęte”. Zmiana którejkolwiek nie wywraca reszty.

| # | Pytanie | Przyjęte | Inne możliwości |
|---|---|---|---|
| 1 | Skąd sytuacja zawodowa? | ✅ **Ustalone:** grafik wpisywany na każdy tydzień (zmiany 8 h i 12 h, także nocne) | – |
| 2 | Pogoda | ✅ **Ustalone:** miejsce wybierane na dany tydzień z listy własnych miejsc, Open-Meteo, współrzędne środka miejscowości | Bez pogody |
| 3 | Gdzie trening? | ✅ **Kierunek ustalony:** w aplikacji i w kalendarzu Garmin Connect (etap 5) | Tylko w aplikacji |
| 4 | Poranne odświeżanie | ✅ Przycisk „Odśwież”, na zapamiętanym urządzeniu bez hasła (etap 4) | Codzienne logowanie hasłem |
| 5 | Cel | ✅ **Ustalone:** 3 treningi w tygodniu, z czasem do 4. Przyjęte: regularność i baza tlenowa | Konkretny start z datą (osobny etap) |

---

## Jak to działa

```
baza (aktywności, HRV, RHR) ─┐
ustawienia i grafik pracy ───┼→ plan tygodnia ──→ decyzja na dziś ──→ karta „Dziś”
wykonane treningi ───────────┘   (stabilny)        ↑  (tylko łagodzi)
                                    samopoczucie, sygnały, pogoda
```

1. **Plan tygodnia** powstaje raz i się nie zmienia, dopóki nie klikniesz „ułóż od nowa”.
2. **Decyzja na dziś** liczy się przy każdym otwarciu: bierze trening z planu i ewentualnie go łagodzi.
3. **Wykonanie** aplikacja rozpoznaje sama z aktywności Garmina. Nic nie trzeba odhaczać.

Trening wybierają jawne reguły w kodzie, które da się przetestować. Claude nie decyduje o obciążeniu
i w tym projekcie nie jest potrzebny.

### Przykład karty

```
DZIŚ · wtorek                                         dane z: dziś 6:40
Marszobieg 22 min            tętno do 130, swobodna rozmowa
  3 min marszu · 4 × (2 min biegu + 2 min marszu) · 3 min marszu
Najlepiej 17:00–18:00: 4°C, bez deszczu
Dlaczego: trzeci krok powrotu, dwa poprzednie treningi bez zastrzeżeń
Złagodzone: było 30 min (6 powtórzeń), skrócone, bo HRV poniżej Twojej normy
[ Gorszy dzień: 20 min marszu ]   [ Jak się czujesz?  dobrze · tak sobie · źle ]
```

---

## Tryb planu

Tryb wybierasz ręcznie. Aplikacja może zaproponować zmianę, ale sama nigdy nie wyjdzie z pauzy.

| Tryb | Co planuje | Kiedy |
|---|---|---|
| **Pauza** (domyślny na start) | Nic. Pokazuje tylko sygnały i trendy | Przerwa, choroba, uraz |
| **Powrót** | Marsz → marszobieg → ciągły spokojny bieg | Po zgodzie lekarza; także gdy w ostatnich 28 dniach były mniej niż 4 biegi |
| **Baza** | Spokojne biegi + jeden dłuższy | Po ukończeniu drabiny powrotu |
| **Rozwój** | Baza + najwyżej 1 mocniejszy akcent w tygodniu | 8 regularnych tygodni bazy, dryf <5%, brak limitu tętna albo wyraźna zgoda w ustawieniach |

### Drabina powrotu

| Krok | Część główna (plus 3 min marszu przed i 3 min po) |
|---|---|
| 0 | marsz 25 min |
| 1 | 6 × (1 min biegu + 3 min marszu) |
| 2 | 6 × (2 + 2) |
| 3 | 5 × (3 + 2) |
| 4 | 4 × (5 + 2) |
| 5 | 3 × (8 + 2) |
| 6 | 2 × (12 + 2) |
| 7 | 25 min ciągłego spokojnego biegu |

- Krok w górę: 3 wykonane treningi na danym kroku, bez przekroczenia limitu tętna i bez „źle”.
- Krok w dół: limit tętna przekroczony przez co najmniej 60 s, dwa razy „źle” albo 10+ dni bez treningu.
- Przerwa 28+ dni: start od kroku 0. VDOT sprzed przerwy nie służy do ustalania tempa.

### Obciążenie w trybie Baza

- Objętość liczymy w **minutach** (bieg i marsz osobno), bo po przerwie CTL jest bliski zera i mało mówi.
- Najdłuższy bieg: najwyżej **+10% względem najdłuższego z ostatnich 30 dni**. To najważniejszy limit:
  w badaniu 5205 biegaczy z ryzykiem kontuzji wiązały się właśnie skoki pojedynczego biegu,
  a nie stosunek obciążenia tygodnia do poprzednich
  ([BJSM 2025](https://pmc.ncbi.nlm.nih.gov/articles/PMC12421110)). Badanie obserwacyjne, urazy zgłaszane samodzielnie.
- Tydzień: najwyżej +10% względem średniej z 3 ostatnich **wykonanych** tygodni; co 4. tydzień −30%.
  Wykonany = co najmniej 2 dni z biegiem w ostatnich 6 tygodniach; tydzień z jednym biegiem to przerwa i zaniżałby średnią.
  To ostrożna konwencja, a nie próg z badań.
- Przyrost CTL > 5/tydz. (próg z dashboardu): następny tydzień bez wzrostu.
- **Stosunek obciążeń** (29.12.2026): obciążenie treningów z Garmina z 7 dni do średniego tygodnia z 28 dni. Cel to ok. 1,0–1,2:
  - poniżej 1,0 tydzień może urosnąć o 15%, o ile nie ma żółtych sygnałów, a w poprzednim tygodniu były co najmniej 2 dni
    z biegiem (inaczej mały stosunek oznacza przerwę, a nie rezerwę). Najdłuższy bieg nadal rośnie najwyżej o 10%;
  - powyżej 1,3 tydzień nie rośnie. Lżejszy co 4. tydzień i próg CTL mają pierwszeństwo.
  - Dokładamy minuty, nie tętno. Stałe 1,2–1,3 wymagałoby wzrostu o 15–20% co tydzień, dlatego to granica, a nie cel.
  - Garmin liczy podobnie, ale z wagami, więc zegarek może pokazać trochę inną wartość. Przed dzisiejszym biegiem liczymy do
    wczoraj. Gdy któryś trening nie ma obciążenia, stosunku nie ma i plan działa jak wcześniej.
- Dryf ≥5%: tylko spokojne biegi. Brak wiarygodnego dryfu traktujemy tak samo.
- Opuszczonego treningu nie odrabiamy. Można go przełożyć na wolny dzień, jeśli nie powstaną dwa treningi dzień po dniu.

### Luźny grafik

Luźny tydzień = co najmniej 4 dni wolne, bez zmiany nocnej (także w niedzielę przed) i najwyżej jedna zmiana 12 h. Wtedy:
- tydzień może urosnąć o 15% zamiast 10%, o ile stosunek obciążeń nie przekracza 1,2 i nie ma żółtych sygnałów,
- czwarty trening jest możliwy już po 2 regularnych tygodniach (zamiast 4), jeśli zwykłe biegi zostają po co najmniej 35 min.

Najdłuższy bieg nadal rośnie najwyżej o 10%. Decyzja dnia dalej może tylko łagodzić.

### Przygotowanie do startu

Cel (nazwa, data, dystans do półmaratonu, tempo) wpisuje się w ustawieniach planu. Działa w trybie Baza i Rozwój od 12 tygodni
przed startem; drabina powrotu i pauza mają pierwszeństwo. Tygodnie liczymy wstecz od zawodów (`race` w `config.yaml`):

| Do startu | Co się dzieje |
|---|---|
| 12–7 tygodni | Więcej minut: do +10% względem **ostatniego pełnego** tygodnia (+15% przy luźnym grafiku lub małym obciążeniu) |
| 6 | Lżejszy tydzień (−30%) |
| 5–3 | Dalszy wzrost; jeden bieg ma odcinki w tempie docelowym (2 × 8, 2 × 10, 3 × 10 min). Szczyt 3 tygodnie przed startem |
| 2 i 1 | Odciążenie: 85% i 60% pełnego tygodnia, krótsze odcinki w tempie docelowym zostają |
| 0 | Dwa krótkie, lekkie biegi, 2 dni bez treningu, start |
| po starcie | 3 dni bez treningu i tydzień regeneracji |

- Najdłuższy bieg to do połowy tygodnia, najwyżej 120 min i najwyżej +10% względem najdłuższego z 30 dni. Tydzień ma najwyżej 240 min.
- Odcinki w tempie docelowym tylko bez żółtych sygnałów, po 3 tygodniach z regularnym bieganiem, a przy limicie tętna za zgodą.
  Wchodzą mimo dryfu ≥5%, bo to tempo półmaratonu, a nie interwały; granica tętna jak dla akcentu.
- Po tygodniu prawie bez biegania plan nie rośnie. Opuszczonych treningów nie odrabiamy.
- Karta startu pokazuje cel, prognozę z obecnej formy i słupki tygodni. Prognoza zakłada wykonanie planu i liczy tym samym wzorem,
  co prawdziwe układanie. Liczby są ostrożną konwencją, nie progiem z badań.

### Czwarty trening

- Tylko w trybie Baza lub Rozwój, gdy pozwolisz na to w ustawieniach („do 4”), po **4 kolejnych tygodniach z 3 wykonanymi
  treningami** i bez dwóch żółtych sygnałów naraz.
- Jest najkrótszy w tygodniu: spokojnie, 20–30 min. Limit +10% na tydzień nadal obowiązuje, więc w pierwszych
  tygodniach pozostałe treningi mogą się skrócić.
- Czterech treningów nie da się stale rozdzielić dniem przerwy. Dopuszczamy więc **jedną parę dzień po dniu**: jeden
  z nich to ten krótki, a drugi nie jest ani najdłuższy, ani z akcentem. Nigdy trzy dni z rzędu.
- Tydzień ze zmianą nocną, lżejszy (co 4.) albo z sygnałami ostrzegawczymi: z powrotem 3.

### Intensywność

- Spokojny bieg: górna granica = mniejsza z wartości **limit od lekarza − 5** i **HRrest + 75% rezerwy tętna**.
  Do 31.12.2026 było 70%: alarm wymuszał hamowanie, które skracało krok i pogarszało odczucia. Po alarmie lepsza jest
  minuta marszu niż coraz wolniejszy trucht (tak mówi karta i opis treningu; tekstu samego alarmu na zegarku nie da się zmienić).
- Obok tętna zawsze jest test mowy: „możesz mówić pełnymi zdaniami”. Przy lekach obniżających tętno
  (np. beta-blokerach) tętno zaniża wysiłek, więc wtedy ważniejsza jest rozmowa.
- Tempo pokazujemy tylko orientacyjnie, z „tempa przy tętnie”, i nie wcześniej niż po 3 biegach z ostatnich 42 dni.

---

### Przebieżki
W trybach Baza i Rozwój każdy spokojny bieg ma pod koniec 3 × (20 s przebieżki + 100 s truchtu lub marszu), kosztem
spokojnej części, więc czas całości się nie zmienia. Cel: lżejszy krok, ekonomia biegu i mniej monotonii.
- To nakładka na gotowy trening (`engine.with_strides`), nie zapisujemy jej w planie.
- Bez przebieżek: ból nóg, żółty sygnał, gorsza pogoda, tydzień po starcie, limit tętna bez zgody na akcent,
  bieg z mniej niż 15 min spokojnej części.
- Na zegarku te odcinki nie mają granicy tętna, bo tętno reaguje na nie z opóźnieniem.

### Ból nóg
Po biegu karta pyta „Czy przy bieganiu bolą nogi?” (`engine.legs_state`, progi w `legs:`):

| Odpowiedź | Skutek |
|---|---|
| Nie | plan bez zmian |
| Tylko w biegu | następne biegi do 40 min, bez mocniejszych odcinków i przebieżek, aż jeden przejdzie bez bólu |
| Także w chodzie | przerwa od biegania do odpowiedzi „Nie”, potem bieg na próbę do 40 min |

Przez 7 dni od bólu układany tydzień nie rośnie i nie ma czwartego treningu.

## Decyzja na dziś

Reguły są sprawdzane od góry. Karta pokazuje każdą, która zadziałała.

### 1. Sygnały z organizmu

| Sygnał | Źródło | Skutek |
|---|---|---|
| Tryb Pauza | ustawienia | brak treningu |
| „Źle”, gorączka, ból przy chodzeniu | odpowiedź na karcie | odpoczynek |
| Tętno spoczynkowe: 3 dni ≥5 ponad normę | `kpi.rhr_alert` | żółty |
| HRV: średnia 7 dni poniżej dolnej granicy pasma | serie `hrv_7d`, `hrv_lower` | żółty |
| TSB < −25 | `kpi.tsb` | żółty |
| „Tak sobie” | odpowiedź na karcie | żółty |

- **Jeden żółty:** trening krótszy o ok. 30% (do pełnych powtórzeń) i spokojny (akcent zamienia się w spokojny bieg).
- **Dwa żółte lub więcej:** odpoczynek albo marsz do 30 min, nie dłuższy niż 70% planowanego treningu.
- **Ból w klatce, omdlenie, nietypowa duszność, kołatanie serca:** karta nie proponuje treningu, tylko każe
  przerwać wysiłek i skontaktować się z lekarzem, a przy objawach nagłych dzwonić pod 112. Plan przechodzi w Pauzę.
- Brak danych to nie zielone światło: karta pisze „brak świeżego HRV, oceń sam”. Sygnały starsze niż 2 dni się nie liczą.

### 2. Praca i czas

Grafik jest znany z góry, ale nie jest stały, więc wpisujesz go **na każdy tydzień** (można kilka tygodni naprzód).
Dla dnia wybierasz typ zmiany, a dla tygodnia miejsce. Godziny zmian dziennych, wyjścia z domu i snu ustawiasz raz,
w ustawieniach. Zmiany nocne są rzadkie i mają różne godziny, więc wpisujesz je przy konkretnym dniu.
Zmiana nocna należy do dnia, w którym się **zaczyna**.

Praca jest siedząca, więc długa zmiana nie liczy się jako zmęczenie fizyczne. Po 12 h spokojny ruch ma wręcz
pomóc oczyścić głowę. Ogranicza **pora** (wolne dopiero po 19:00), a po nocnych **brak snu**.

| Dzień | Najwięcej, co plan zaproponuje |
|---|---|
| Wolne | każdy trening, tu trafia najdłuższy |
| Zmiana dzienna 8 h | zwykły trening do 60 min, bez najdłuższego |
| Zmiana dzienna 12 h | trening „na czystą głowę” rano przed pracą albo wieczorem: spokojnie, do 45 min razem z marszem |
| Przed nocną | do 30 min spokojnie, koniec co najmniej 3 h przed zmianą |
| Zejście z nocnej (dzień po) | odpoczynek albo do 30 min marszu po odespaniu |
| Pierwszy wolny po serii nocnych (2+) | spokojnie, bez najdłuższego treningu |

- Gdy pasują dwa wiersze (np. zejście z nocnej i kolejna nocna), obowiązuje ostrzejszy.
- **Rano przed zmianą** (8 h i 12 h): okno od najwcześniejszej godziny startu do wyjścia z domu minus 30 min na prysznic
  i przygotowanie. Tylko spokojnie, na początek 5 min marszu zamiast 3. Długość ogranicza okno.
- **Rano czy wieczorem:** wygrywa pora z lepszą pogodą; przy podobnej ta, którą wolisz (ustawienie). Poranka nie
  proponujemy po zmianie nocnej, po treningu poprzedniego wieczoru ani gdy między snem a pobudką byłoby mniej niż 6,5 h.
- **Karta „Jutro”:** od popołudnia pokazuje trening na następny ranek, żeby dało się przygotować. O świcie nocne HRV
  może nie być jeszcze zsynchronizowane, więc decyzja opiera się na danych z poprzedniego dnia i pytaniu o samopoczucie.
- **Wieczór po 12 h:** tylko spokojnie, bez akcentów, koniec co najmniej 1,5 h przed snem (godzinę snu podajesz
  w ustawieniach). Gdy okno jest krótsze, skraca się trening. Karta od razu podaje wersję minimum: 20 min marszu.
- **Po zmroku:** oświetlona i znana trasa, czołówka i odblaski. W miejscu „górzystym” po zmroku nie ma biegu
  w terenie: marsz po oświetlonej drodze albo wariant pod dachem. Pogodę bierzemy z godzin treningu, nie z całego dnia. Zimą dotyczy to też poranków.
- W dzień 12 h bez zaplanowanego treningu karta może zaproponować do 30 min luźnego spaceru. Jest dobrowolny,
  nie liczy się jako trening ani jako opuszczony.
- Układanie tygodnia: najpierw dni wolne, potem 8 h, potem 12 h; co najmniej dzień przerwy między treningami, liczony
  także przez granicę tygodni (wyjątek: sekcja „Czwarty trening”). Jeśli grafik nie mieści 3 treningów, jest ich mniej
  i nic nie odrabiamy.
- Po nocnej zmianie HRV i tętno spoczynkowe bywają nietypowe albo ich brak. Nadal działają jako sygnały,
  a brak pomiaru nie jest zielonym światłem.
- Tydzień bez wpisanego grafiku: karta prosi o uzupełnienie i nie zgaduje godzin.
- Zmianę jednego dnia (zamiana dyżuru) wpisujesz w grafiku; plan pozostałych dni układa się wtedy od nowa.
- Dziś mniej czasu, niż trzeba: wersja skrócona. Poniżej 20 min: spacer albo przełożenie.

### 3. Pogoda

Bierzemy pogodę z miejsca wpisanego na ten tydzień. Szukamy najlepszej godziny **poza zmianą i snem**, a dopiero potem skracamy lub zamieniamy trening.

| Warunek w danej godzinie | Skutek |
|---|---|
| Burza (`weather_code` 95–99), porywy ≥70 km/h | nie na zewnątrz |
| Temperatura odczuwalna ≥32°C albo ≤ −15°C | nie na zewnątrz |
| Odczuwalna 27–32°C | −30% czasu, tylko spokojnie, woda |
| Odczuwalna od −15 do −8°C | tylko spokojnie, cieplejszy strój |
| Temperatura ≤1°C i opad w ostatnich 12 h | ostrzeżenie „może być ślisko”, proponowany wariant pod dachem |
| Europejski indeks jakości powietrza (EAQI) 60–80 | −30% i spokojnie |
| EAQI >80 | nie na zewnątrz |
| Po zmroku | informacja: czołówka i odblaski |

- „Nie na zewnątrz” oznacza rowerek lub bieżnię, jeśli zaznaczysz w ustawieniach, że masz dostęp. Bez tego (stan domyślny): druga pora dnia,
  inny dzień w tygodniu, a na końcu odpoczynek. Wszędzie, gdzie mowa o wariancie pod dachem, działa ta sama kolejność.
- Progi to wartości startowe z rozsądku, w `training/config.yaml`; do korekty po pierwszych tygodniach.
- Awaria serwisu nie blokuje planu. Karta pisze „bez pogody”.

---

## Dane i integracje

### Ustawienia po stronie serwera

✅ Limit tętna, HR spoczynkowe i HR max są na serwerze (`training/service.py`, `meta` → `training_settings`).
Przeglądarka ich nie pamięta, żeby stara wartość z innego urządzenia nie nadpisała nowej.

- Wartość wpisana w formularzu analizy aktualizuje ustawienie. **Puste pole nie kasuje limitu**, bo inaczej
  logowanie z nowego telefonu usunęłoby go po cichu. Skasować można tylko w zakładce Trening.

### Forma liczona bez Garmina

✅ `fitness.fitness_state(email, today, limits)`:

- woła `analyze()` na danych z bazy, z `get_derived` bez pobierania szczegółów,
- zawsze liczy na dziś, a nie na zakres wybrany na dashboardzie,
- obsługuje `NoData`: po długiej przerwie brak treningów to normalny stan, a nie błąd,
- podaje w `last` daty ostatnich prawdziwych pomiarów, bo serie HRV są wypełniane w przód i same nie pokazują, że dane są stare.

✅ `/api/analyze` przy braku treningów w zakresie nie kończy się już błędem 404: wydaje token (Żywienie i Trening działają),
a dashboard pokazuje tętno spoczynkowe, HRV i wagę (`analysis.no_training`).

### Pogoda: Open-Meteo

- Prognoza `https://api.open-meteo.com/v1/forecast`: `temperature_2m`, `apparent_temperature`, `precipitation`,
  `precipitation_probability`, `wind_gusts_10m`, `weather_code`, `is_day`; `past_days=1`, `timezone=Europe/Warsaw`.
- Powietrze `https://air-quality-api.open-meteo.com/v1/air-quality`: `european_aqi`, `pm2_5`, `pm10`.
- Bez klucza, tylko do użytku niekomercyjnego, limit poniżej 10 000 zapytań dziennie. Dane na licencji CC BY 4.0:
  w stopce podajemy Open-Meteo i CAMS.
- Serwis może trzymać współrzędne w logach do 90 dni. Dlatego pyta serwer, a nie przeglądarka; wysyłamy tylko
  współrzędne środka miejscowości (nie adresu), bez konta i identyfikatorów. Bez zaokrąglania do 0,1°: w górach
  przesunięcie o kilka kilometrów zmienia wysokość, a z nią temperaturę.
- Miejsce ma znacznik „górzyste”: trening sterowany tylko tętnem, bez tempa, a przy podbiegach marsz.
- Pamięć podręczna 1 h, timeout 5 s, po awarii 5 min przerwy; prognoza z pamięci liczy się najwyżej 6 h. Wystarcza biblioteka standardowa.

### Poranne odświeżanie (etap 4)

Zapytań w tle nadal nie ma. `POST /api/training/refresh`, uruchamiany tylko kliknięciem, dociąga przez `Gateway`
ostatnie aktywności, tętno spoczynkowe i HRV: zwykle 3 zapytania, najwyżej raz na 15 min, z tą samą blokadą co analiza.

Dziś token sesji żyje w pamięci strony (znika po odświeżeniu), a `get_client` wymaga hasła. Potrzebne więc:

- opcja „Zapamiętaj to urządzenie”: ciasteczko `HttpOnly`, `Secure`, `SameSite=Strict`, 30 dni, w bazie tylko skrót;
  „Wyloguj” unieważnia je na serwerze,
- wznowienie klienta z zapisanych tokenów Garmina bez hasła. Gdy tokeny wygasną: zwykłe logowanie.

**Koszt:** kto przejmie odblokowany telefon, zobaczy dane i odświeży je bez hasła. Dlatego opcja jest domyślnie wyłączona.

### Kalendarz Garmin Connect i zegarek (etap 5)

Treningi biegowe z planu trafiają do biblioteki treningów i kalendarza w Garmin Connect, a stamtąd przy synchronizacji
z telefonem do kalendarza w zegarku. Według instrukcji Instincta trening z danego dnia można stamtąd uruchomić.

**Na ekranie**
- „Wyślij tydzień do kalendarza Garmin”: wszystkie biegi od dziś do niedzieli jednym kliknięciem. Nowy tydzień wysyła się
  od poniedziałku, bo wtedy powstaje jego plan.
- Gdy plan się zmieni (przełożenie, nowy grafik, „ułóż od nowa”), pojawia się „Zaktualizuj kalendarz Garmin” z listą zmian.
  Nic nie wysyła się samo.
- Gdy dzisiejszy trening jest złagodzony, karta proponuje wysłać wersję złagodzoną. Inaczej zegarek pokazałby pełną.
- „Usuń z kalendarza Garmin” zabiera tylko treningi wysłane przez aplikację. W pauzie i po zgłoszeniu objawów
  karta podpowiada to sama, bo inaczej zegarek dalej proponowałby bieg.

**Trening**
- Rozgrzewka marszem jest krótka (3 min, rano 5). Po 5 min marszu zegarek pokazał pierwsze przygotowanie wydolnościowe
  dopiero po ok. 8 min, a w biegach bez marszu pokazuje je po 6 min. Jeden pomiar, do sprawdzenia przy kolejnych biegach.
- Marsz na początek, bieg, marsz na koniec; marszobieg jako powtórzenia. Kroki na czas, bez tempa.
- Bieg z zakresem tętna: góra to granica z karty. Dół ustawiamy nisko, żeby zegarek nie poganiał.
- Nazwa zaczyna się od „Biegam:”, żeby w Connect było widać, skąd pochodzi. Pora, miejsce i pogoda nie są wysyłane.
- Marsz i wędrówka zostają w aplikacji: Garmin nie ma dla nich typu treningu.

**Zapytania** (przez `Gateway`, z budżetem i blokadą jak w analizie)

| Zmiana w planie | Wywołania |
|---|---|
| Nowy trening | `upload_workout` + `schedule_workout` = 2 (tydzień z 3 biegami: 6) |
| Inna treść, ten sam dzień | `update_workout` = 1, wpis w kalendarzu zostaje |
| Inny dzień | usunięcie i nowy trening = 4 |
| Usunięty | `unschedule_workout` + `delete_workout` = 2 |
| Bez zmian | 0 |

**Bezpieczeństwo**
- Tabela `garmin_workouts` (email, data, id treningu, id wpisu, skrót treści). Zmieniamy i kasujemy **wyłącznie** zapisane tam id.
- Id zapisujemy zaraz po każdym zapytaniu, więc przerwana wysyłka dokończy się bez duplikatów. Gdy nie wiadomo, czy zapis
  doszedł (brak odpowiedzi), przed ponowieniem czytamy kalendarz (`get_scheduled_workouts_by_period`, 1 zapytanie).
- Trening skasowany ręcznie w Connect uznajemy za usunięty, bez błędu. Nieodbyty trening z minionego dnia znika przy
  następnej wysyłce, a wykonany po 7 dniach (sam zapisany bieg to osobna aktywność, zostaje zawsze).
- Gdy Garmin odrzuci zmianę w miejscu, trening jest usuwany i tworzony od nowa.
- Przy zapisie biblioteka zgłasza 429 jako zwykły błąd połączenia, dlatego kody HTTP rozpoznaje `Gateway`.
- Różnicę między planem a kalendarzem liczy czysta funkcja, testowana bez sieci.
- `push_workout_to_device` pomijamy: kalendarz wystarcza, a to dodatkowe zapytania.

**Najpierw próba na prawdziwym koncie** (kod gotowy 28.12.2026, `training/garmin_calendar.py`): jeden trening wysłany,
obejrzany na zegarku i usunięty. Od 29.12.2026 wysyła się cały tydzień.
Do logu serwera trafiają nazwy pól odpowiedzi Garmina, bez wartości.

**Wynik próby (29.12.2026):** udana. Trening pojawił się na zegarku z trzema krokami i zastąpił „Sugestię na dziś”.
Alarmy tętna pomagają nie przesadzić, więc zostają. Wysłanie i usunięcie przeszły bez błędów, a odpowiedzi zawierają
`workoutId` i `workoutScheduleId`. Usuwanie działa. Niesprawdzone na prawdziwym koncie: `update_workout`.

### Czego świadomie nie bierzemy

- **Gotowość treningowa i status treningu Garmina:** zamknięta formuła, a to ją właśnie zastępujemy.
- **Sen, stres, Body Battery:** na start wystarczą HRV, tętno spoczynkowe i pytanie o samopoczucie. Do rozważenia później,
  jeśli Garmin zwraca je dla tego zegarka.
- **Kalendarz z pracy:** wpisanie siedmiu zmian raz w tygodniu wystarcza i nie wymaga nowych uprawnień.

### Żywienie

Typ dnia przekazujemy do planera pudełek zamiast zgadywania z 8 tygodni (`planner.default_day_types`). Uwaga na próg:
dzień „treningowy” w żywieniu to **≥300 kcal** z aktywności, a krótki marszobieg zwykle tyle nie da. Liczymy więc
minuty × Twoja mediana kcal/min dla danego typu i dopiero wynik porównujemy z progiem.

---

## Budowa

```
training/
  config.yaml     progi i limity z tego dokumentu
  schema.py       Pydantic: ustawienia, miejsca, grafik tygodnia, trening, plan
  engine.py       tryby, drabina, układanie tygodnia, decyzja na dziś – czyste funkcje
  weather.py      Open-Meteo + ocena godzin (ocena jako czysta funkcja)
  service.py      logika endpointów, odczyt bazy
templates/training.html, training_js.html     zakładka „🏃 Trening”
tests/test_training_engine.py, test_training_weather.py, test_training_api.py
```

Tabele (`store.py`):

| Tabela | Klucz | Zawartość |
|---|---|---|
| `training_plans` | email, poniedziałek tygodnia | JSON planu z `v` (`PLAN_VERSION`) |
| `training_weeks` | email, poniedziałek tygodnia | grafik: zmiana na każdy dzień, miejsce |
| `training_days` | email, data | samopoczucie, czas na dziś, przełożenie, id treningu w Garminie |

Ustawienia, godziny zmian i lista miejsc: `meta`. Pogoda: pamięć podręczna w `meta`, wspólna dla tych samych współrzędnych.

Endpointy (token jak w żywieniu, bez zapytań do Garmina poza dwoma ostatnimi):

| `POST /api/training/…` | Rola |
|---|---|
| `state` | karta „Dziś”, tydzień, ustawienia, wiek danych |
| `settings` | limity tętna |
| `prefs` | tryb, 3 lub do 4 treningów, godziny zmian i snu, ulubiona pora, lista miejsc, dostęp do bieżni i rowerka |
| `week` | grafik i miejsce na tydzień |
| `plan` | ułóż tydzień od nowa |
| `day` | samopoczucie, czas na dziś |
| `move` | przełożenie dzisiejszego treningu na inny dzień tygodnia |
| `refresh` | krótka synchronizacja (etap 4) |
| `calendar` | wyślij, zaktualizuj lub usuń treningi w kalendarzu Garmin (etap 5) |

**Rozpoznanie wykonania:** co najmniej 70% planowanego czasu tego samego dnia. Bieg zaliczają tylko minuty biegu, bo codzienne
spacery (np. do pracy) zaliczałyby go same; marsz z planu zalicza każda aktywność z `LOAD_TYPES`. Kilka aktywności jednego
dnia sumujemy. Tabela tygodnia pokazuje bieg i spacery osobno, a za krótki bieg jako „krócej niż w planie”.

---

## Etapy

Każdy etap to osobny commit z testami i działa bez następnych.

| Etap | Zakres | Gotowe, gdy |
|---|---|---|
| **1. Fundament** ✅ | Ustawienia na serwerze, `fitness_state`, wejście do zakładek mimo braku treningów | Limit tętna przeżywa logowanie z nowej przeglądarki; puste konto nie daje błędu |
| **2. Plan i karta „Dziś”** ✅ | Tryby, drabina, układanie tygodnia, grafik, sygnały, samopoczucie, zakładka | Plan bez pogody nadaje się do codziennego użytku |
| **3. Pogoda** ✅ | Open-Meteo, wybór godziny, wariant pod dachem | Awaria serwisu nie zmienia planu |
| **4. Poranek** ✅ | „Zapamiętaj to urządzenie”, `refresh` | Świeża karta jednym kliknięciem, ≤3 zapytania w typowym przypadku |
| **5. Kalendarz Connect** | Próba na jednym treningu, potem wysyłka, aktualizacja i usuwanie tygodnia | Sprawdzone na prawdziwym zegarku |
| **6. Połączenie z żywieniem** | Typ dnia z planu treningowego | Pudełka większe tylko w dni ≥300 kcal |

Później, jeśli będzie potrzeba: temperatura z czasu biegu przy ocenie dryfu
(`get_activity_weather`, jedno zapytanie na bieg), wydruk tygodnia.

### Uściślenia z etapu 2

- Zamiast godziny wyjścia z domu jest **dojazd w minutach**: wyjście = początek zmiany − dojazd, wolne = koniec + dojazd.
- W bazie zapisuje się tylko plan bieżącego tygodnia. Podgląd „jutro” z niedzieli na poniedziałek liczy się na próbę.
- Tydzień układa się tylko z kompletnym grafikiem (7 dni). Zmiana ustawień lub grafiku układa resztę tygodnia od nowa.
- Granica tętna i opis treningu liczą się przy wyświetlaniu, więc nowy limit działa od razu, także w gotowym planie.
- Gdy tryb złagodnieje (np. przez przerwę w bieganiu), plan tygodnia układa się od nowa bez pytania. W drugą stronę nigdy.
- Rano w trybie Baza dłuższy marsz na początek skraca bieg, a nie wydłuża treningu (limit +10%).
- Bez położenia nie znamy zachodu słońca: ostrzeżenie o zmroku działa według pory roku, dokładnie dopiero z pogodą (etap 3).
- Na później: orientacyjne tempo na karcie oraz „dostęp do bieżni i rowerka” (razem z pogodą).

### Uściślenia z etapu 3

- Położenie miejsca wybiera się z wyszukiwarki Open-Meteo. Trafia do niej tylko wpisana nazwa miejscowości.
- Pogoda nie zmienia zapisanego planu. Przy wyświetlaniu wybiera porę i może trening złagodzić, a zmianę dnia tylko podpowiada
  (przy „Przełóż na” widać prognozę).
- O ocenie decyduje najgorsza godzina treningu. Pora z planu zostaje, chyba że druga jest wyraźnie lepsza (`switch_cost`).
- W dzień wolny pory szukamy między 7:00 a 21:00. Bez wpisanych godzin zmiany pory nie zgadujemy.
- Marznący deszcz też oznacza „nie na zewnątrz”. Śliskość zniechęca do danej godziny i daje ostrzeżenie, ale nie zakazuje.
- Po wykonanym treningu pogoda niczego już nie zmienia na karcie.
- Zmrok pochodzi z prognozy; bez niej działa ostrzeżenie według pory roku.

### Meteogram (31.12.2026)
- Przy treningu, który jeszcze przed nami, karta i tydzień pokazują całą dobę: linia temperatury i godzinowe słupki opadów
  w dwóch panelach na wspólnej osi, z zaznaczoną proponowaną porą. Dane: `meteo` w odpowiedzi (`weather.day_rows`).
- Skala opadów sięga co najmniej 2 mm/h, a temperatury 6 °C, żeby mżawka i drobne wahania nie wyglądały groźnie.
- Open-Meteo podaje opady, porywy i kod pogody za poprzednią godzinę. Do 31.12.2026 czytaliśmy je z godzinnym opóźnieniem.

### Uściślenia z etapu 4

- Zapamiętane urządzenie ma własny token, który służy tylko do wydania zwykłej sesji (`/api/resume`, bez zapytań do Garmina).
  Ważny 30 dni od logowania hasłem, bez przedłużania. Kasują go wylogowanie, logowanie bez zaznaczenia opcji i zmiana hasła.
- Opcja działa tylko po HTTPS; na stronie otwartej przez HTTP jest ukryta.
- Bez hasła aplikacja nigdy nie loguje się przez SSO. Gdy tokeny Garmina wygasną, prosi o zwykłe logowanie.
- Odświeżenie to 3 zapytania; po restarcie serwera albo 6 h przerwy biblioteka dokłada swoje przy wznowieniu z tokenów.
- Także pełny dashboard da się policzyć bez hasła, przyciskiem „Policz dashboard”.

### Testy, które muszą być od początku

Sprawdzane na wielu losowych kombinacjach danych wejściowych:

- żadna granica tętna w treningu nie przekracza limitu od lekarza − 5,
- żadna kombinacja sygnałów, pracy i pogody nie wydłuża ani nie zaostrza treningu z planu,
- tryb Pauza nigdy nie zwraca treningu, a aplikacja sama z niej nie wychodzi,
- najdłuższy bieg ≤110% najdłuższego z 30 dni (w trybie Baza i Rozwój),
- nie ma dwóch treningów dzień po dniu, także na granicy tygodni, poza jedną dozwoloną parą przy 4 treningach,
- poranny trening kończy się co najmniej 30 min przed wyjściem do pracy,
- po zmianie nocnej nigdy nie ma biegu, przed nocną trening ma najwyżej 30 min,
- po zmianie 12 h trening jest zawsze spokojny, ma najwyżej 45 min i kończy się co najmniej 1,5 h przed snem,
- brak HRV, RHR, pogody, grafiku lub jakichkolwiek biegów nie powoduje błędu,
- każda decyzja ma niepusty powód.

## Ryzyka

| Ryzyko | Co z tym robimy |
|---|---|
| Fałszywe poczucie bezpieczeństwa („aplikacja pozwoliła”) | Ręczny tryb Pauza, test mowy, jasna granica: lekarz decyduje |
| Tętno z nadgarstka skacze | Limit w dół drabiny dopiero przy przekroczeniu przez ≥60 s, gdy są szczegóły biegu (nowe pole w `metrics.derive_run`, więc podbicie `DERIVED_VERSION`); bez nich krok zostaje bez zmian, a karta ostrzega. Dashboard nadal liczy każde |
| Stare dane rano | Widoczny wiek danych; stare sygnały się nie liczą |
| Ban lub zmiana API Garmina | Wszystko przez `Gateway`, zapis tylko po kliknięciu, plan działa bez zapisu |
| Progi z sufitu | Wszystkie w jednym pliku, z powodem na karcie; przegląd po 4–6 tygodniach używania |
