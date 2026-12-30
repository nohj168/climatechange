# climatechange

Descarga de NEX-GDDP-CMIP6 v2.0 (NASA) recortado a Perú: 76 x 52 celdas de 0.25°, valores diarios originales, sin remuestreo.

1. Actions → "Descarga NEX Perú" → Run workflow.
2. Prueba primero con `historical` y el modelo `ACCESS-CM2`. Si sale bien, usa `todos` en experimento y en modelo, una variable a la vez.
3. Los NetCDF quedan en Releases, uno por variable (`pr-v2.0`, `tasmax-v2.0`...), con su catálogo y huella SHA-256.

Si el servidor THREDDS de NASA no responde, el año se toma del archivo global de S3 (mismos valores). Si una corrida se corta, vuelve a lanzarla: omite lo ya publicado. `celdas_peru.csv` indica qué celdas tocan Perú.
