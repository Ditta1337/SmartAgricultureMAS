# CHANGELOG

Każda zmiana `contracts/api.md` od tagu `faza-1`: data, co i dlaczego.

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
