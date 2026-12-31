# Agente de prospección con Browser Use

Panel web móvil para ejecutar Browser Use Open Source en un Chromium **local al Codespace**, no en Browser Use Cloud.

## Qué hace

- Recibe una consulta comercial desde el navegador del celular.
- Ejecuta Browser Use 1.0.12 con Chromium headless dentro de GitHub Codespaces.
- Usa Google Gemini mediante Google AI Studio.
- Devuelve hasta 100 prospectos por búsqueda, en lotes, con fuentes, datos comerciales públicos y oportunidades observadas.
- Guarda resultados en SQLite y permite exportarlos a CSV.

No envía mensajes, no inicia sesión en redes, no accede a grupos privados ni intenta evadir CAPTCHA, bloqueos o controles de acceso.

## Costos y límites

- GitHub Free personal incluye 120 core-hours y 15 GB-month por ciclo. En una máquina de 2 cores son 60 horas de reloj. Al agotar la cuota, Codespaces se bloquea si no hay método de pago.
- Google AI Studio ofrece una cuota gratuita según modelo, región y límites vigentes; no es ilimitada.
- Browser Use Open Source es MIT. El código fuerza `Browser("chromium")` para no iniciar el navegador Cloud.
- Codespaces no es un servidor permanente: puede detenerse por inactividad.

## Puesta en marcha desde Android

1. Abrí `naws-argentina/Agentes-ia` en GitHub.
2. Tocá **Code → Codespaces → Create codespace on main**.
3. Esperá la preparación inicial; instala dependencias y Chromium.
4. En GitHub: **Settings → Secrets and variables → Codespaces**. Creá:
   - `GOOGLE_API_KEY`: clave de https://aistudio.google.com/apikey
   - `APP_PASSWORD`: contraseña larga elegida por vos.
5. Si agregaste secretos después de crear el Codespace, detenelo y volvé a iniciarlo.
6. Al iniciar el Codespace, el script `browser-agent/start.sh` comprueba si el puerto 8000 ya está activo, inicia Uvicorn si hace falta y espera a que el puerto responda. En **Ports**, abrí el puerto 8000 y confirmá visibilidad **Private**.
7. Si aparece `HTTP 404`, primero verificá que el Codespace esté en ejecución. Los enlaces `*.app.github.dev` pueden cambiar al recrear el Codespace: copiá la URL actual desde **Ports** en lugar de reutilizar un enlace viejo.
8. Si el servidor no inicia, revisá `/tmp/browser-agent.log` en la terminal.
9. Autenticación del panel: usuario `admin`; contraseña: el valor de `APP_PASSWORD`.

Si el panel no aparece, en la terminal ejecutá:

```bash
cd browser-agent
python -m uvicorn app:app --host 0.0.0.0 --port 8000
```

## Primera prueba

```
Buscá hasta 5 consultorios odontológicos en Morón, Buenos Aires.
Priorizá negocios sin sitio web o con presencia digital incompleta.
Usá solo páginas públicas y devolvé la URL de la fuente de cada dato.
```

Revisá los resultados y las fuentes antes de contactar negocios.

## Límites técnicos

- Cada lote del agente tiene un máximo de 16 pasos y 5 minutos.
- Los trabajos activos se guardan en SQLite; al reiniciar, los trabajos que quedaron `queued` o `running` se reanudan.
- Los prospectos quedan asociados a la búsqueda que los encontró; el panel muestra por defecto los resultados de la búsqueda más reciente.
- Cuando la consulta pide CABA, el servidor descarta resultados cuyo campo de localidad no identifica CABA o uno de sus barrios. Aun así, revisá la fuente y dirección antes de contactar.
- Los prospectos ya guardados en SQLite permanecen mientras se conserve el Codespace.
- Algunos sitios sociales requieren login o bloquean automatizaciones; el agente debe omitirlos.
- Google puede cambiar cuotas y modelos gratuitos. Revisá el panel de AI Studio.
- Los resultados requieren revisión humana; el agente no garantiza que cada dato esté actualizado.

## Seguridad

- No guardes claves API ni contraseñas en el repositorio.
- Mantené el puerto 8000 como **Private**.
- No compartas el enlace del panel ni la contraseña.
- La clave Gemini se usa en el servidor, no en el navegador.
- Solo se recopila información comercial pública. No hay envío automático de mensajes.
