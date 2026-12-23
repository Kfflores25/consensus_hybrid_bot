# Verificación de los diez parches

**188 aprobadas de 188**. Las 95 pruebas originales no cambiaron. Se añadieron 93 casos, contando cada variante parametrizada. No hubo errores, fallos ni omisiones. Se extrajo cada resultado del XML JUnit de pytest.

## Comprobaciones realizadas

| Comando o comprobación | Resultado |
|---|---|
| `python -m pytest -q -p no:cacheprovider` | 188 aprobadas en 10,70 s |
| `python -m ruff check --no-cache .` | Sin errores |
| `python -m ruff format --check --no-cache .` | 62 archivos conformes |
| `python -m pip check` | Dependencias compatibles |
| Importación nativa | Python 3.14.7 x64, MetaTrader5 5.0.5735, rueda cp314-cp314-win_amd64 |
| Dos arranques BAT sintéticos con un directorio de prueba en LocalAppData | 30 evaluaciones, tres órdenes simuladas confirmadas, cero solicitudes externas del auditor |
| SQLite y rutas | WAL, integridad y claves foráneas correctas. Copia diaria y JSONL fuera de OneDrive |

La verificación usa el entorno Windows de esta instalación. El archivo `src/storage/db.py` ya establece `isolation_level=None`. Los nuevos controles de transacción residen en el auditor. No fue necesario cambiar el instalador. Se usaron dobles para broker y proveedores, sin inicializar una cuenta real ni enviar órdenes, avisos externos o consultas facturables. El coste de Search se comprobó con respuestas simuladas. No se validó la ejecución real en dos pasos, el calendario contractual de swaps, la latencia ni la facturación del proveedor.

## Relación de cambios

| Puntos | Alcance |
|---|---|
| 1, 2, 7 | Hora UTC y modo mural, conciliación por etiqueta, primer SL, puntos básicos y desviación acotada, swaps en USD, indicador de volumen, políticas de llenado y SLTP opcional |
| 3, 10 | Cupo configurable, reserva con última valoración durante el cierre semanal, financiación opcional y pistas A/B |
| 4, 10 | Caché obsoleta visible, validación de calendario, selección de países y bloqueo de combinaciones offline incompatibles |
| 5, 8 | Cuotas separadas, notificaciones tras confirmar, búsquedas vacías, fallos transitorios, cabeceras y límite semanal |
| 6 | Tegucigalpa, rutas privadas predeterminadas y compatibilidad del intérprete |
| 9 | Alertas de proyección de TP, exposición por mercado, cola persistente y cierre manual con confirmación |

### Archivos modificados frente al ZIP inicial

- [AUDITOR.md](AUDITOR.md)
- [EXECUTION.md](EXECUTION.md)
- [MARKETS.md](MARKETS.md)
- [README.md](README.md)
- [VERIFICACION.md](VERIFICACION.md)
- [config/.env.example](config/.env.example)
- [config/settings.yaml](config/settings.yaml)
- [src/auditor/budget.py](src/auditor/budget.py)
- [src/auditor/client.py](src/auditor/client.py)
- [src/auditor/prompts.py](src/auditor/prompts.py)
- [src/auditor/schema.sql](src/auditor/schema.sql)
- [src/compliance/eightcap_guard.py](src/compliance/eightcap_guard.py)
- [src/compliance/presets.py](src/compliance/presets.py)
- [src/config.py](src/config.py)
- [src/dashboard/app.py](src/dashboard/app.py)
- [src/execution/base.py](src/execution/base.py)
- [src/execution/dry_run.py](src/execution/dry_run.py)
- [src/execution/mt5_adapter.py](src/execution/mt5_adapter.py)
- [src/execution/schema.sql](src/execution/schema.sql)
- [src/main.py](src/main.py)
- [src/markets/base.py](src/markets/base.py)
- [src/markets/engine.py](src/markets/engine.py)
- [src/news_macro/calendar_feed.py](src/news_macro/calendar_feed.py)
- [src/notifications/telegram_bot.py](src/notifications/telegram_bot.py)
- [src/risk/guardrails.py](src/risk/guardrails.py)
- [src/risk/shadow.py](src/risk/shadow.py)
- [src/storage/repositories.py](src/storage/repositories.py)

### Archivos nuevos

- [PARCHES.md](PARCHES.md)
- [src/execution/emergency.py](src/execution/emergency.py)
- [src/execution/rollover.py](src/execution/rollover.py)
- [tests/test_mt5_patches.py](tests/test_mt5_patches.py)
- [tests/test_calendar_patches.py](tests/test_calendar_patches.py)
- [tests/test_auditor_patches.py](tests/test_auditor_patches.py)
- [tests/test_runtime_patches.py](tests/test_runtime_patches.py)

## Resultado individual de los 93 casos nuevos

### MT5 y conciliación · 34 aprobadas

