# EVAL Live — Kimi K3.1 Pro, первые 10 кейсов GoldSet

- Провайдер/модель: **kimi / kimi-k3.1-pro**
- Дата прогона: 2026-11-27
- Ограничение: Tier 0 Moonshot (3 RPM), интервал 21 с; время прогона 6.4 мин
- Кейсов: 10 (пропущено по xfail: 0)

## Метрики

| Метрика | Значение |
|---|---|
| Status accuracy | 90.0% |
| DSL accuracy | 80.0% |
| Fact-check | 100.0% (6/6) |

## По категориям

| Категория | N | Status | DSL |
|---|---|---|---|
| simple | 7 | 100.0% | 85.7% |
| context | 2 | 50.0% | 50.0% |
| edge_case | 1 | 100.0% | 100.0% |
| non_analytical | 0 | 0.0% | 0.0% |

## Расхождения с GoldSet (2)

| Кейс | Категория | Ожидалось | Получено |
|---|---|---|---|
| test_007_counterparty | simple | ok/counterparty_dynamics | counterparty_dynamics |
| test_009_memory_ellipsis | context | clarify | error |
