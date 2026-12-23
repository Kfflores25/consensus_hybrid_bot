# Ejecución y conciliación

Se admiten cuentas en USD. Usa una sola instancia por cuenta y directorio de datos. Si un servidor distinto reutiliza un número de cuenta, asigna otro `BOT_HOME` antes del primer arranque. Las claves de las posiciones incluyen login, modo e identificador. Los ajustes manuales de cuenta corresponden al login.

## Antes del primer arranque

1. Mantén `execution_mode: SIMULATION`. Con `offline_dev_mode: false`, el proveedor debe entregar datos reales incluso al simular. Si no hay conexión, la ejecución queda bloqueada. El modo de desarrollo usa otra base y datos sintéticos.
2. Abre la cuenta correcta en el terminal y coteja moneda, login, apalancamiento, margen y saldo. Revisa `config/symbols_map.yaml`, incluidos sufijos, tipo de contrato y moneda de beneficio. No reasignes símbolos con posiciones abiertas.
3. Fija el balance inicial exacto y la zona IANA del servidor. La sugerencia por proximidad al saldo de MT5 puede ser errónea si ya hay ganancias o pérdidas. Verifica el corte diario y el cambio de horario de verano con el proveedor.
4. Compara el lote mínimo, paso, tamaño y valor del tick, margen por lote, swaps y comisión con las fichas de cada instrumento. Valida una compra y una venta simuladas contra la calculadora del broker. El margen y la pérdida máxima en un salto de precio pueden superar la estimación.
5. Prueba recuperación, reconexión, noticias y pausa. No uses una cuenta de pago sin permiso escrito y pruebas en el entorno correspondiente. Un reto puede tener credenciales de demo y aun así implicar dinero o pérdida de derechos.

## MetaTrader 5

En Windows x64 abre `terminal64.exe` con la cuenta correcta. Usa `broker.adapter: MT5`. Si hay varios terminales, indica `broker.mt5_path` con la ruta absoluta entre comillas simples en YAML. Puedes fijar el login esperado con `MT5_LOGIN` en `config/.env`. El bot se conecta a la sesión iniciada. Si cambia el login o el servidor, bloquea la ejecución. Asigna un `magic_number` exclusivo y consérvalo mientras queden posiciones.

En `DEMO_MT5` se transmiten órdenes al servidor de una cuenta que MT5 clasifica como demo. `LIVE` exige clasificación real y autorización exacta `ALLOW_LIVE_TRADING=I_UNDERSTAND_THE_RISK`. Para transmitir órdenes habilita el trading algorítmico y permite la API externa de Python en el terminal. No cambies esos permisos para la simulación si ya puedes leer los datos. Nunca habilites LIVE para solucionar un problema de conexión.

### Hora y recuperación

