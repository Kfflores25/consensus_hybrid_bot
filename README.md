# consensus_hybrid_bot

Bot local de consenso y análisis propio para operaciones de horas a días. **Arranca en SIMULATION, Two Phase, 5.000 USD, Assessment, perfil EIGHTCAP_HYBRID y universo A.** Con los valores de fábrica espera MT5, calendario y datos externos. La simulación conectada consume API real. Para una primera prueba sin credenciales usa `--offline`. Se rechaza combinarlo con `DEMO_MT5` o `LIVE`. La zona de pantalla predeterminada es `America/Tegucigalpa`.

**Estado de validación.** Implementación local probada con datos sintéticos, dobles HTTP y de broker. Quedan pendientes la homologación en el servidor concreto, la verificación de proveedores y costes con credenciales, y una prueba sostenida en tiempo real. No hay evidencia de rentabilidad, auditoría independiente ni certificación de producción. Una orden de demo en una cuenta de reto puede tener consecuencias económicas.

## 1. Arquitectura y supuestos

1. El adaptador de mercado entrega precios Bid/Ask, contratos y velas H4/D1 cerradas. El radar selecciona traders, identifica nuevas aperturas y agrupa cuentas correlacionadas. Cuatro especialistas independientes proponen dirección y puntuación.
2. Python aplica la doble puerta y guarda una señal única por cuenta, modo, símbolo, dirección y vela H4. Revisa cuenta, posiciones, calendario, presupuesto, precio, ATR, lote y margen antes de gastar tokens. Los descartes conservan el motivo en SQLite.
3. DeepSeek recibe datos agregados y titulares separados de las instrucciones. Puede aprobar, reducir o vetar. Python relee el estado, el precio y el contrato, recalcula la orden y registra una reserva antes del envío. Ningún veredicto elimina límites. El proceso conserva los stops y deja de abrir ante una respuesta ambigua.
4. La ejecución usa un libro simulado o transmite órdenes explícitas. El motor compara dos pistas A/B. Telegram y Streamlit consultan los mismos registros. La revisión semanal es informativa.

