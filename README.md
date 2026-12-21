# WiZ Controller 2.1 · Desktop Gaming Edition

Aplicación Windows para controlar dos bombillas WiZ por red local desde un dashboard oscuro, la bandeja del sistema o atajos globales. Desarrollada con Python 3.13, CustomTkinter y pywizlight, sin nube, cuentas ni bases de datos.

![Dashboard de WiZ Controller 2.1](docs/dashboard.png)

La captura usa IP ficticias. **La versión 2.1 fue validada manualmente en Windows:** ambas bombillas conectan y responden; encendido, apagado, brillo, colores y escenas funcionan; el ejecutable abre correctamente y los atajos globales fueron probados. El usuario confirmó estabilidad de la interfaz y del control de iluminación. Las pruebas en juegos específicos, después de iniciar sesión y en otros equipos no forman parte de esa confirmación.

## Funcionalidades

- Encendido, apagado, brillo y color globales o independientes por bombilla; nombres editables y estado confirmado por lectura.
- Gaming, Streaming, Relax, Estudio y Noche; creación, edición y eliminación de escenas personales por canal.
- Bandeja real: abrir, encender/apagar ambas luces, aplicar Gaming/Streaming/Relax y salir completamente.
- Atajos globales configurables mediante `RegisterHotKey`, sin hooks, historial de teclado ni permisos de administrador.
- Una sola instancia por sesión de Windows: abrir otra vez restaura el panel existente.
- Preferencias, escenas y logs persistentes en `%LOCALAPPDATA%\WiZController`, con migración conservadora desde 2.0.
- Ejecutable sin consola generado mediante PyInstaller, con ícono propio y recursos incluidos.
- Red asíncrona, timeout, debounce, reconexión y una operación pendiente por canal. No se aumenta el polling periódico de 12 segundos.
- Integración opcional con OBS WebSocket v5 (Fase 1): escena WiZ al transmitir y restauración del estado previo disponible. Desactivada por defecto.
- Búsqueda automática WiZ por Ethernet/WiFi, identificación por MAC, recuperación de cambios de IP y diagnóstico copiable desde Settings.

## Requisitos

Windows 10/11 y dos bombillas WiZ con control local habilitado. PC y bombillas deben poder comunicarse por UDP 38899 en la LAN. Un mesh, WiFi de invitados, VLAN o aislamiento de clientes puede impedirlo aunque el celular controle las luces. Los blancos cálido y neutro requieren temperatura ajustable. El descubrimiento identifica las IP automáticamente; la entrada manual sigue disponible.

Para ejecutar el código o compilar: Python 3.13 de 64 bits con Tcl/Tk y acceso a Internet para instalar dependencias. El paquete generado incluye Python y funciona sin instalarlo en el equipo destino. La iluminación solo necesita la LAN.

## Instalar y ejecutar desde Python

En PowerShell:

```powershell
git clone https://github.com/fedechiesa/wiz-controller.git
cd wiz-controller
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

Si ya tenés `.venv`, reutilizalo e instalá las dependencias actualizadas. Para abrir sin consola:

```powershell
.\.venv\Scripts\pythonw.exe main.py
```

Al abrir, se buscan las bombillas automáticamente. En una instalación nueva con hasta dos dispositivos encontrados se vinculan los canales iniciales; si usás una configuración vieja sin MAC y las IP ya cambiaron, elegí una vez **Usar como Luz 1/Luz 2** en **Settings → Descubrimiento y diagnóstico de red**. Se conservan nombres, escenas y asociaciones. Después la MAC permite recuperar nuevas direcciones sin volver a escribirlas. Los valores públicos `192.0.2.10` y `192.0.2.11` son ficticios. La migración conservadora desde 2.0 continúa disponible.

Dependencias directas: `pywizlight==0.6.6`, `customtkinter==5.2.2`, `pystray==0.19.5` y `Pillow==13.0.0`. PyInstaller se instala únicamente para compilar, desde `requirements-build.txt`.

## Descubrimiento, reconexión y diagnóstico

**Buscar bombillas** inicia una búsqueda manual; **Reconectar** también busca direcciones actuales. Settings muestra resultados, IP y MAC, permite elegir una interfaz y copiar el diagnóstico. La selección de interfaz es para la sesión actual. Las IP manuales se editan en los campos existentes; una bombilla ya vinculada sigue verificándose por MAC antes de enviarle ajustes.

Se enumeran interfaces con la API nativa de Windows, se prioriza Ethernet/WiFi y se conserva un fallback para interfaces virtuales. Cada socket se enlaza a su IP local. Se consulta `getPilot`/`getSystemConfig` por broadcast y, si faltan dispositivos, por unicast en la subred. La búsqueda solo lee; no registra clientes, modifica luces ni cambia firewall/router. Sus límites predeterminados son 12 consultas unicast concurrentes, 60 datagramas/s, dos intentos, 512 hosts por subred y 45 segundos totales.

La lectura WiZ periódica sigue siendo cada 12 segundos. Se revisan interfaces cada 30 segundos y se recuperan fallas con búsquedas espaciadas entre 60 y 300 segundos; un cambio detectado de red inicia una nueva búsqueda. La falta de respuesta UDP no se presenta como prueba de bloqueo del router o firewall.

Diagnóstico independiente, sin abrir otra instancia ni cambiar iluminación/configuración:

```powershell
.\.venv\Scripts\python.exe -m wiz_controller.discovery_cli
# Opcional: forzar una IPv4/prefijo realmente asignada a tu PC:
.\.venv\Scripts\python.exe -m wiz_controller.discovery_cli --interface 192.0.2.20/24
```

La IP del segundo ejemplo es ficticia: reemplazala por la de tu interfaz. `--output build/network-diagnostics/reporte.json` guarda un informe privado con IP y MAC; no lo publiques sin revisar. [Auditoría, arquitectura, límites y validación real](docs/DISCOVERY.md).

## Integración opcional con OBS · Fase 1

Esta rama prepara OBS sobre la base estable 2.1. El ejecutable instalado no se actualiza automáticamente. La confirmación manual de 2.1 anterior no valida todavía esta integración.

Para preparar una ejecución futura, instalá la dependencia opcional en el entorno que vayas a usar:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-obs.txt
```