El valor predeterminado `broker.mt5_time_mode: UTC` conserva los segundos Unix que [MetaQuotes documenta para la API de Python](https://www.mql5.com/en/docs/python_metatrader5/mt5copyratesfrom_py). Usa `SERVER_WALL` solo si verificaste que el proveedor codifica la hora local del servidor como si fuera UTC. En ese modo se aplica la zona IANA de `server_timezone` en la fecha de cada tick, barra, apertura y cierre. Una hora repetida o inexistente por cambio estacional bloquea esa lectura. Comprueba una cotización reciente frente a un reloj UTC antes de operar. El huso de la pantalla no cambia el almacenamiento.

La apertura provisional usa el reloj UTC del bot. La conciliación la sustituye por la hora UTC del servidor y suma beneficio, comisión, swap y tasas de los [deals de cada posición](https://www.mql5.com/en/docs/python_metatrader5/mt5historydealsget_py). Para recuperar una reserva `PENDING`, se exige una posición propia con etiqueta única, símbolo, dirección, volumen y protección compatibles. Se guarda su identificador en `orders.position_id` y se marca `FILLED`. El ticket para modificar o cerrar puede cambiar.

### Ejecución y protección

La orden lleva SL y TP absolutos, magic y una etiqueta derivada de la señal. Se comprueba con [order_check](https://www.mql5.com/en/docs/python_metatrader5/mt5ordercheck_py) antes de [order_send](https://www.mql5.com/en/docs/python_metatrader5/mt5ordersend_py). El cambio máximo frente al plan es `risk.max_move_bps` (5 puntos básicos equivalen al 0,05 %). La tolerancia restante se redondea hacia abajo a puntos del símbolo y se limita a `broker.max_deviation_points`. El precio final depende del servidor. En ejecución Market se exige FOK o IOC habilitado. En Exchange puede emplearse RETURN cuando faltan ambos, según las [políticas de llenado de MetaQuotes](https://www.mql5.com/en/docs/constants/environment_state/marketinfoconstants).

**La apertura en dos pasos deja un intervalo sin protección.** Mantén `broker.allow_sltp_fallback: false` salvo que hayas comprobado en demo que el servidor exige esa modalidad. Solo en Market, tras [rechazo explícito 10016](https://www.mql5.com/en/docs/constants/errorswarnings/enum_trade_return_codes) sin indicios de ejecución, el bot vuelve a validar exposición, precio, distancias y soporte de SL y TP. Puede enviar una única apertura sin stops y aplicar de inmediato [TRADE_ACTION_SLTP](https://www.mql5.com/en/docs/constants/tradingconstants/enum_trade_request_actions) al ticket identificado. Después consulta la posición. Un fallo de red o del proceso puede dejarla sin protección. Ante un aviso urgente, comprueba el terminal inmediatamente y protege la posición. Las reservas ambiguas bloquean nuevas entradas. El bot no repite la apertura ni elude las reglas de cierre.

### Volumen y swaps

Se usan [symbol_info](https://www.mql5.com/en/docs/python_metatrader5/mt5symbolinfo_py) y [order_calc_margin](https://www.mql5.com/en/docs/python_metatrader5/mt5ordercalcmargin_py) al lote mínimo. La proyección lineal de margen no modela tramos de apalancamiento. El nocional estimado de las barras supone que `real_volume` se expresa en lotes. Verifica esa unidad. Si vale cero, el adaptador conserva cero, avisa en el registro y añade el par símbolo y temporalidad a `missing_real_volume`. Los ticks no representan volumen USD.

El swap en puntos usa el valor del tick. Para los modos 2 y 3 se toma la moneda base o de margen, respectivamente. Se busca el par directo frente al USD y después el inverso, con los alias configurados. Los abonos se convierten al bid directo o al inverso del ask. Los cargos usan el ask directo o el inverso del bid. Si falta una cotización vigente se bloquea el instrumento y se indica el símbolo. El interés anual se aproxima con la cotización actual y año de 360 días.

## TradeLocker

Requiere que Eightcap habilite la API en la cuenta. El adaptador HTTP funciona sin terminal MT5 y facilita una migración a Linux o Docker. Lee la [guía de autenticación y límites](https://public-api.tradelocker.com/docs/getting-started) y las [diferencias entre orden y posición](https://public-api.tradelocker.com/docs/difference-between-orderid-and-positionid). La estructura de las respuestas se basa en el [cliente oficial](https://github.com/TradeLocker/tradelocker-python).

Define `TL_EMAIL`, `TL_PASSWORD`, `TL_SERVER` y `TL_ACCOUNT_ID` en el archivo local de entorno. El último es el identificador de la cuenta, distinto del índice `accNum` que se obtiene automáticamente. `TL_API_KEY` es opcional para el programa de desarrolladores. No copies estos valores al YAML. La sesión JWT y su token de renovación permanecen en memoria.

Este fragmento ilustra el formato para un solo instrumento. **Los números son ficticios**. Sustitúyelos por datos verificados y añade una ficha por símbolo canónico habilitado.

```yaml
execution_mode: SIMULATION
offline_dev_mode: false
broker:
  adapter: TRADELOCKER
  tradelocker_environment: demo
  tradelocker_leverage: 100
  tradelocker_specs:
    EURUSD:
      volume_min: 0.01
      volume_step: 0.01
      volume_max: 10.0
      tick_size: 0.00001
      tick_value: 1.0
      margin_per_lot: 1100.0
      notional_per_lot: 110000.0
      swap_long: -3.0
      swap_short: 1.0
      stop_distance: 0.0001
```

- El apalancamiento, los importes por lote en USD y la distancia mínima en unidades de precio se parametrizan manualmente. Revísalos cuando cambie el contrato o el precio de conversión. La equidad estimada suma el balance y el resultado abierto neto. Coteja los valores con el panel del broker.
- En simulación se puede leer el entorno demo o live. `DEMO_MT5` está reservado para MetaTrader. La transmisión con TradeLocker exige `LIVE`, autorización de entorno y `tradelocker_environment: live`. Valida el acceso y el formato de respuestas en demo antes de cualquier activación.
- Se usan las rutas INFO para datos y TRADE para órdenes. Se limita la frecuencia global a menos de dos peticiones por segundo y se respetan intervalos más restrictivos publicados por ruta. Se reintentan lecturas ante fallos transitorios. Las mutaciones no se reenvían automáticamente. La espera HTTP y la limitación de cuota pueden retrasar otros ciclos.
- Si no viene la hora del tick, se guarda la hora de recepción. No se puede determinar la antigüedad de la cotización de origen en ese caso. La unidad de volumen de las barras REST no se presupone. Los filtros que requieren volumen USD necesitan una fuente válida adicional.
- `TL_ESTIMATED` identifica cierres reconstruidos a partir de precios y lotes ejecutados menos la comisión configurada. Pueden faltar financiación y cargos reales. Usa el extracto del broker para verificar el neto. Si el historial no permite conciliar todo el volumen, se bloquean nuevas entradas.

## Límites de la simulación

Las compras entran al Ask y se valoran al Bid. Las ventas entran al Bid y se valoran al Ask. El deslizamiento adverso se aplica a mercado y a los stops. El TP se liquida a su precio límite sin mejora favorable. La comisión de apertura se descuenta una vez. Cada cambio de fecha operativa añade el swap del volumen abierto. Por defecto se imputa una unidad diaria. Con `risk.paper_triple_swap: true`, el día operativo que termina en miércoles aporta tres unidades y los que terminan sábado o domingo aportan cero, excepto en cripto, que siempre conserva el cargo diario. Se usa el último tipo disponible sin modelar festivos ni cambios históricos de tarifa.

El simulador observa los ticks de cada sondeo. No reconstruye cruces de SL o TP entre lecturas, interrupciones, profundidad de libro, ejecución parcial del servidor, recotizaciones, latencia real ni huecos extremos. Con el bot detenido no hay protección simulada. En cuentas con órdenes transmitidas, verifica siempre los stops directamente en el servidor.

## Recuperación

Tras un corte, la conciliación relaciona posiciones abiertas propias con señales pendientes mediante el comentario MT5 o el `strategyId` de TradeLocker. Una orden pendiente sin correspondencia mantiene el bloqueo. Si el broker respondió de forma ambigua, pausa el sistema y consulta posiciones, historial de órdenes y ejecuciones por identificador, etiqueta, símbolo y hora UTC. Conserva la copia SQLite y el extracto. No borres la reserva ni repitas la orden para desbloquear el sistema. Una etiqueta cambiada por el servidor o un cierre inmediato anterior a la primera confirmación puede requerir conciliación manual.
