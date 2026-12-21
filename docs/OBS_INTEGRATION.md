# OBS WebSocket · Fase 1

Actualización posterior, 2/12/2026: la fase de [descubrimiento por MAC](DISCOVERY.md) conserva OBS y permite que una captura siga a la misma bombilla cuando se recupera automáticamente su nueva IP. Una sustitución de dispositivo o cambio de dirección sin identidad comprobada no permite reutilizar esa captura. Las notas de validación de esta guía describen la fase inicial de OBS; los resultados actuales están en `VALIDATION.md`.

Implementación en `feature/obs-integration`, desde `main` estable `6e97bc6` (WiZ Controller 2.1). El código fuente previo quedó conservado y publicado en commits de esta rama durante el mantenimiento del 21/12/2026. El ejecutable instalado no se reemplazó; su validación de OBS en una sesión real sigue pendiente.

## Arquitectura inspeccionada y conservada

- `main.py` mantiene la instancia única, el inicio, el almacenamiento y el cierre de los trabajadores.
- `lighting.py` mantiene el protocolo WiZ, las lecturas, los timeouts y la confirmación por dispositivo. No se modifica.
- `runtime.py` mantiene un único hilo asyncio y la exclusión de órdenes por IP. Ahora aloja una tarea cancelable de OBS. La reconfiguración se serializa y espera el cierre de la conexión anterior.
- `ui.py` consume colas desde Tk, conserva las órdenes pendientes y el debounce e incorpora los ajustes opcionales de OBS en Integraciones.
- `desktop.py`, `tray.py`, `hotkeys.py`, `instance.py` y `desktop_actions.py` mantienen la bandeja, los atajos y la instancia única. No se modifican.
- `obs.py` implementa autenticación v5, consulta de estado y eventos. Solo publica `OBSEvent` con una generación; no accede a widgets ni bombillas.
- `obs_automation.py` ejecuta la automatización en Tk a través de los mismos métodos `request`, `apply_scene` y resultados que el control manual.

