# AI Song Detection

Analiza canciones en tu propio equipo para detectar indicios de generación por IA. En macOS y Windows, usa canciones etiquetadas para adaptar el detector integrado, compara ambos modelos con las mismas canciones reservadas para pruebas y decide si quieres activar el modelo candidato.

[Instala la aplicación de escritorio para detectar y entrenar](#instala-la-aplicación-de-escritorio-para-detectar-y-entrenar) · [Prueba la detección desde el código fuente](#prueba-la-detección-desde-el-código-fuente)

[English](README.md) | [简体中文](README.zh-CN.md) | [日本語](README.ja.md) | [Español](README.es.md)

Usa la interfaz web, la API HTTP o la línea de comandos para detectar. La detección y el entrenamiento en la aplicación de escritorio se ejecutan en la CPU del equipo y funcionan sin conexión después de la instalación.

## Capturas de pantalla y resultados de ejemplo

Las siguientes capturas muestran una demostración local con audio sintético. Ambos modelos se evaluaron con los mismos 16 fragmentos reservados para pruebas. En la demostración se asignaron 8 fragmentos a cada etiqueta.

![Página de detección con la puntuación del modelo entrenado y el intervalo analizado de un fragmento sintético](docs/images/detection-result.png)

| En el conjunto de prueba sintético | Modelo integrado | Modelo entrenado localmente |
| --- | ---: | ---: |
| Fragmentos etiquetados como IA detectados | 0/8 (0 %) | 6/8 (75 %) |
| Fragmentos etiquetados como humanos señalados erróneamente como IA | 0/8 (0 %) | 4/8 (50 %) |
| Decisiones inciertas | 0/16 | 2/16 |
| Decisiones correctas sobre todos los fragmentos de prueba | 8/16 (50 %) | 9/16 (56.3 %) |

En esta demostración, el modelo entrenado detectó seis fragmentos más etiquetados como IA y produjo cuatro falsos positivos más. Las cifras solo describen estos fragmentos sintéticos.

![Página de comparación con las métricas de los modelos integrado y entrenado y un aviso sobre el tamaño reducido del conjunto de prueba](docs/images/model-comparison.png)

## Instala la aplicación de escritorio para detectar y entrenar

[Descarga el ZIP del código fuente](https://github.com/liu-xiaoran/AI-Song-Detection/archive/refs/heads/main.zip), descomprímelo y haz doble clic en el instalador correspondiente a tu equipo.

| Plataforma | Primera instalación |
| --- | --- |
| macOS 13 o posterior, Apple Silicon o Intel | `Install.command` |
| Windows 10/11, x64 | `Install.cmd` |

La primera instalación requiere acceso a Internet. El instalador prepara un entorno de ejecución privado y abre la aplicación en el navegador. Para volver a abrirla, usa el acceso **AI Song Detection** del escritorio.

- **Analiza canciones.** Añade uno o más archivos de audio y selecciona **Start queue**. Consulta cada resultado o exporta los informes en JSON o CSV.
- **Entrena y compara.** Selecciona **Train a model** y después **Open dataset folder**. Coloca las canciones etiquetadas como humanas o generadas por IA en carpetas separadas de entrenamiento y prueba. Luego selecciona **Start training**. Revisa la detección de IA, los falsos positivos entre canciones humanas, los casos inciertos y los resultados por canción antes de decidir si quieres usar el modelo candidato. Al completarse el entrenamiento se exportan un modelo ONNX e informes comparativos en JSON y CSV. Puedes restaurar el modelo integrado desde la misma página. [Guía de entrenamiento local](docs/training.md)

Usa el acceso **Stop AI Song Detection** del escritorio para detener el servicio en segundo plano. Si vas a actualizar por primera vez desde una versión anterior con entrenamiento, usa el instalador del código fuente actual. Antes de detener el servicio anterior o ejecutar su programa de actualización, espera a que termine cualquier entrenamiento en curso o cancélalo y espera a que se complete la cancelación. [Instalación, actualizaciones y resolución de problemas](docs/operations.md)

## Prueba la detección desde el código fuente

Usa Python 3.11–3.13 y [uv](https://docs.astral.sh/uv/getting-started/installation/) desde el directorio del proyecto. La primera sincronización requiere acceso a Internet.

```bash
uv sync --frozen
uv run --no-sync python -B scripts/demo_detection.py
```

La demostración genera un archivo WAV sintético de 12 segundos, ejecuta el detector integrado y muestra la evaluación, la puntuación y la suma de comprobación del modelo. Sirve para comprobar que la detección funciona. Para entrenar localmente, usa la aplicación de escritorio.

## Usa la línea de comandos, la API HTTP o Docker

### Línea de comandos

Tras sincronizar el entorno del proyecto, sustituye `song.wav` por un archivo de audio local. Instala FFmpeg y ffprobe para trabajar con formatos que requieran el decodificador externo.

```bash
uv run ai-song-detection detect song.wav --json
```

Para analizar carpetas, exportar informes o usar el script de comandos de la aplicación instalada, consulta la [guía de la línea de comandos](docs/operations.md#command-line-lifecycle-and-development) y los [ejemplos de detección por lotes](docs/operations.md#batch-detection-and-reports).

### API HTTP

Con FFmpeg y ffprobe en el PATH, ejecuta el servicio desde el código fuente en primer plano.

```bash
uv run ai-song-detection serve --host 127.0.0.1 --port 8001
```

En otra terminal, envía un archivo de audio local. En Windows PowerShell, usa `curl.exe`.

```bash
curl -f -F 'file=@song.wav' http://127.0.0.1:8001/api/v1/detect
```

Abre la [documentación interactiva de la API](http://127.0.0.1:8001/docs) en el servicio en ejecución. Pulsa Ctrl+C en la terminal del servidor para detenerlo. Si el puerto 8001 está ocupado, elige un puerto libre y úsalo en ambos comandos y en la URL de la documentación. Consulta el [contrato HTTP](docs/operations.md#http-contract) para conocer las rutas, los límites y los errores.

### Docker

```bash
docker compose up --build
```

Abre [http://127.0.0.1:8000](http://127.0.0.1:8000). La imagen incluye el entorno de ejecución, el decodificador y el modelo integrado. Para construirla se necesita acceso a Internet. La inferencia funciona sin conexión.

## Resultados y límites

El detector devuelve una puntuación de 0 a 1 sin calibrar y asigna una de tres evaluaciones.

- `likely_ai_generated` para puntuaciones superiores a 0.6.
- `likely_human_created` para puntuaciones inferiores a 0.4.
- `uncertain` para puntuaciones entre 0.4 y 0.6, ambos incluidos.

Por defecto, el análisis abarca los primeros 300 segundos. Puedes elegir un punto de inicio y un intervalo de 10–300 segundos. Los informes incluyen el intervalo analizado, la puntuación, la evaluación y la identidad del modelo. Cada carga HTTP admite un archivo de hasta 100 MiB. El audio debe durar al menos 10 segundos, ser mono o estéreo y tener una frecuencia de muestreo de 16–96 kHz. [Formatos admitidos y límites de recursos](docs/operations.md#input-and-resource-limits)

El modelo integrado está orientado a los artefactos de **Suno ≤ 5 y Udio ≤ 1.5**. Evalúa por separado los generadores más recientes y las canciones de producción mixta con audio etiquetado y representativo. Usa el resultado como evaluación preliminar. La autoría, la titularidad de los derechos de autor y el historial de producción requieren documentación de respaldo. [Alcance del producto](docs/product-scope.md)

## Referencia del modelo y coste de ejecución

El aumento de la frecuencia de muestreo mediante convoluciones transpuestas puede dejar picos repetidos en el espectro de frecuencias. El detector resta la línea base espectral local para aislar esos picos en la banda de 1–8 kHz y obtener una huella de 3.585 valores llamada *fakeprint*. Una regresión logística asigna una puntuación a esa huella. El entrenamiento local reutiliza el extractor de características y ajusta los pesos y el sesgo del clasificador integrado. [Una explicación de Fourier de los artefactos de la música generada por IA](https://arxiv.org/abs/2506.19108)

El proyecto original obtuvo una [exactitud del 99.88 % en clasificación binaria](https://github.com/lofcz/ai-music-detector/tree/6ba389e94a179ac90f3eb134b741ef37baa30434#performance) sobre su propio conjunto de 17.866 muestras reservadas para pruebas. La política de decisión de la aplicación, con tres resultados, se describe arriba. Consulta el [plan de evaluación](docs/evaluation.md) para conocer el diseño de conjuntos de datos, la medición del rendimiento y el coste de ejecución en CPU.

## Desarrollo

Usa el entorno del proyecto descrito arriba, con FFmpeg y ffprobe en el PATH, y Node.js 24 para las pruebas de lógica del navegador.

```bash
uv run pytest
uv run ruff check .
node --test tests/browser/connection.test.cjs
```

El inglés es el idioma principal del proyecto. Mantén las credenciales y el audio privado fuera de Git. El modelo integrado, con su atribución, es la excepción deliberada a la regla general de mantener los artefactos de modelos fuera del repositorio.

## Documentación y licencia

- [Entrenamiento local](docs/training.md)
- [Operaciones y contrato de la API](docs/operations.md)
- [Plan de evaluación](docs/evaluation.md)
- [Registro de verificación](docs/verification.md)
- [Avisos de terceros](THIRD_PARTY_NOTICES.md)

El código original del proyecto se distribuye con licencia [Apache 2.0](LICENSE). El modelo integrado y el método de inferencia adaptado de [lofcz/ai-music-detector](https://github.com/lofcz/ai-music-detector) conservan su [aviso MIT](third_party/ai-music-detector/LICENSE). La procedencia del modelo, la revisión fija del proyecto original y la suma de comprobación se incluyen entre los recursos del paquete. Las demás dependencias conservan sus respectivas licencias.