| Caso y parámetros | Resultado | Segundos |
|---|---|---:|
| `test_utc_tick_bars_recovery_and_settlement[UTC-7-0]` | Aprobada | 0.006 |
| `test_utc_tick_bars_recovery_and_settlement[SERVER_WALL-1-2]` | Aprobada | 0.005 |
| `test_utc_tick_bars_recovery_and_settlement[SERVER_WALL-7-3]` | Aprobada | 0.006 |
| `test_server_wall_rejects_dst_gap_and_fold[3-30]` | Aprobada | 0.002 |
| `test_server_wall_rejects_dst_gap_and_fold[10-26]` | Aprobada | 0.003 |
| `test_pending_stays_blocked_on_unprotected_partial_or_duplicate[positions0]` | Aprobada | 0.004 |
| `test_pending_stays_blocked_on_unprotected_partial_or_duplicate[positions1]` | Aprobada | 0.004 |
| `test_pending_stays_blocked_on_unprotected_partial_or_duplicate[positions2]` | Aprobada | 0.004 |
| `test_initial_stop_then_tighten_only[-1]` | Aprobada | 0.001 |
| `test_initial_stop_then_tighten_only[1]` | Aprobada | 0.001 |
| `test_remaining_bps_converted_to_whole_points[1.1-500-55]` | Aprobada | 0.003 |
| `test_remaining_bps_converted_to_whole_points[1.1004-500-15]` | Aprobada | 0.003 |
| `test_remaining_bps_converted_to_whole_points[1.10055-500-0]` | Aprobada | 0.003 |
| `test_remaining_bps_converted_to_whole_points[1.1-2-2]` | Aprobada | 0.003 |
| `test_bps_reject_before_send` | Aprobada | 0.002 |
| `test_swap_uses_signed_bid_ask_and_inverse[2]` | Aprobada | 0.002 |
| `test_swap_uses_signed_bid_ask_and_inverse[3]` | Aprobada | 0.002 |
| `test_filling_by_execution_mode[0-0-0]` | Aprobada | 0.002 |
| `test_filling_by_execution_mode[1-0-0]` | Aprobada | 0.006 |
| `test_filling_by_execution_mode[2-1-0]` | Aprobada | 0.002 |
| `test_filling_by_execution_mode[2-2-1]` | Aprobada | 0.002 |
| `test_filling_by_execution_mode[3-0-2]` | Aprobada | 0.003 |
| `test_filling_by_execution_mode[3-2-1]` | Aprobada | 0.002 |
| `test_market_forbids_return` | Aprobada | 0.002 |
| `test_no_blind_resubmission[None-2-True]` | Aprobada | 0.003 |
| `test_no_blind_resubmission[rejection1-2-False]` | Aprobada | 0.003 |
| `test_no_blind_resubmission[rejection2-3-True]` | Aprobada | 0.003 |
| `test_no_blind_resubmission[rejection3-2-True]` | Aprobada | 0.003 |
| `test_no_blind_resubmission[rejection4-2-True]` | Aprobada | 0.004 |
| `test_no_unprotected_deal_if_stops_cannot_be_applied[order_mode-1]` | Aprobada | 0.003 |
| `test_no_unprotected_deal_if_stops_cannot_be_applied[trade_freeze_level-500]` | Aprobada | 0.003 |
| `test_market_rejection_then_protect_by_ticket_and_verify[True]` | Aprobada | 0.003 |
| `test_market_rejection_then_protect_by_ticket_and_verify[False]` | Aprobada | 0.003 |
| `test_uncertain_unprotected_entry_stays_pending_even_on_restart` | Aprobada | 0.006 |

### Calendario y países · 12 aprobadas

| Caso y parámetros | Resultado | Segundos |
|---|---|---:|
| `test_te_country_selection` | Aprobada | 0.002 |
| `test_te_auth_failed_refresh_and_recovery` | Aprobada | 0.010 |
| `test_calendar_atomic_rollback` | Aprobada | 0.025 |
| `test_calendar_age_config[3599]` | Aprobada | 0.001 |
| `test_calendar_age_config[86401]` | Aprobada | 0.001 |
| `test_calendar_max_age_change` | Aprobada | 0.015 |
| `test_local_deadlines_between_refreshes[changes0]` | Aprobada | 0.016 |
| `test_local_deadlines_between_refreshes[changes1]` | Aprobada | 0.015 |
| `test_local_deadlines_between_refreshes[changes2]` | Aprobada | 0.013 |
| `test_reject_invalid_calendar_coverage[changes0]` | Aprobada | 0.020 |
| `test_reject_invalid_calendar_coverage[changes1]` | Aprobada | 0.013 |
| `test_reject_invalid_calendar_coverage[changes2]` | Aprobada | 0.012 |

### DeepSeek y contabilidad · 22 aprobadas

