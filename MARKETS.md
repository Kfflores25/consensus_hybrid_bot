# Operación del radar y de los especialistas

Las pruebas automatizadas usan datos sintéticos. Antes de usar fuentes externas, verifica contratos, permisos, husos horarios, cobertura por país, costes, accesibilidad desde tu IP y los nombres de contrato de tu servidor. Un HTTP 200 por sí solo no confirma cobertura. Arranca una sola instancia del radar por IP y base de datos.

## Configuración y diagnóstico

1. En `config/settings.yaml`, revisa `markets_config`. Cada perfil contiene su α y sus mínimos. El α guardado por cuenta y mercado tiene prioridad. En `config/markets/*.yaml` la lista B contiene A y un conjunto más amplio de candidatos. El núcleo cruza ese catálogo con los símbolos disponibles del broker. Ambos universos filtran spread y ATR. B también exige nocional diario USD verificado. Cero o volumen desconocido excluye el activo, como puede ocurrir con un CFD que solo reporte ticks. Ajusta el catálogo B y `symbols_map.yaml` juntos.
2. Define el calendario y comprueba su resultado. En el modo conectado, `TRADINGECONOMICS_KEY` en `config/.env` permite usar el [calendario por fechas](https://docs.tradingeconomics.com/economic_calendar/snapshot/). La clave se envía en la [cabecera Authorization](https://docs.tradingeconomics.com/get_started/authentication/). Puedes necesitar una suscripción. Verifica la cobertura y las fechas UTC. Contrasta los eventos con el calendario de tu firma e incluye anuncios extraordinarios. El proveedor puede omitir o cambiar eventos. Para complementar o reemplazar su cobertura usa el archivo consolidado descrito abajo.
3. Comprueba que las URL en `rss_urls` sirvan RSS o Atom con título y fecha con zona. Por defecto se consultan bancos centrales. Añade fuentes de energía, geopolítica y cripto autorizadas para tu estrategia. Cada 20 minutos se actualizan titulares. La auditoría recibe hasta seis coincidencias de las últimas 24 horas. Los textos se tratan como datos externos no confiables. Un fallo al actualizar aborta el ciclo de entradas.
4. Revisa en SQLite el estado del calendario y los descartes con estas consultas de solo lectura.

```sql
SELECT source,datetime(ts,'unixepoch') AS utc FROM feed_cache;
SELECT datetime(ts,'unixepoch') AS intento_utc,payload FROM feed_cache WHERE source='calendar_status';
SELECT datetime(ts,'unixepoch') AS utc,country,title FROM news_events ORDER BY ts;
SELECT source, count(*) AS traders, count(DISTINCT cluster_id) AS grupos
FROM traders WHERE active=1 GROUP BY source;
SELECT datetime(ts,'unixepoch') AS utc,market,symbol,reason,clusters,
       consensus_score,specialist_score,score_final
FROM market_signals ORDER BY rowid DESC LIMIT 40;
```

## Selección de países y vigencia del calendario

En Trading Economics, `markets_config.calendar_all_countries: true` conserva los eventos de importancia 3 de todos los países. Para limitarlos, configura `calendar_all_countries: false` y revisa `calendar_currencies`. La lista inicial es `[USD, EUR, GBP, JPY, CAD, AUD, CHF, CNY, Global]`. El filtro reconoce códigos de divisa, nombres de países y alias en inglés. Por ejemplo, `USD` incluye `United States` y `US`, `EUR` incluye `Euro Area` y Alemania, y `Global` incluye `World` y `OPEC`. Para otros países puedes usar el nombre exacto que devuelva el proveedor. En importancia 1 o 2 se mantienen las excepciones por título de crudo, OPEP, CPI, nóminas, FOMC y decisiones de tipos en cualquier país. El filtro no modifica el JSON local.

El bot vuelve a comprobar el calendario a los diez minutos, o antes si agota su vigencia. La fila `calendar` registra la generación del archivo o la descarga válida. La fila `calendar_status` registra el último intento. El campo `valid_until` indica el último segundo Unix válido. A los quince minutos sin verificar, o al alcanzar el último evento futuro en modo conectado, el calendario caduca. Si falla la actualización se propaga el error y se marca `stale: true` de inmediato. Los eventos y la fecha anterior se conservan para diagnóstico. Las entradas quedan bloqueadas hasta una renovación válida.

## Calendario JSON local

Configura `markets_config.calendar_file` con la ruta del archivo UTF-8 que tu proveedor sustituye de forma atómica. Solo debe contener eventos de alto impacto, con títulos legibles y segundos Unix UTC enteros. Este ejemplo muestra el esquema. Sustituye todas las fechas y eventos por valores vigentes.

```json
{"generated_at":1800000000,"starts":1799913600,"ends":1800432000,
 "events":[{"ts":1800018000,"title":"US CPI","country":"United States"}]}
```

Se exigen como mínimo 15 minutos de historia, 24 horas de cobertura futura y un evento futuro. Todos los eventos deben estar entre `starts` y `ends`. La antigüedad máxima desde `generated_at` se configura con `markets_config.calendar_max_age_seconds`, de 3600 a 86400 segundos, con 3600 por defecto. La fecha de generación no puede ser futura. Renueva el archivo antes de perder cobertura o agotar esa antigüedad. Ambos límites se aplican incluso entre comprobaciones y releer el mismo archivo no reinicia su edad. El bloqueo horario de aperturas y cierres programados corresponde a cumplimiento. El motor usa además la proximidad de noticias como factor de puntuación.

## Entradas de traders externos

En `forex.yaml`, `indices.yaml` o `commodities.yaml`, configura por ejemplo `external_feed: 'C:/feeds/forex.json'`. Mantén el archivo privado y reemplázalo atómicamente. Cada mercado necesita su propio archivo. Usa un proceso de confianza para transformar cualquier webhook autorizado en este formato. El bot no expone un servidor HTTP. Incluye la ventana completa de entradas y renueva la marca de generación cada cinco minutos como máximo.

```json
{"generated_at":1800000000,"entries":[
  {"id":"fx-101","trader":"A","symbol":"EURUSD","direction":1,
   "price":1.105,"notional":72000,"capital":80000,"quality":0.91,"ts":1799999970}
]}
```

Cada entrada debe representar una apertura nueva. Usa identificadores únicos permanentes por archivo, capital y nocional en USD, calidad entre 0.2 y 1, dirección 1 o -1 y símbolo canónico. El ejemplo con un solo voto resulta insuficiente para operar. Un archivo activo sin consenso bloquea la señal. Un archivo ausente, inválido o antiguo aborta la actualización. Solo `external_feed: null` permite la vía autónoma en el perfil híbrido para estos tres mercados. El perfil personal siempre exige consenso.

## Lectura de las señales y limitaciones

- **Crypto.** El [leaderboard](https://stats-data.hyperliquid.xyz/Mainnet/leaderboard) se guarda 24 horas tras una descarga válida. Se seleccionan entre 25 y 40 cuentas con resultados positivos en semana, mes excluida la semana y resto del histórico. La calidad penaliza la caída desde el máximo de capital observado localmente y el apalancamiento nocional superior a 3. Retiros y depósitos afectan al cálculo. El ranking puede tener sesgo de supervivencia. El formato público del listado puede cambiar.
- **Carga de red.** Las [posiciones, el interés abierto y la financiación](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/perpetuals) y las [ejecuciones](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint) se obtienen en segundo plano. El radar reserva hasta 120 unidades por consulta de ejecuciones y un máximo local de 1.080 por 61 segundos según los [límites publicados](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits). El contador es por proceso y se reinicia al arrancar. La primera lectura puede tardar varios minutos. El modo de un solo ciclo puede terminar antes de que esté lista. La instantánea caduca a los ocho minutos de completarse. El muestreo no es simultáneo. El límite de 2.000 ejecuciones por trader puede truncar el historial disponible.
- **Votos.** Se cuentan aperturas desde posición cero. Las ampliaciones y los cierres quedan fuera. Con órdenes fraccionadas se puede subestimar la convicción. Las coincidencias recurrentes en 14 días se agrupan transitivamente. Cada grupo aporta por sentido su mayor producto de calidad, nocional sobre capital limitado a uno y frescura lineal. El puntaje es 100 veces la suma dividida por el mínimo de grupos, con tope de 100. Se exigen tanto proporción ponderada como proporción de grupos. La dispersión se expresa en puntos básicos. La histéresis de seguimiento admite hasta 12 puntos menos, 0.12 menos de proporción y un grupo menos. Los umbrales completos rigen cada entrada.
- **Macro.** Se usa el saldo no comercial relativo de [COT Legacy Futures Only](https://publicreporting.cftc.gov/Commitments-of-Traders/Legacy-Futures-Only/6dca-aqww) con caché semanal. Verifica los códigos de futuros en `src/news_macro/macro.py` frente a tus CFD. La falta de un contrato impide señales de ese activo. El dólar se aproxima mediante el cambio de cinco observaciones del [índice amplio DTWEXBGS](https://fred.stlouisfed.org/series/DTWEXBGS), junto al cambio del [rendimiento estadounidense DGS10](https://fred.stlouisfed.org/series/DGS10). Son series diarias con posible retraso de publicación.
- **Técnica.** Los cuatro especialistas usan EMA 12/34 en H4 y D1, ATR simple de 14 velas H4, rango actual frente a los 34 anteriores y momentum de seis velas. Forex requiere ruptura o retroceso y respeta sesiones locales con cambio horario. Índices agrupa conservadoramente los tres estadounidenses y usa horarios ordinarios. Festivos y sesiones acortadas requieren verificación del calendario del broker. Metales y energía ponderan de forma diferente dólar, tipos, eventos e indicios de riesgo geopolítico. Los pesos son heurísticos sin validación de rentabilidad.
