# CHANGELOG

Każda zmiana `contracts/api.md` od tagu `faza-1`: data, co i dlaczego.

## 2026-12-19 — wersja 3 kontraktu (faza 3, klasyczny MAS)

Tematy symulatora **[F2]** i format komend do aktuatorów się nie zmieniają. Zmiany dotyczą
tematów, które publikują agenci, i weszły do kontraktu przed kodem agentów.

| Zmiana | Powód |
| --- | --- |
| Wspólna koperta rozmów agentów: `performative`, `from`, `to`, `conversation_id`, `type`, `content`, `tick`, `sim_time` (zamiast `from`/`to`/`type`/`payload`) | wymaganie fazy 3: protokół z performatywem i identyfikatorem rozmowy; bez `conversation_id` nie da się powiązać odpowiedzi z prośbą ani odtworzyć rozmowy z logu |
| `agro/plan` i `agro/plan/verdict` w tej samej kopercie; plan w `content` (pola planu bez zmian, tylko `tick` i `sim_time` przechodzą do koperty) + opcjonalne `meta` (`policy`, `latency_ms`, `tokens_in`, `tokens_out`, `fallback`) | jeden format dla wszystkich rozmów; LLM w fazie 4 generuje tylko `content`, a Planner dokleja kopertę; `meta` przenosi koszt decyzji do `agro/log/decision` |
| Rodzaje rozmów `water_budget`, `plan`, `verdict`, `irrigate` z listą performatywów i treści (w miejsce `resource_status`/`irrigate`/`error`) | koordynacja: negocjacja przydziału wody Planner ↔ Resource, walidacja planu przez Safety, zlecanie dawek ValveAgentom z potwierdzeniem wyniku |
| `agro/zone/<zone>/state`: `quality` dostaje wartość `faulty`, dochodzą `source`, `fault`, `age_ticks`, `raw_pct`; `vwc_pct` może być `null` | Planner musi wiedzieć, ile lat ma odczyt, czy czujnik jest zawieszony albo dryfuje i czy wartość pochodzi z czujnika, czy z modelu bilansu wody |
| Kody powodów odrzucenia planu w formacie `<kod>:<strefa lub pole>[=wartość]` | uwaga po fazie 2: odrzucenie ma mówić, co jest nie tak — w fazie 4 te same powody dostanie LLM |
| `agro/log/decision`: pola `policy`, `items`, `rationale`; `latency_ms` może być `null` | wizualizator i ewaluacja pokazują decyzję z uzasadnieniem bez łączenia kilku tematów |
| `agro/notify`: pole `agent_id`, publikować może każdy agent | o awarii czujnika, braku wody czy niedziałającym agencie informuje ten agent, który to wykrył |
| Zasada: na `agro/actuators/#` publikują tylko `resource` i `valve_<zone>`, plan bez `accept` Safety nie jest wykonywany | walidator bezpieczeństwa jako punkt wymiany na fazę 4 (LLM nie dostaje dostępu do aktuatorów) |

## 2026-12-18 — wersja 3 kontraktu (faza 3, symulator)

Formaty wiadomości czujników, stanu urządzeń i komend się nie zmieniają. Zmienia się treść
pola `reason` w odrzuceniach (ack) i dochodzą nowe możliwości symulatora.