| Caso y parámetros | Resultado | Segundos |
|---|---|---:|
| `test_distinct_signals_allow_search_retries_and_second_pass` | Aprobada | 1.201 |
| `test_burst_counts_eight_signals_with_search` | Aprobada | 0.084 |
| `test_total_http_includes_recheck_and_weekly[http_per_minute]` | Aprobada | 0.019 |
| `test_total_http_includes_recheck_and_weekly[http_per_hour]` | Aprobada | 0.018 |
| `test_transient_failure_allows_next_signal_same_symbol[first-failure0]` | Aprobada | 0.018 |
| `test_transient_failure_allows_next_signal_same_symbol[first-503]` | Aprobada | 0.017 |
| `test_transient_failure_allows_next_signal_same_symbol[search-failure0]` | Aprobada | 0.020 |
| `test_transient_failure_allows_next_signal_same_symbol[search-503]` | Aprobada | 0.019 |
| `test_transient_failure_allows_next_signal_same_symbol[second-failure0]` | Aprobada | 0.023 |
| `test_transient_failure_allows_next_signal_same_symbol[second-503]` | Aprobada | 0.023 |
| `test_empty_is_successful_without_charge_and_final_pass_is_explicit` | Aprobada | 0.015 |
| `test_failed_search_releases_reservation_and_keeps_attempt[403]` | Aprobada | 0.012 |
| `test_failed_search_releases_reservation_and_keeps_attempt[502]` | Aprobada | 0.012 |
| `test_failed_search_releases_reservation_and_keeps_attempt[bad2]` | Aprobada | 0.014 |
| `test_failed_search_releases_reservation_and_keeps_attempt[bad3]` | Aprobada | 0.014 |
| `test_failed_search_releases_reservation_and_keeps_attempt[bad4]` | Aprobada | 0.011 |
| `test_summary_metadata_private_headers_and_official_endpoint` | Aprobada | 0.016 |
| `test_weekly_output_limit[config0-3000]` | Aprobada | 0.010 |
| `test_weekly_output_limit[config1-1600]` | Aprobada | 0.012 |
| `test_callbacks_can_open_transaction_even_on_denied_reservation` | Aprobada | 0.005 |
| `test_outer_transaction_preserves_ownership_and_rolls_back_notices` | Aprobada | 0.005 |
| `test_existing_requests_survive_reopen_and_do_not_extend_window` | Aprobada | 0.043 |

### Simulación, seguridad y entorno · 25 aprobadas

| Caso y parámetros | Resultado | Segundos |
|---|---|---:|
| `test_legacy_open_position_recovers_market_before_swap` | Aprobada | 0.028 |
| `test_paper_configured_capacity` | Aprobada | 0.030 |
| `test_weekend_fx_misses_retain_risk_and_allow_crypto` | Aprobada | 0.031 |
| `test_missing_crypto_stays_fail_closed` | Aprobada | 0.031 |
| `test_wednesday_rollover[EURUSD-forex-3]` | Aprobada | 0.031 |
| `test_wednesday_rollover[WTI-commodities-3]` | Aprobada | 0.033 |
| `test_wednesday_rollover[BTCUSD-crypto-1]` | Aprobada | 0.038 |
| `test_no_weekend_swap_except_crypto[GER40-indices-0]` | Aprobada | 0.035 |
| `test_no_weekend_swap_except_crypto[BTCUSD-crypto-2]` | Aprobada | 0.034 |
| `test_legs_and_cross_market` | Aprobada | 0.030 |
| `test_projected_tp_alert_includes_actual_threshold[TWO_PHASE-ASSESSMENT-5179-50%]` | Aprobada | 0.032 |
| `test_projected_tp_alert_includes_actual_threshold[ONE_PHASE-PAYOUT-5058-30%]` | Aprobada | 0.036 |
| `test_offline_refuses_transmitting_mode[LIVE]` | Aprobada | 0.029 |
| `test_offline_refuses_transmitting_mode[DEMO_MT5]` | Aprobada | 0.029 |
| `test_connected_stale_calendar_blocks_before_ai` | Aprobada | 0.042 |
| `test_settings_and_mt5_wiring` | Aprobada | 0.031 |
| `test_storage_default_outside_project` | Aprobada | 0.082 |
| `test_mt5_native_import` | Aprobada | 0.005 |
| `test_kill_defers_then_closes_after_restart[duration]` | Aprobada | 0.041 |
| `test_kill_defers_then_closes_after_restart[news]` | Aprobada | 0.040 |
| `test_kill_defers_then_closes_after_restart[stale]` | Aprobada | 0.040 |
| `test_override_requires_exact_identity_and_confirmation` | Aprobada | 0.037 |
| `test_ambiguous_kill_is_not_retried` | Aprobada | 0.035 |
| `test_cli_force_close_only_named_position` | Aprobada | 0.222 |
| `test_kill_refreshes_calendar_without_scanning` | Aprobada | 0.095 |
