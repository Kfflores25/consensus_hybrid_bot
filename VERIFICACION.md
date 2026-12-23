# Registro de verificación local

**Verificación de los parches**. Pasaron 188 casos, incluidos los 95 originales. Consulta [el informe de las 93 pruebas nuevas y los archivos modificados](PARCHES.md).

## Verificación histórica de la versión inicial

En Windows x64 con Python 3.14.7 se ejecutó el instalador de PowerShell con la ruta alternativa de LocalAppData. La comprobación final incluyó lo siguiente.

| Comprobación | Resultado observado |
|---|---|
| pytest sin claves ni red | 95 pruebas superadas |
| Ruff | 56 archivos Python con formato válido y análisis sin errores |
| pip check | Sin conflictos de dependencias instaladas |
| Análisis de sintaxis para 3.10 | Correcto. El intérprete usado para los tests fue 3.14 |
| Dos arranques de run_bot.bat con --offline --once sobre la misma base inicialmente vacía | 30 evaluaciones, 10 señales únicas, 4 aperturas simuladas y 20 registros A/B. Sin solicitudes externas al auditor |
| SQLite | integrity_check correcto, sin infracciones de claves foráneas y una copia diaria |
| Streamlit AppTest | Pestañas, PIN, confirmación, persistencia de cambios y pausa hasta reinicio |
| Docker Compose | Se leyó el YAML de ambos servicios. Sin motor Docker disponible para construir la imagen |

Las cantidades anteriores son una observación de un ciclo sintético y su repetición. Las sesiones de mercado, la hora, la configuración y el estado previo cambian el número de señales. No uses estas cifras para estimar beneficios.

## Alcance pendiente

No se autenticó ninguna cuenta, no se enviaron órdenes ni mensajes externos, ni se consumió saldo de IA. Las pruebas HTTP son simuladas. Faltan la prueba conectada de datos y calendario, la conciliación con extractos, la calibración de contratos y la prueba continua de dos a cuatro semanas. Una revisión local con pytest no sustituye una auditoría de producción o el permiso escrito de Eightcap.