**Eightcap Challenges prohíbe el copy trading en tiempo real entre usuarios distintos y exige una estrategia independiente.** El perfil de reto solo pondera posicionamiento agregado. Decide la entrada con análisis propio, gestiona SL y TP por ATR y no replica tickets ni cierres. Cuando decae el consenso registra una alerta. Esto no acredita que la firma permita el diseño. **Solicita confirmación escrita de soporte sobre el radar, la automatización y los mercados antes de pagar o arriesgar un reto.** Lee las [Rules and Conditions V2.3 de referencia](https://8capchallenges.com/documents/Eightcap-Challenges-Rules-and-Conditions-V2.3.pdf) y el contrato vigente para tu fecha de compra. Las condiciones, incluidos porcentajes y restricciones, pueden variar. Eightcap [anunció cambios en la distribución de Two Phase](https://www.youtube.com/watch?v=zcZbxV1PSsc).

Comprueba con el proveedor la zona horaria y el corte, los días computables, el saldo inicial, las reglas de distribución y retiro, la lista de instrumentos, las comisiones, el apalancamiento, las condiciones de noticias y el acceso REST de TradeLocker. Confirma que el contrato del broker coincide con el subyacente de cada alias. El programa admite cuentas en USD. Aísla cada cuenta y servidor en un directorio de estado propio. No puede detectar coberturas en otros terminales ni operaciones ejecutadas fuera de su alcance.

## 2. Instalación en Windows x64

Desde PowerShell, abre la carpeta `consensus_hybrid_bot`. Necesitas Python 3.10 o posterior x64 con pip. El entorno comprobado aquí fue Python 3.14 x64. El instalador comprueba arquitectura, crea o reutiliza el entorno virtual, instala versiones directas fijadas y ejecuta pytest sin claves.

```powershell
.\scripts\setup_windows.ps1
.\scripts\run_bot.bat --offline --once
.\scripts\run_dashboard.bat --offline
```

Abre [el panel local](http://127.0.0.1:8501). El botón Actualizar relee la base. Para dejar en marcha la simulación sintética, ejecuta `.\scripts\run_bot.bat --offline` en otra consola. Detén ambos procesos con Ctrl+C. La opción `--once` recorre una sola vez el universo. En una conexión real el radar inicial puede necesitar varios minutos y ciclos. No uses un solo ciclo como prueba de conectividad de todos los proveedores.

**Carpetas protegidas y OneDrive.** El instalador prueba primero `.venv` local. La opción `.\scripts\setup_windows.ps1 -LocalAppData` usa `%LOCALAPPDATA%\consensus_hybrid_bot\.venv`. Los BAT eligen el entorno local si existe y, en su defecto, el alternativo. En Windows, tanto los BAT como Python directo usan por defecto `%LOCALAPPDATA%\consensus_hybrid_bot` para `data/`, `data/backups/` y `logs/`, independientemente del entorno virtual. En Linux se usa `XDG_STATE_HOME` o `~/.local/state`, salvo que se defina `BOT_HOME`. Si operabas con otra ruta, verifica la continuidad del histórico antes de arrancar. No hay migración automática de archivos entre carpetas. Evita sincronizar credenciales y bases WAL. Para forzar un directorio privado en ambas consolas establece `$env:BOT_HOME = "$env:LOCALAPPDATA\consensus_hybrid_bot"`. En este equipo se comprobó la ruta alternativa. Para ejecutar manualmente con un entorno local puedes usar `.\.venv\Scripts\python.exe -m src.main --offline --once` y `.\.venv\Scripts\python.exe -m pytest -q`.

### Configurar credenciales

Crea la copia privada una sola vez. Los BAT reconocen ese archivo automáticamente. Si arrancas con Python directamente define también `BOT_ENV_FILE`. Otra opción en un proyecto privado es `config/.env`. Las variables del proceso tienen prioridad.

```powershell
$env:BOT_HOME = "$env:LOCALAPPDATA\consensus_hybrid_bot"
New-Item -ItemType Directory -Force -Path $env:BOT_HOME | Out-Null
$env:BOT_ENV_FILE = Join-Path $env:BOT_HOME '.env'
if (-not (Test-Path -LiteralPath $env:BOT_ENV_FILE)) {
    Copy-Item -LiteralPath .\config\.env.example -Destination $env:BOT_ENV_FILE
}
notepad.exe $env:BOT_ENV_FILE
```

- Crea una **API key prepago dedicada con saldo bajo** desde la [plataforma DeepSeek](https://platform.deepseek.com/). Guarda solo en `DEEPSEEK_API_KEY`. Revisa la [tarifa oficial](https://api-docs.deepseek.com/quick_start/pricing/) y la [API de búsqueda](https://api-docs.deepseek.com/api/search/). El límite local estima consumo y no controla el saldo del proveedor.
- Configura `TRADINGECONOMICS_KEY` con acceso al calendario global o proporciona el archivo local con cobertura y caducidad documentadas en [MARKETS.md](MARKETS.md). Verifica noticias extraordinarias y energía. Sin calendario vigente se bloquean aperturas y cierres programados.
- En Telegram crea un bot privado con BotFather, guarda `TELEGRAM_BOT_TOKEN`, envía un mensaje al bot y obtén tu identificador numérico mediante la [API oficial getUpdates](https://core.telegram.org/bots/api#getupdates) antes de arrancar el sondeo. Usa un cliente local que no registre la URL con el token. Define `TELEGRAM_ALLOWED_CHAT_IDS` separado por comas. Autoriza solo chats privados bajo tu control. Un grupo autorizaría a sus participantes. Si no configuras token, las notificaciones externas quedan desactivadas. Si lo configuras sin lista, se rechaza el arranque. Con Telegram configurado se bloquean nuevas entradas mientras el canal no confirme conectividad.
- Define un `DASHBOARD_PIN` largo y exclusivo. Sin PIN la escritura del panel está desactivada. Protege el acceso al equipo, la base de datos, las copias y los registros. No expongas el panel por Internet. No guardes secretos en YAML, URLs de RSS, alias, mensajes ni titulares. El bot no necesita claves privadas de wallets.
- Deja vacío `ALLOW_LIVE_TRADING`. Reinicia después de editar variables. No compartas el archivo de entorno.

#### Telegram compartido para avisos

Si otro proceso ya lee los mensajes, deja vacío `TELEGRAM_BOT_TOKEN` y configura solo `TELEGRAM_NOTIFY_ONLY_TOKEN` junto a `TELEGRAM_ALLOWED_CHAT_IDS` en el archivo privado. Los dos tokens son mutuamente excluyentes. En este modo el cliente solo usa `getMe` para comprobar conectividad y `sendMessage` para avisos con prefijo `[Consensus]`. No lee actualizaciones ni modifica el webhook. La conectividad no garantiza que cada aviso llegue al chat. Los comandos de trading, incluidos `/pause` y `/kill`, quedan deshabilitados en ese chat. Para recibir comandos usa un bot independiente.

Con token compartido, usa los botones **Pausar entradas (/pause)** y **Emergencia y cierre en cola (/kill)** de Configuración con PIN. Para consultar el estado, pausar o solicitar el cierre de todas las posiciones propias de SIMULATION también están disponibles estos comandos desde la raíz del proyecto. Ejecuta solo la acción deseada.

```powershell
$env:BOT_ENV_FILE = Join-Path $env:LOCALAPPDATA 'consensus_hybrid_bot\.env'
$pythonBot = Join-Path $env:LOCALAPPDATA 'consensus_hybrid_bot\.venv\Scripts\python.exe'
& $pythonBot -m src.control status
& $pythonBot -m src.control pause
& $pythonBot -m src.control resume
& $pythonBot -m src.control kill
```

La CLI opera sobre SQLite, sin abrir MT5. Un proceso detenido no tramita la cola. El cierre espera una cotización válida, un calendario vigente, el fin de la ventana de noticias y la duración mínima. Para retirar una pausa ordinaria usa `resume` con proceso activo y calendario vigente. Después de una emergencia verifica las posiciones y la cola y usa el panel con PIN. Estos controles solo afectan al bot de trading.

Para mantener el proceso conectado exclusivamente en papel define `$env:BOT_SIMULATION_ONLY='1'` antes de lanzar ambos BAT o cualquier cierre manual desde consola. El perfil de esta sesión deja `weekly_enabled: false` para evitar la revisión semanal de pago. El presupuesto de IA sigue aplicándose a las señales elegibles.

### Calendario económico y autenticación

El perfil conectado usa `calendar_provider: hybrid` con `calendar_file: null`. [biquote](https://api.biquote.io/guides/economic-calendar-api.html) aporta la base mediante `https://api.biquote.io/api/calendar`, en intervalos de hasta siete días para cubrir 24 días. Se consultan US, EU/EA, GB, JP, CA, AU, CH y CN. Solo se admiten horas exactas con marca UTC explícita. Se omiten los marcadores de día y horas tentativas. Una descarga vacía, truncada o sin cobertura suficiente bloquea la actualización. [Condiciones del proveedor](https://api.biquote.io/terms.html).

Se sustituyen los grupos estadounidenses de CPI y empleo por las tablas mensuales de [BLS](https://www.bls.gov/schedule/). Los inventarios semanales se generan con los horarios y excepciones oficiales de [gas](https://ir.eia.gov/ngs/schedule.html) y [crudo](https://www.eia.gov/petroleum/supply/weekly/schedule.php). Se usa America/New_York con horario estacional. Los cambios de formato o fallos bloquean globalmente las aperturas y conservan la última tabla como histórica. Se intenta renovar cada 10 minutos, con vigencia inferior a 15 minutos y limitada por la edad de la respuesta y la cobertura de OPEP.

### OPEP y JMMC en la simulación conectada

El archivo UTF-8 `%LOCALAPPDATA%\consensus_hybrid_bot\opec.json` se lee en cada actualización del motor. La ruta `markets_config.opec_file` puede ser absoluta o relativa a BOT_HOME. El [comunicado ministerial](https://www.opec.org/pr-detail/628-29-november-2026.html) fija el 6 de junio de 2027 sin precisar la hora. La periodicidad de dos meses del JMMC no confirma una fecha concreta. La siguiente copia reproduce el archivo de esta verificación y deja pendiente la cobertura JMMC.

```json
{
  "generated_at": 1798005958,
  "starts": 1798005058,
  "ends": 1812326400,
  "source_url": "https://www.opec.org/pr-detail/628-29-november-2026.html",
  "ministerial_checked": true,
  "jmmc_checked": false,
  "events": [
    {
      "date": "2027-06-06",
      "kind": "Ministerial",
      "timeMode": "full_day",
      "note": "43.ª reunión ministerial OPEP y no OPEP. Sin hora oficial. Bloqueo del día UTC completo. Puede adelantarse."
    }
  ]
}
```

Todos los campos mostrados en la raíz son obligatorios. No se aceptan claves adicionales. Los tiempos Unix se expresan en segundos UTC enteros. `generated_at` registra la revisión real y no puede ser futuro. `starts` y `ends` delimitan el intervalo documentado. Deben abarcar cada evento completo, el margen previo de 15 min y al menos las próximas 24 h. La antigüedad máxima es `calendar_max_age_seconds` (3600 s en este perfil). `source_url` debe apuntar por HTTPS a opec.org o www.opec.org. El operador comprueba el contenido y actualiza el archivo atómicamente. El adaptador comprueba el formato y los plazos.

Ambos indicadores deben ser booleanos y solo se marcan verdaderos si se ha verificado la cobertura de cada categoría. No se debe renovar el sello sin una revisión. Una lista vacía únicamente procede con cobertura confirmada sin reuniones. Las dos formas admitidas en `events` son las siguientes.

| timeMode | Campos exactos y bloqueo |
|---|---|
| full_day | `kind`, `timeMode`, `date` (AAAA-MM-DD), `note` (1 a 500 caracteres). Desde 00:00 UTC inclusive hasta las 00:00 UTC del día siguiente exclusive. |
| exact | `kind`, `timeMode`, `ts` (epoch UTC entero confirmado). Se bloquea desde 15 minutos antes hasta 15 minutos después, incluidos los extremos. |

En ambos casos `kind` admite únicamente `Ministerial` o `JMMC`. Los eventos de OPEP se conservan separados del calendario mundial. Si falta cobertura, el archivo es inválido o caduca, se bloquea energía (WTI, BRENT y NATGAS). Registra cada nuevo símbolo de energía en `markets_config.energy_symbols`. Las ventanas terminan automáticamente si la cobertura sigue vigente. Una pausa, una noticia global o un fallo del calendario común siguen teniendo prioridad.

Los fallos de biquote, BLS o EIA invalidan el calendario global. Si la tabla anual de gas de la EIA procede de una caché de entre 15 minutos y 24 horas, se usa solo como referencia de fechas y se exige además que el [informe semanal de la EIA](https://ir.eia.gov/ngs/ngs.html) tenga menos de 15 minutos de antigüedad HTTP y confirme la próxima publicación. Una discrepancia, falta de confirmación, tabla de 24 horas o más o informe semanal caducado mantiene el bloqueo global.

### Otros proveedores

Para usar el adaptador de Trading Economics selecciona `calendar_provider: tradingeconomics`. Un `calendar_file` completo tiene prioridad sobre ambos proveedores. Nunca se cambia de proveedor automáticamente después de un fallo.

Elige una de estas fuentes en `markets_config` y conserva las fechas en segundos Unix UTC.

1. **Trading Economics**. Deja `calendar_file: null`. Obtén una clave con cobertura del calendario global en el [portal del proveedor](https://developer.tradingeconomics.com/). Guarda el valor íntegro en `TRADINGECONOMICS_KEY`. El cliente usa la [cabecera Authorization](https://docs.tradingeconomics.com/get_started/authentication/) con el valor literal, sin anteponer Bearer. Para verificarlo comprueba que la consulta devuelve JSON con `Country`, `Importance`, `Event` y `Date`, y contrasta las próximas noticias de la tabla `news_events` con el calendario contratado. No imprimas la cabecera. Un 401 o 403 requiere revisar clave y permisos.
2. **Archivo local**. Exporta un calendario de alto impacto desde una fuente autorizada. Transforma las horas originales según su zona, valida y sustituye el archivo UTF-8 de forma atómica. Indica por ejemplo `calendar_file: 'C:/feeds/calendar.json'`. Esta muestra contiene fechas ficticias y debe regenerarse con datos actuales.

```json
{"generated_at":1800000000,"starts":1799913600,"ends":1800432000,
 "events":[{"ts":1800018000,"title":"US CPI","country":"United States"}]}
```

El archivo requiere 15 minutos de historia, al menos 24 horas de cobertura futura y un evento por venir. `calendar_max_age_seconds` admite de 3600 a 86400 segundos y empieza en 3600. Un archivo válido se relee periódicamente. No se extiende su plazo por volver a leerlo. Un error conserva la fecha anterior en `feed_cache` y marca `calendar_status` como obsoleto. Se bloquean entradas y cierres automáticos hasta renovarlo.

`calendar_all_countries: true` mantiene la cobertura global. Al desactivarlo, `calendar_currencies` selecciona países o regiones para publicaciones de importancia 3 de Trading Economics. Los eventos de menor importancia reconocidos por título conservan el filtro preventivo global. Verifica la cobertura exigida por la firma antes de reducirla.

Al faltar la clave y el archivo en modo conectado con `calendar_provider: tradingeconomics`, la siguiente actualización invalida la vigencia incluso si queda una descarga reciente. No uses los calendarios públicos probados como sustituto directo sin comprobar las excepciones de [gas](https://ir.eia.gov/ngs/schedule.html) y [crudo](https://www.eia.gov/petroleum/supply/weekly/schedule.php), la cobertura de la OPEP y los horarios de los organismos emisores.

### Conectar la simulación realista

1. Abre `terminal64.exe` en Windows, inicia sesión en **la cuenta correcta** y comprueba conexión y datos de mercado. Si hay varios terminales fija `broker.mt5_path`. Fija `MT5_LOGIN` al identificador esperado. El adaptador usa la sesión iniciada. Para enviar órdenes habilita Algo Trading y permite la API externa de Python en las opciones de Expert Advisors. No se requiere enviar órdenes para simular.
2. Abre [settings.yaml](config/settings.yaml), [symbols_map.yaml](config/symbols_map.yaml) y los archivos de [mercados](config/markets). Mantén `execution_mode: SIMULATION` y `offline_dev_mode: false`. Revisa el huso del servidor, el huso de pantalla y cada contrato. El valor inicial Europe/Athens es una hipótesis configurable. La consola, los costes y el almacenamiento usan UTC. Telegram y el panel usan `display_timezone`.
3. Ejecuta `.\scripts\run_bot.bat` y en otra consola `.\scripts\run_dashboard.bat`. Comprueba la cuenta autodetectada, el tier sugerido y el origen de datos. Comprueba los datos de la cuenta del proveedor por separado del capital simulado. Si el proveedor falla, revisa el registro y la conectividad. No se activa el proveedor de prueba automáticamente.
4. En Configuración introduce el PIN, selecciona cuenta, perfil, saldo, fase, split, hora, pesos, universos, riesgo y costes. El mapeo editable deriva de `symbols_map.yaml`. La edición se guarda como prioridad por login en SQLite y puede descargarse como YAML. No altera otros logins. Solo se aceptan los cambios confirmados. Se guarda la revisión, se pausan entradas, se reinicia el proceso y se reanuda desde el panel o Telegram. El modo de ejecución activo se muestra en la cabecera. Los ajustes guardados prevalecen sobre los campos equivalentes de YAML. Evita cambiar perfil, balance o alias con posiciones abiertas.
5. Antes de usar TradeLocker configura la cuenta, el entorno y las fichas exactas según [EXECUTION.md](EXECUTION.md). La API debe estar autorizada por Eightcap. Las fichas USD son manuales. Los cierres estimados pueden omitir swaps. El adaptador conserva un límite de solicitudes y las esperas REST pueden retrasar el ciclo.

## 3. Perfiles, límites y salidas

Con feed, `final = α × consenso + (1 − α) × especialista`. Las tres puertas son independientes. Las nuevas entradas requieren al menos tres grupos, apoyo ≥75 % e historial válido. Una fuente conectada vacía no habilita la vía autónoma. El consenso decae durante 30 minutos. El universo B expande el catálogo configurado y filtra por volumen USD disponible, spread y datos válidos. Si el broker solo informa conteos de ticks puede quedar excluido el activo.

| Perfil | α de fábrica | Consenso | Especialista | Final | Sin feed |
|---|---:|---:|---:|---:|---|
| EIGHTCAP_HYBRID | 0,40 | 55 | 60 | 62 | 68 de especialista fuera de cripto |
| PERSONAL_PURE_CONSENSUS | 0,80 | 65 | 35 | 65 | Bloqueado |

El perfil personal requiere `PERSONAL_UNRESTRICTED`. Desactiva los límites contractuales de pérdida, objetivo y distribución. Conserva controles operativos, noticias, tamaño, cobertura, frecuencia y presupuesto. Con `gradual_exit: true` intenta reducir a la mitad al decaer el consenso, como máximo una vez por hora y siempre que el volumen sea válido. La protección normal usa SL y TP propios. No hay cierre automático por copiar a un trader.

| Referencia configurable | One Phase | Two Phase |
|---|---:|---:|
| Pérdida diaria / pausa interna | 4 % / 2,5 % | 5 % / 3,2 % |
| Total estática / pausa interna | 8 % / 6 % | 10 % / 7,5 % |
| Objetivo Assessment / Qualification | 10 % / no aplica | 9 % / 5 % |
| Consistencia / pausa suave | 30 % / 25 % en Payout | 50 % / 40 % en todas |
| Tope de ciclo de retiro | 5 % | 10 % |
| Días Assessment / Qualification / Payout | 5 / — / 7 | 3 / 3 / 5 |

Las tarifas para los seis tamaños, el split y los días son informativos. No hay solicitudes de retiro ni cambio automático de fase. El indicador de días cuenta fechas de apertura según el corte del servidor con duración ≥60 s. La duración mínima de cierre voluntario es 65 s. El bot bloquea noticias ±15 minutos en todas las etapas. Los SL/TP del servidor permanecen activos y pueden ejecutarse en período restringido. Revisa manualmente todo cierre señalado. La continuidad del calendario no garantiza que incluya anuncios inesperados.

**Corte y riesgo.** La protección compara equidad flotante con saldo del corte anterior y balance inicial. Reserva además riesgo hasta los stops abiertos. Si un reto con órdenes transmitidas arranca después de la hora de corte sin saldo verificable, se bloquean entradas. Reconstruye el saldo con el extracto del broker y anótalo en `account.verified_snapshots`, con login entre comillas y fecha local del inicio de la jornada operativa. Por ejemplo, `verified_snapshots: {"123456": {"2026-12-22": 5000.0}}`. Reinicia y revisa la referencia. El ejemplo es ficticio. Una instantánea ya almacenada no se reescribe. En un corte continuo se acepta la misma cifra observada inmediatamente antes y después. Con cierres, depósitos o retiros cercanos al corte contrasta el registro con la firma.

El presupuesto base es 0,5 % del menor entre saldo, equidad y capital inicial del reto. En 5.000 USD son 25 USD. El cálculo incluye distancia de 1,5 ATR al stop, valor de tick, comisión y deslizamiento presupuestado. El TP base es 3 ATR. Se redondea hacia abajo al paso. Solo el lote mínimo puede superar el presupuesto hasta 1,25 veces, 31,25 USD en el ejemplo. Una reducción IA no se redondea hacia arriba para salvar el lote mínimo. El límite de tamaño es el menor entre contrato y configuración. El sistema evita acumular órdenes sobre el mismo instrumento. La matriz distingue FX, cripto, materias primas e índices. EURUSD y USDJPY comparten el USD de FX. BTCUSD y XAUUSD se miden por separado. WTI, Brent y gas se tratan como contratos en USD de materias primas. El riesgo monetario de todos los mercados se reserva conjuntamente.

El bot estima cada minuto el avance diario si se alcanzaran los TP. Al superar en la proyección la pausa interna o el límite contractual, registra los tickets y alerta por Telegram si está conectado. No modifica los TP automáticamente. Esta proyección ignora gaps y posibles cambios de costes. No garantiza detectar todas las correlaciones variables o estrategias ajenas.

## 4. Operación, observabilidad y recuperación

- `/status`, `/account`, `/positions`, `/signals`, `/ab_report`, `/news_lock` y `/ai_cost` consultan estado. `/pause` detiene entradas, `/resume` retira la pausa ordinaria y `/close <position_id>` solo pide cerrar una posición propia que supere las reglas. **`/kill` pausa las entradas y encola el cierre de todas las posiciones propias del login y modo activos**. Conserva los stops. Espera a que haya cotización y calendario vigentes, termine el bloqueo de noticias y se cumplan los 65 segundos o el mínimo configurado. Informa por Telegram, conserva la cola tras reiniciar y requiere liberación local con PIN cuando no queden posiciones propias. Un envío incierto queda reservado sin reintento automático. Verifica y, si procede, cierra manualmente en el terminal.
- **Excepción manual de alto riesgo**. Tras `/kill`, un operador puede omitir noticias, antigüedad de calendario y duración para un solo ID propio. Esto puede incumplir el reto. En Telegram usa `/close ID --force-close CONFIRMAR LOGIN:MODO:ID`. Desde consola, con el proceso detenido, usa `.\scripts\run_bot.bat --force-close ID --confirm-close LOGIN:MODO:ID`. Sustituye todos los marcadores por los valores exactos de la cuenta, modo e identificador. Para la base sintética incluye `--offline`. El comando de consola termina después del intento. Reinicia el proceso normal para conciliar. No evita los permisos del broker ni reenvía solicitudes pendientes.
- `/reset_ai_budget` reinicia el contador operativo sin borrar gasto histórico. No elimina los límites de frecuencia ni un circuito abierto. Los avisos por defecto son 0,50 USD y corte de emergencia 1 USD por día UTC. El cliente incluye caché por firma y contexto, límites de 3 señales/min y 20 señales/h, techos independientes de 12 solicitudes HTTP/min y 80/h, enfriamiento, límites de búsqueda y control de errores. Los domingos UTC genera recomendaciones en Markdown. Lee [AUDITOR.md](AUDITOR.md).
- Las pistas A/B son contrafactuales por oportunidad. Las señales descartadas antes de IA tienen dos registros sin inversión y se excluyen de la expectativa. Un veto puntúa cero en la pista IA. El informe usa pares liquidados para neto, acierto y expectativa por señal. La curva y el drawdown absoluto en USD incluyen valoración flotante desde el muestreo. No representan dos carteras con margen independiente. La latencia, los cambios en el precio y el segundo control también influyen en la diferencia.
- SQLite usa WAL, claves foráneas, espera de cinco segundos y migración idempotente. `data/bot.sqlite` y `data/offline.sqlite` están separadas. El primer barrido diario crea una copia íntegra en `data/backups/<base>/`. Revisa espacio, conserva copias externas cifradas y define retención. Para restaurar, detén bot y panel, conserva el conjunto original con WAL y SHM, restaura una copia en otro directorio limpio, comprueba `PRAGMA integrity_check` y concilia con el broker antes de volver a conectar.
- Los registros diarios rotan en `logs/bot.jsonl`. `audit_log` y `account_config_history` conservan decisiones y cambios. Si hay una orden PENDING sin correspondencia, las nuevas entradas quedan bloqueadas. Consulta [recuperación y conciliación](EXECUTION.md#recuperación). Nunca reenvíes una orden con resultado incierto.
- Las conexiones externas, el mercado y el proceso local pueden fallar. Comprueba directamente la protección en el broker si una alerta indica un fallo. El simulador usa sondeos, aplica por defecto el swap diario simplificado y puede omitir cruces entre lecturas. No reproduce recotizaciones, profundidad, latencia, deslizamiento real, huecos extremos ni el calendario completo de swaps. Con el bot detenido no hay ejecución paper.

### Tolerancias, sesiones y financiación

El perfil local usa `SERVER_WALL` tras medir UTC+2 en Eightcap-Demo. Verifica de nuevo al cambiar de servidor o de horario estacional. Si MT5 devuelve margen cero por redondeo del lote mínimo fraccionario, solo en simulación se vuelve a consultar el margen para un volumen válido de hasta un lote. Se normaliza por volumen y se rechaza el contrato si continúa en cero. Las consultas no transmiten órdenes.

En MT5 mantén `broker.mt5_time_mode: UTC` si la API ya entrega epoch UTC, como [documenta MetaQuotes](https://www.mql5.com/en/docs/python_metatrader5/mt5copyratesfrom_py). Solo usa `SERVER_WALL` si has confirmado hora mural codificada como epoch. Se aplica `server_timezone` a cada instante y se rechazan horas ambiguas o inexistentes. La orden consume el margen de variación restante de `risk.max_move_bps` en puntos del instrumento, hasta `broker.max_deviation_points`. El envío en dos pasos `allow_sltp_fallback` queda apagado porque puede dejar una posición sin protección. Consulta [EXECUTION.md](EXECUTION.md) antes de activarlo.

En simulación se aplica `risk.max_trades`. Al faltar cotización de FX, índices o materias primas durante el descanso semanal de viernes 17 h a domingo 17 h de Nueva York, se conserva el margen, el último PnL y el riesgo hasta el SL con una valoración válida de hasta 72 horas. Se permite evaluar cripto. Un tick ausente fuera del descanso o sin referencia utilizable bloquea entradas. La reapertura puede producir pérdidas superiores a la reserva.

Para activar el calendario opcional usa `risk.paper_triple_swap: true`. El corte que termina el miércoles imputa tres unidades y los que terminan sábado y domingo, cero en FX y CFD no cripto. Cripto conserva un cargo diario. La simulación y las pistas A/B comparten el cálculo. Comprueba el calendario real de cada contrato.

## 5. Validación durante dos a cuatro semanas

- [ ] **Antes de comenzar**. Ejecutar el instalador y las pruebas. Confirmar permisos de la firma, contrato del servidor, horario, fórmulas, símbolos, saldo, comisiones y límites. Reservar una clave con saldo pequeño.
- [ ] **Semana 1**. Mantener SIMULATION con ticks y API conectados. Revisar calidad del radar, fuentes macro, calendario, spreads, cierres por sesión, cuenta, titulares y alertas. Contrastar lotes, margen y swaps con la calculadora del broker en cada clase.
- [ ] **Semana 2**. Probar pausas, corte diario y fin de semana, desconexión, reconexión, noticias, presupuesto, pérdida de red y restauración sobre una copia aislada. Verificar ausencia de órdenes duplicadas y correspondencia entre SQLite y el panel.
- [ ] **Semanas 3 y 4**. Ampliar la muestra si hay pocas señales. Valorar PnL neto, expectativa, drawdown, costes y casos de veto por mercado. Revisar la sensibilidad a deslizamiento y latencia. Registrar incidentes y exigir resolución antes de transmitir.
- [ ] **DEMO_MT5**. Solo con cuenta demo prescindible, confirmación del login y trading algorítmico habilitado. Cambiar el modo deliberadamente, reiniciar, supervisar la primera orden y verificar SL/TP, ticket, cierre e historial. Repetir la validación en demo. Una cuenta demo de reto no es un entorno gratuito de pruebas.
- [ ] **LIVE**. Requiere selección expresa, cuenta compatible y la variable exacta `ALLOW_LIVE_TRADING=I_UNDERSTAND_THE_RISK`. En el panel además exige escribir LIVE. Mantener bloqueado hasta completar validación, revisión técnica y permisos. Elimina la autorización y vuelve a SIMULATION al terminar la sesión supervisada. No hay promoción automática a real.

## 6. Linux y Docker

`docker compose up --build` inicia bot y panel sintéticos en un volumen local compartido. El puerto 8501 se publica solo en loopback. La imagen excluye secretos y no instala MT5 en Linux. Para TradeLocker monta la configuración privada de solo lectura, configura primero SIMULATION y retira `--offline` de ambos comandos. No uses un volumen WAL sobre un sistema de archivos de red. Revisa los permisos del usuario del contenedor. El despliegue Docker requiere verificación independiente en el host destino.

## Mapa del código

| Ruta | Contenido |
|---|---|
| [config](config) y [scripts](scripts) | YAML, plantilla de entorno y arranque |
| [src/main.py](src/main.py) y [src/config.py](src/config.py) | Ciclos, cierre y validación Pydantic |
| [core](src/core) y [storage](src/storage) | Modelos, reloj, logs, migraciones y repositorios |
| [compliance](src/compliance), [risk](src/risk) y [execution](src/execution) | Reglas, sizing, comparador y brokers |
| [consensus](src/consensus), [markets](src/markets) y [news_macro](src/news_macro) | Análisis independiente, fuentes y calendario |
| [auditor](src/auditor) | Cliente, validación, costes y revisión semanal |
| [notifications](src/notifications) y [dashboard](src/dashboard) | Telegram y Streamlit |
| [tests](tests) | Pruebas locales sin conexión |
