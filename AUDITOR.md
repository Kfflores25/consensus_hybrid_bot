# Auditoría híbrida con DeepSeek

## Preparación y comprobación

1. Crea una clave **prepago dedicada con saldo bajo** en la [plataforma de DeepSeek](https://platform.deepseek.com/). Guarda solo en el entorno local `DEEPSEEK_API_KEY` o en `config/.env`. Excluye el archivo de copias compartidas y limita sus permisos. No actives registros de depuración del SDK.
2. Revisa la sección `ai` de `config/settings.yaml`. Contrasta modelos y precios con [Models & Pricing](https://api-docs.deepseek.com/quick_start/pricing/). Verifica disponibilidad de [Search API](https://api-docs.deepseek.com/api/search/) y saldo en tu cuenta. La URL solo admite el dominio oficial, con o sin `/v1`. Se deshabilitan redirecciones y proxies de entorno.
3. Ejecuta `python -m pytest -p no:cacheprovider tests/test_deepseek_auditor.py tests/test_auditor_patches.py -q` desde la raíz. Las pruebas interceptan HTTP con `httpx.MockTransport`. No consumen saldo. El desarrollo sin red usa `MockAuditor` y deja explícita la aprobación ficticia. En `SIMULATION` normal se consumen tokens reales.
4. En simulación compara las filas de `ai_requests` y `ai_audits` con el consumo del proveedor y verifica los avisos de Telegram. Ante una diferencia de precio, pausa entradas, revisa la fecha UTC y actualiza tarifas antes de reanudar.

## Qué llega al modelo

El orquestador prepara métricas del mercado y riesgo agregado. Nunca se debe pasar el objeto de cuenta, datos de autenticación, una tabla completa ni identificadores personales. Se rechazan claves sensibles y coincidencias con secretos de entorno. Los titulares y extractos web van como datos JSON externos con los caracteres angulares escapados dentro de `<datos_no_confiables>`. Estos controles reducen el riesgo de instrucciones maliciosas, sin eliminarlo. Trata también los informes, motivos y Markdown como texto no confiable. No habilites HTML arbitrario.

La respuesta de `deepseek-flash` debe ser un único objeto [JSON](https://api-docs.deepseek.com/guides/json_mode/) válido y completo. El SDK tiene reintentos internos desactivados. El límite es 400 tokens o 1500 con [thinking](https://api-docs.deepseek.com/guides/thinking_mode/) en `enabled` y esfuerzo `low`. Cada intento tiene un plazo de 12 segundos por defecto. Una salida inválida, truncada o sin contabilidad de uso veta la entrada. Se recorta `reason` a 240 caracteres y se acota el tamaño de APPROVE entre 0 y 1, REDUCE entre 0 y 0,75 y VETO a 0. El cálculo de lotes y la segunda validación de precio y riesgo corresponden a Python.

En [openai-python 2.30.0](https://github.com/openai/openai-python/blob/v2.30.0/src/openai/_client.py) el constructor de `AsyncOpenAI` puede leer la organización y el proyecto del entorno. Antes del envío se ponen ambos atributos de la instancia a `None` para omitir esas cabeceras. La autenticación usa la clave de DeepSeek.

Se omite la búsqueda si ya hay veto. Para el resto, se pide una consulta ante volatilidad mayor que dos veces la referencia, próximo evento de alto impacto marcado por el calendario o solicitud explícita del modelo. Se usa [Search API directa](https://api-docs.deepseek.com/api/search/) mediante `POST https://api.deepseek.com/v1/tools/search`. La consulta incluye solo símbolo, fecha UTC y términos genéricos de riesgo. Se pasan hasta tres títulos (160 caracteres), resúmenes (320 caracteres de `summary` o `snippet`), fechas y niveles de autoridad. Los resultados pueden ser antiguos o incompletos. El bloqueo de noticias sigue en el motor de cumplimiento.

Una lista `results: []` es válida. La segunda evaluación Flash recibe la lista vacía y debe responder con `needs_web_check=false`, igual que si hubiera coincidencias. Se aplica el veredicto más restrictivo y el multiplicador mínimo. Si la búsqueda falla, falta cuota, el formato resulta incompatible o el modelo vuelve a pedir una búsqueda, se veta.

## Coste y límites

| Ajuste o registro | Interpretación |
|---|---|
| `flash`, `pro` | USD por millón de tokens de entrada sin caché, entrada con caché y salida. Se usa el dato de aciertos comunicado por el proveedor. |
| `peak_utc`, `peak_weekdays` | Horas de inicio incluidas y fin excluido. Lunes vale 0. Se aplican las franjas de la [tarifa publicada](https://api-docs.deepseek.com/quick_start/pricing/). |
| `holidays_utc` | Añade festivos chinos como fechas entre comillas en formato YYYY-MM-DD. Vacío por defecto. Puede sobreestimar el importe en festivos. |
| `search_usd`, `web_per_day` | USD 0,00075 por consulta [facturable](https://api-docs.deepseek.com/guides/search/#billing) y ocho intentos diarios por defecto. Un intento por señal, sin reintento. Las búsquedas vacías, fallidas o con tiempo agotado consumen cuota de intentos y liberan toda la reserva web. Los tokens de Chat se liquidan por separado. |
| `prompt_tokens` | Máximo estimado por mensaje completo. Un byte UTF-8 por token más margen de envoltura es una aproximación conservadora que puede rechazar mensajes que cabrían con el tokenizador real. |
| `ai_requests` | Una fila por intento. Antes de enviar se reserva en nanodólares el máximo estimado. Se corrige al recibir uso. Se conserva la reserva de Chat si falta el uso y toda reserva pendiente si el proceso se interrumpe antes de liquidarla. |
| `per_minute`, `per_hour` | Tres señales distintas por minuto y veinte por hora. Las ventanas móviles parten del primer envío de cada `signal_id`. |
| `http_per_minute`, `http_per_hour` | Doce intentos por minuto y ochenta por hora. Incluye reintentos, búsquedas, segundas evaluaciones y revisiones semanales. |
| `ai_audits` | Resumen por señal y revisión. `raw_json` es una lista JSON de textos de respuesta. Incluye coste acumulado de reintentos, caché local, aciertos del proveedor y latencia. La marca de franja corresponde al inicio. |
| `ai_cache` | Firma de símbolo, dirección, vela H4, consenso en grupos de cinco y zona de precio. El contexto adicional exige coincidencia del modelo, versión, titulares y métricas de riesgo. TTL configurable de una a cuatro horas. |
| `ai_budget`, `ai_circuit` | Una base comparte presupuesto y límites entre cuentas. El día cambia a las 00 UTC. La franja de cada intento se estima al iniciarlo. |

Las comprobaciones de caché se hacen después de verificar las pausas. La caché evita llamadas repetidas durante la espera de 45 minutos por símbolo. Si el último intento termina con un fallo de red o HTTP 5xx, se registra como `transient` y permite volver a evaluar ese símbolo sin esperar. Solo Chat admite hasta dos reintentos con espera exponencial ante estos fallos. El código 429 veta sin reintentar. La novena señal distinta en cinco minutos se bloquea de antemano y abre el circuito durante cinco minutos. Cuatro errores seguidos también lo abren.

La conexión de la aplicación usa `isolation_level=None`. La reserva y la liquidación usan transacciones breves con `BEGIN IMMEDIATE`. Los avisos se registran en `ai_notices` y se envían tras confirmar la transacción. Si el llamador ya abrió una transacción, cada operación usa un punto de guardado. Al revertirla se descartan sus avisos. Si se confirma, la próxima consulta de pausa, reserva o liquidación fuera de esa transacción entrega los avisos.

El aviso de USD 0,50 es informativo. Al alcanzar USD 1,00 o si la siguiente reserva no cabe, se pausan entradas hasta el cambio de día UTC o `/reset_ai_budget`. Este comando concede un presupuesto nuevo para ese día. Conserva el historial, las cuotas de búsqueda y los límites de frecuencia. **El contador local es una estimación**. El proveedor podría facturar por otra franja, cambiar precios o cobrar operaciones de otra instalación. Usa una sola instancia y un saldo prepago limitado. La protección de posiciones abiertas sigue siendo responsabilidad del orquestador.

## Revisión semanal

`weekly` recibe estadísticas agregadas de posiciones, traders y pruebas A/B. Reserva una revisión por semana ISO UTC en `ai_weekly`, incluso si la solicitud falla tras enviarse. Si se bloquea antes de reservar, se permite un intento posterior. Usa `deepseek-v4-pro` y el mismo presupuesto. El límite de salida `weekly_max_tokens` es de 3000 tokens por defecto y también se usa al reservar el coste. El orquestador guarda el Markdown y gestiona Telegram. El informe es informativo y no modifica la configuración.

Las pruebas locales no acreditan la disponibilidad del modelo, el saldo, la calidad de las fuentes o el beneficio de operar. Antes de activar órdenes reales verifica esos puntos y compara el rendimiento neto de las dos pistas A/B en simulación.