En OBS, habilitá el servidor WebSocket v5 desde **Herramientas → Ajustes del servidor WebSocket** y consultá el puerto y la contraseña. WiZ usa inicialmente `127.0.0.1:4455`. Si OBS requiere autenticación, la contraseña debe estar en la variable de entorno `WIZ_OBS_PASSWORD` heredada por el proceso de WiZ; no se guarda en `config.json`. No publiques esa variable ni la escribas en los ejemplos del repositorio.

En una sesión futura de esta versión, abrí **Integraciones**, elegí servidor, puerto y **escena WiZ al transmitir**, marcá **Activar integración con OBS** y guardá. La activación en una sesión abierta no requiere reiniciarla. Para comenzar a usar el código nuevo, esperá a poder cerrar voluntariamente la versión anterior; evitá abrir otra instancia mientras está en uso.

La conexión se autentica, consulta `GetStreamStatus` y escucha `StreamStateChanged` según el [protocolo oficial de obs-websocket v5](https://github.com/obsproject/obs-websocket/blob/master/docs/generated/protocol.md). WiZ no inicia ni detiene transmisiones ni modifica OBS. Si ya hay una transmisión al conectar, aplica la automatización una vez.

Antes de aplicar la escena, espera los ajustes pendientes y consulta ambas luces. Al finalizar restaura los canales con estado reproducible y la misma IP. Una caída del WebSocket conserva la captura y espera la confirmación del estado al reconectar. Desactivar/reconfigurar OBS o salir descarta la captura sin enviar órdenes de restauración. La captura solo vive en memoria; no sobrevive a un cierre. Los cambios manuales de luz durante la transmisión se reemplazan por el estado previo al finalizar.

[Arquitectura, límites, credenciales y pruebas manuales pendientes](docs/OBS_INTEGRATION.md).

## Uso diario y atajos

La bandeja está habilitada inicialmente. Con **La X minimiza a la bandeja** activado, la X oculta la ventana únicamente cuando el ícono está listo. **Salir completamente**, en el panel o el menú de bandeja, siempre termina la aplicación; no envía apagado a las luces. El botón de minimizar estándar sigue usando la barra de tareas.

Los atajos vienen desactivados para evitar conflictos con tu setup. Activá **Atajos globales de Windows** en Settings, editá las combinaciones si querés y guardá:

| Acción | Combinación inicial |
| --- | --- |
| Gaming | Ctrl + Alt + F9 |
| Streaming | Ctrl + Alt + F10 |
| Relax | Ctrl + Alt + F11 |
| Alternar ambas luces | Ctrl + Alt + F8 |

F12 no se usa porque está reservada por Windows para depuración. Se aceptan Ctrl/Alt/Shift más A–Z, 0–9 o F1–F11, con al menos Ctrl o Alt. Las combinaciones repetidas se rechazan; un conflicto con otro programa se informa sin deshabilitar los otros atajos. Se usa `MOD_NOREPEAT` para evitar repetición al mantener una tecla. [Documentación de RegisterHotKey](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-registerhotkey).

Alternar consulta primero ambas luces: si alguna está encendida, apaga las dos; si ambas están apagadas, las enciende. Si una no responde, no adivina su estado. Acciones repetidas durante una operación se descartan o conservan como una única selección pendiente; una orden explícita cancela un alternado pendiente.

Los juegos en pantalla completa exclusiva, con anticheat, a un nivel de privilegios mayor o que reserven la misma combinación pueden impedir su funcionamiento. No se instalan hooks ni se eleva la aplicación para eludir esas restricciones. Probá los atajos en tus juegos antes de depender de ellos.

[Guía de uso diario, inicio con Windows y recuperación de la bandeja](docs/DAILY_USE.md).

## Generar y ejecutar WiZController.exe

En Windows, desde el proyecto:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build.ps1
.\dist\WiZController\WiZController.exe
```

El resultado es **`dist\WiZController\WiZController.exe`**, sin consola y con ícono propio. Distribuí **toda la carpeta `dist\WiZController`**, incluido `_internal`; el `.exe` no es un archivo autónomo. Esta estrategia evita la extracción temporal de un paquete de archivo único y favorece un inicio predecible de Tk y la bandeja. No se publican binarios automáticamente.

El build usa versiones fijadas y recursos explícitos. No recopila `data/`, configuraciones personales, ejemplos con IP reales ni directorios de desarrollo. El script verifica dependencias, ejecuta tests, genera los íconos y muestra el SHA-256 del ejecutable. [Guía de build y diagnóstico](docs/BUILD.md).

## Configuración y migración

La configuración se guarda en `%LOCALAPPDATA%\WiZController\config.json`, las escenas en `scenes.json` y el log rotativo en `controller.log`. Cada canal puede incluir una `mac` opcional. Antes de añadir identidades a un archivo existente sin MAC se conserva una copia `config.before-device-identity.json`, sin sobrescribirla después. El directorio no depende de la ubicación del ejecutable. Los ejemplos no contienen datos personales. Las versiones antiguas del ejecutable no entienden el campo MAC; para volver a ellas, cerrá primero la versión nueva y usá una copia de la configuración anterior.

Al ejecutar desde Python se busca la configuración anterior en `data/` del proyecto; en modo empaquetado, en `data/` junto al ejecutable. Se copian solo `config.json` y `scenes.json` válidos que aún no existan en el destino, sin borrar originales ni reemplazar archivos existentes. Los logs anteriores permanecen en su ubicación original. No se importa nada desde `_internal` ni desde el directorio de trabajo por defecto.

También podés importar una carpeta anterior explícitamente:

```powershell
.\.venv\Scripts\python.exe main.py --migrate-from .\data
```

Una vez migrado, las modificaciones se guardan en el nuevo directorio. Editar el viejo `data/config.json` ya no cambia la configuración activa. Un JSON inválido se conserva y se informa; no se sobrescribe silenciosamente. Los nombres `bulb1` y `bulb2` identifican los canales aunque cambies nombre o IP.

Settings conserva las preferencias de apariencia, escena de inicio, bandeja, atajos e inicio con Windows. Esta última opción usa una sola entrada propia en `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`. Al guardar con la opción activa se actualiza a la ruta actual de Python o del ejecutable; al desactivarla se elimina esa entrada. No se requiere administrador ni se modifica OBS.

## Tests y validación

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Los tests de descubrimiento y OBS usan sockets, servicios WiZ y resultados simulados. La validación de descubrimiento del 2 de diciembre también ejecutó los widgets y las API nativas con red WiZ simulada, y una prueba LAN de lectura separada. Cada resultado se distingue en `docs/VALIDATION.md`.

Para incluir widgets reales y API nativa en una sesión Windows de escritorio:

```powershell
$env:WIZ_GUI_TESTS = '1'
$env:WIZ_NATIVE_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
Remove-Item Env:WIZ_GUI_TESTS, Env:WIZ_NATIVE_TESTS
```

Los tests nativos muestran un ícono temporal y registran combinaciones de prueba Ctrl+Alt+Shift+F8–F11; las liberan al terminar. No envían órdenes a bombillas ni cambian el inicio automático. Una comprobación básica sin red:

```powershell
.\.venv\Scripts\python.exe main.py --smoke-test --data-dir .\build\smoke
.\.venv\Scripts\python.exe -m compileall -q main.py wiz_controller tests scripts
.\.venv\Scripts\python.exe -m pip check
```

[Resultados automatizados, validación manual de 2.1 y comprobaciones adicionales pendientes](docs/VALIDATION.md).

## Estructura y privacidad

`lighting.py` mantiene las órdenes pywizlight y confirma mediante una lectura directa `getPilot`, sin depender de metadatos opcionales del modelo; verifica MAC antes de controlar dispositivos vinculados. `runtime.py` ejecuta asyncio fuera de Tk; bandeja y teclado publican acciones en una cola. `network.py` enumera interfaces; `discovery.py` busca y valida; `devices.py` reconcilia identidades; `discovery_worker.py` y `discovery_controller.py` enlazan el servicio con Tk. `discovery_ui.py` agrega controles y diagnóstico; `widgets.py` comparte la corrección de escalado de menús. Bandeja, atajos, instancia única, escenas y OBS conservan sus componentes.

El repositorio contiene código, tests, recursos, ejemplos y documentación. `.gitignore` excluye `.venv/`, cachés, `data/`, logs, archivos de credenciales, `build/`, `dist/` y ejecutables. Revisá también capturas y cambios antes de publicar: `.gitignore` no elimina información pegada dentro de un archivo público.

`obs.py` agrega un adaptador de lectura para OBS v5 y `obs_automation.py` coordina captura, escena y restauración en Tk, usando el runtime WiZ existente. Solo se implementa inicio/fin de streaming; grabación, cambios de escena OBS y alertas de plataformas quedan fuera de esta fase.