| Zmiana | Powód |
| --- | --- |
| `reason` w ack ma format `kod:pole=wartość (podpowiedź)`, np. `out_of_range:value.duration_min=360 (1..120)`, `unknown_zone:Z9 (known: Z1, Z2, Z3, Z4)` | uwaga prowadzącego po fazie 2: odrzucenie ma mówić, co jest nie tak — agent (a w fazie 4 LLM) musi wiedzieć, które pole poprawić |
| Ujednolicone kody: `invalid_type`, `missing_field`, `unexpected_field`, `empty_field`, `too_long`, `out_of_range`, `unknown_action` zastępują `payload_not_object`, `invalid_field`, `value_must_be_bool`, `value_must_be_object`, `duration_not_integer`, `duration_out_of_range`, `unexpected_field_in_value`, `reason_too_long` | jeden kod na rodzaj błędu + nazwa pola zamiast osobnego kodu na każde pole; łatwiej obsłużyć w agentach i w SafetyAgent |
| Kody stanu (`device_fault`, `pump_off`, `tank_low`, `daily_limit_reached`, `device_error`) bez zmian | agenci porównują je wprost — zmiana zepsułaby istniejące reguły reakcji na odrzucenie |
| Zapisana kolejność walidacji: format i zakres → świeżość i duplikat → stan świata | uwaga prowadzącego po fazie 2: wcześniej np. przeterminowana komenda do nieistniejącej strefy dostawała `stale_command` zamiast `unknown_zone` |
| `stale_command` i `tick_in_future` podają `tick` komendy, bieżący krok i próg; próg w konfiguracji (`validation.max_cmd_age_ticks`) | uwaga prowadzącego po fazie 2: przeterminowane komendy odrzucane z progiem w konfiguracji |
| Tryb synchroniczny symulatora (`--sync`, `sync.idle_ms`, `sync.max_ms`): następny krok dopiero po ciszy na `agro/#` | powtarzalność przebiegów z wieloma agentami (łańcuch Sensor → Planner → Safety → Valve), szybka ewaluacja ≥ 3 scenariuszy × 5 seedów, a w fazie 4 — komendy po odpowiedzi LLM nie będą przeterminowane |
| Zakłócenie `device_delay`: stan urządzeń i zbiornika z opóźnieniem 0…`max_ticks` kroków, z oryginalnym `tick` | opóźnienie telemetrii urządzeń z modelu kontekstu fazy 1; włączone w profilu `high` |
| `sim/inject`: nowy typ `phantom_forecast` (fałszywa prognoza opadu na żywo) | uwaga prowadzącego po fazie 2: zakłócenia z fazy 1 mają dać się włączyć także na żywo — fałszywa prognoza była dostępna tylko z konfiguracji |

## 2026-12-11 — wersja 2 kontraktu (faza 2, symulator)

Wszystkie zmiany są **zgodne wstecz** dla agentów: nie zmienia się żaden istniejący
format wiadomości czujników ani komend, dochodzą doprecyzowania i nowe tematy poza `agro/`.

| Zmiana | Powód |
| --- | --- |
| Oznaczenie **[F2]** przy tematach obsługiwanych przez symulator w fazie 2 | wymaganie fazy 2: zakres działający w fazie 2 |
| `agro/actuators/<id>/ack`: `cmd_id` może być `null` | gdy komenda nie jest poprawnym JSON-em lub obiektem, nie da się odczytać `cmd_id`, a symulator i tak musi odpowiedzieć odrzuceniem |
| Lista kodów `reason` dla odrzuceń i wymagane pola komendy (`agent_id`, `tick`, `reason`, `cmd_id` — dokładnie te pola) | walidacja komend po stronie symulatora (ostatnia linia obrony przed błędami LLM w fazie 4); agenci i ewaluacja muszą znać kody |
| Odrzucenie `pump_P1 = true` przy wyczerpanym limicie dobowym (`daily_limit_reached`) | scenariusz S4 „Za mało wody”: limit poboru musi być fizycznym ograniczeniem świata, a nie tylko polityką agentów |
| Odrzucenia `tick_in_future`, `stale_command` (> 4 kroki), `duplicate_cmd_id` | ochrona przed powtórzonymi i spóźnionymi komendami (np. ponowienie po timeoutcie) |
| Doprecyzowanie: kadencja publikacji, kolejność wykonania komend w kroku, podział przepływu między zawory, znaczenie `weather_rain` (suma z ostatniego kroku), opóźnione odczyty z oryginalnym `tick` | powtarzalność przebiegów i jednoznaczna interpretacja danych przez oba warianty MAS |
| `agro/event` w fazie 2 publikuje symulator z pliku scenariusza | panel operatora powstanie później; scenariusz S4 wymaga zdarzenia „oprysk w Z2” |
| Nowe tematy poza `agro/`: `sim/inject`, `sim/inject/ack` | włączanie awarii i zmiana zakłóceń na żywo (demo), bez zmiany kodu |
| Nowe tematy poza `agro/`: `sim/truth/state`, `sim/truth/event` | prawdziwy stan świata na żywo dla wizualizatora i ewaluacji; agenci ich nie subskrybują (log prawdy oddzielony od agentów) |