El cliente sigue el [protocolo oficial de obs-websocket v5](https://github.com/obsproject/obs-websocket/blob/master/docs/generated/protocol.md) y usa el [cliente asyncio de websockets 15.0.1](https://websockets.readthedocs.io/en/15.0.1/reference/asyncio/client.html). La dependencia se importa al abrir la conexión; el control WiZ base funciona sin instalarla.

## Activación y configuración

1. Cuando puedas probar una sesión nueva sin interferir con la aplicación en uso, instalá `requirements-obs.txt` en su entorno. No hace falta instalarlo para usar solamente las luces.
2. Habilitá el servidor WebSocket v5 de OBS desde Herramientas y verificá servidor, puerto y autenticación. Este adaptador usa `ws://` para una PC o LAN de confianza, hostname/IPv4 y puerto configurable. No incluye IPv6, TLS ni obs-websocket v4.
3. Si el servidor requiere contraseña, establecé `WIZ_OBS_PASSWORD` en el entorno que heredará WiZ al iniciarse. El campo **Variable de contraseña** permite elegir otro nombre; se introduce el nombre de la variable, nunca la contraseña. Si el proceso ya estaba abierto cuando cambiaste el entorno, no hereda el nuevo valor automáticamente.
4. En Integraciones, elegí una escena WiZ incorporada o personal, marcá la activación y guardá. El guardado solo cambia el bloque `obs`; no cambia atajos, bandeja, apariencia, inicio con Windows, IP ni escenas. Conexión y cambios de configuración se aplican sin reiniciar esa sesión.
5. Desmarcá la opción y guardá para desconectar. La aplicación no modifica los ajustes de OBS.

Ejemplo público, también incluido en `config.example.json`:

```json
"obs": {
  "enabled": false,
  "host": "127.0.0.1",
  "port": 4455,
  "scene": null,
  "password_env": "WIZ_OBS_PASSWORD"
}
```

Las configuraciones 2.0/2.1 que no tienen `obs` se cargan con la integración desactivada, sin reescribirlas al leerlas. Una configuración inválida sigue protegida por el almacenamiento existente. Renombrar una escena personal actualiza su referencia OBS; para eliminar una escena asociada, primero elegí otra o quitá la asociación en Integraciones.

No se persiste contraseña, desafío ni hash de autenticación. Los errores de conexión publicados en la interfaz y el log son mensajes locales; no incluyen textos arbitrarios del servidor ni tramas. El cliente desactiva el proxy automático para conectarse directamente al servidor configurado.

## Inicio y fin de la transmisión

1. Conecta, recibe `Hello`, envía `Identify` con RPC 1 y suscripción a Outputs (`64`) y espera `Identified`.
2. Consulta `GetStreamStatus` en cada conexión para detectar una transmisión ya activa o una detención ocurrida mientras estuvo desconectado. Si llegan eventos antes de la respuesta inicial, prevalece el último evento de inicio/fin.
3. Solo `StreamStateChanged` con `OBS_WEBSOCKET_OUTPUT_STARTED` inicia la automatización; `STOPPED` la termina. `STARTING`, `STOPPING`, `RECONNECTING` y `RECONNECTED` no inician otro ciclo. Los eventos de grabación se ignoran.
4. Espera que terminen órdenes, selecciones pendientes y sliders. Hace una lectura nueva de ambas luces y guarda los estados reproducibles por canal junto a su IP. No toma estados viejos del dashboard. Una orden manual durante esa captura la invalida y obliga a leer de nuevo después de los ajustes.
5. Solicita la escena asociada usando la cola WiZ existente. Los inicios duplicados y el estado activo obtenido al reconectar no vuelven a aplicar la escena ni reemplazan la captura original.
6. Al confirmar el fin, espera las órdenes en curso y solicita restauración por canal. Un inicio posterior espera esa restauración antes de capturar el siguiente estado.

La escena de inicio de la aplicación y los controles de bandeja/atajos conservan su funcionamiento; si hay operaciones en curso, OBS espera a que terminen. No cambia el polling WiZ de 12 segundos ni agrega polling periódico a OBS.

## Restauración y fallas

- Se conservan encendido, brillo representable (5–100%), RGB con canal blanco nativo o temperatura. Para una luz apagada alcanza con restaurar apagado aunque no informe color o brillo. En ese caso no se garantiza conservar su color interno para un encendido posterior.
- Si una luz no responde, su lectura falla o no informa un ajuste reproducible, se aplica igualmente la escena y se avisa qué canal no tendrá restauración. Los demás se restauran independientemente.
- No se intenta reproducir efectos dinámicos, temporizadores ni modos que el modelo `BulbState` no representa. No se garantiza exactitud física del color ni se reconstruyen estados de otros controladores.
- Si se cambió la IP de un canal, no se aplica la captura del dispositivo anterior al nuevo. Se informa la omisión.
- Los errores de aplicación/restauración usan las confirmaciones y los mensajes normales de WiZ. Una orden fallida no se marca como éxito ni se reintenta indefinidamente.
- Los cambios manuales durante la transmisión funcionan normalmente; al finalizar se solicita el estado capturado antes de transmitir.
- Si cae OBS/WebSocket, no se infiere una detención ni se cambian las luces. Se reintenta con espera exponencial de 1, 2, 4, 8, 16 y hasta 30 segundos. Cada reconexión consulta el estado real.
- Una contraseña ausente/incorrecta, puerto inválido, servidor apagado o protocolo incompatible se informa sin bloquear Tk ni detener las luces. Si falta el paquete opcional se informa y se espera una reactivación después de instalarlo.
- Desactivar/reconfigurar OBS o salir cancela la conexión, cierra el socket y descarta la captura sin restaurar luces. Las órdenes WiZ ya enviadas siguen las reglas de cierre existentes. La captura es volátil; si se cierra WiZ durante una transmisión, no habrá restauración automática posterior de esa captura.
- `--smoke-test` no inicia OBS aunque la configuración lo active. No se ejecutó ese modo durante esta fase para evitar otra ventana/instancia.

La fase se limita a observar inicio/fin: no inicia streams, cambia escenas OBS, controla grabación ni agrega alertas de plataformas.

## Validación automatizada sin hardware

Los tests nuevos usan transportes, servicios y puertos de UI simulados. Cubren protocolo/autenticación, estado inicial, carreras entre respuesta y evento, reconexión, eventos duplicados, restauración independiente, RGBW/temperatura/apagado, lecturas inválidas, cambios de IP, órdenes manuales durante captura, generaciones de configuración, aislamiento del guardado y cancelación/cierre del runtime.

```powershell
$env:WIZ_GUI_TESTS = '0'
$env:WIZ_NATIVE_TESTS = '0'
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m compileall -q main.py wiz_controller tests scripts
.\.venv\Scripts\python.exe -m pip check
git diff --check
```

Las pruebas gráficas y nativas se dejan omitidas durante la sesión activa: no se registran atajos reales, no se abre bandeja ni otra instancia, no se cambia el registro y no se contacta hardware. No se recompila ni reemplaza el ejecutable.

## Pruebas manuales pendientes

Cuando decidas habilitar una sesión de prueba:

1. Revisar visualmente los controles de Integraciones y el guardado con OBS desactivado; verificar dashboard, escenas personales, bandeja y atajos en el entorno real.
2. Conectar con un OBS v5 real: autenticación correcta, contraseña errónea/ausente, puerto incorrecto y dependencia opcional ausente. Confirmar mensajes y que WiZ sigue respondiendo.
3. Conectar con un stream ya activo y verificar una sola activación. Confirmar que grabar sin transmitir no aplica escenas.
4. Empezar y terminar una transmisión; comprobar captura/restauración en RGB, RGBW, blanco y apagado, con una luz inaccesible y con cambios manuales durante el stream.
5. Desconectar/reabrir OBS y la red: comprobar que la pérdida de conexión no restaura, que reconectar activo conserva la captura y que reconectar detenido restaura.
6. Probar inicio/fin rápidos, desactivar/reconfigurar OBS durante una transmisión y cerrar WiZ con conexión activa o reintentando. Confirmar las reglas de descarte y cierre.
7. En una compilación futura y separada con `requirements-obs.txt` instalado, verificar que PyInstaller incluye `websockets` y que se conecta. El ejecutable instalado actual queda intacto.

Estas comprobaciones no se ejecutaron sobre tu OBS ni tus bombillas durante la implementación.
