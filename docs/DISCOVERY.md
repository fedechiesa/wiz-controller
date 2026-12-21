# Descubrimiento e identidad WiZ

Auditoría e implementación: 2 de diciembre de 2026, sobre `feature/obs-integration`, conservando los cambios OBS existentes sin commit ni push.

## Qué hacía la implementación anterior

Se revisaron entrada, todos los módulos de la aplicación, tests, ejemplos, dependencias, script/spec de empaquetado y guías de uso. No había servicio de descubrimiento: dos canales `bulb1`/`bulb2` guardaban nombre e IPv4 en JSON. `LightingRuntime` serializaba las operaciones por IP en un hilo asyncio. Pywizlight elegía la ruta para sus consultas unicast a las direcciones configuradas; no se enumeraban interfaces, se calculaban broadcasts ni se escaneaban subredes. La lectura periódica de 12 s y Reconectar repetían las mismas IP. No se guardaba MAC ni se reconocía una bombilla trasladada de red.

En la lectura, `updateState()` podía consultar primero configuración/características opcionales del modelo, consumiendo el timeout antes de `getPilot`. El fallo no distinguía una dirección vieja de un problema de transporte. Los registros anteriores mostraban timeouts, pero no demostraban su causa. El celular, ping y ARP no prueban que el PC pueda consultar WiZ por UDP.

## Arquitectura nueva

```mermaid
flowchart LR
    A[IP Helper de Windows] --> B[Selección de interfaces]
    B --> C[UDP de lectura por interfaz]
    C --> D[Validación y deduplicación MAC/IP]
    D --> E[Cola del trabajador asyncio]
    E --> F[Tk: conciliación y diagnóstico]
    F --> G[Almacenamiento atómico]
    F --> H[Runtime WiZ y OBS existentes]
```

- `network.py`: `GetAdaptersAddresses`, tipos Win32 de ancho fijo, IPv4/prefijo, máscara, broadcast, estado, gateway, métrica y tipo. No ejecuta PowerShell ni depende de otra biblioteca.
- `discovery.py`: servicio asíncrono inyectable, sockets UDP por interfaz, validación, identidad, estadísticas y diagnóstico. No conoce Tk ni escribe configuraciones.
- `discovery_worker.py`: usa el loop asyncio existente, publica progreso/resultados y serializa búsquedas con limpieza por cancelación.
- `devices.py`: conciliación pura por identidad, vinculación explícita y política de recuperación.
- `discovery_controller.py`: consume las colas desde Tk, espera operaciones/ediciones pendientes, persiste cambios comprobados y actualiza tarjetas.
- `discovery_ui.py`: búsqueda, cancelación, selección de interfaz, resultados, vinculación y diagnóstico copiable en Settings.
- `discovery_cli.py`: diagnóstico real independiente que no crea UI, no arranca OBS, no escribe datos personales y solo envía consultas de lectura.

Archivos de esta fase:

| Grupo | Archivos |
| --- | --- |
| Nuevos servicios | `network.py`, `discovery.py`, `devices.py`, `discovery_worker.py`, `discovery_controller.py`, `discovery_cli.py` dentro de `wiz_controller/` |
| Nuevos controles compartidos | `wiz_controller/discovery_ui.py`, `wiz_controller/widgets.py` |
| Módulos existentes modificados | `wiz_controller/models.py`, `lighting.py`, `runtime.py`, `storage.py`, `ui.py` |
| Tests nuevos | `tests/test_discovery.py`, `tests/test_devices.py` |
| Tests adaptados | `tests/test_lighting.py`, `tests/test_ui.py`, `tests/test_obs_automation.py` (fixture del arranque pendiente) |
| Documentación y ejemplo | `README.md`, `config.example.json`, `docs/DISCOVERY.md`, `VALIDATION.md`, `BUILD.md`, `DAILY_USE.md`, `OBS_INTEGRATION.md` |

La entrada `main.py`, el `.spec`, las dependencias base, el supervisor de escritorio, bandeja, hotkeys e instancia única no necesitaron cambios en esta fase. Las modificaciones OBS anteriores se conservaron.

## Interfaces y límites

Se inventarían las interfaces IPv4 con dirección preferida de Windows. Se excluyen del tráfico las caídas, loopback, direcciones sin asignar/APIPA y multicast. Se priorizan adaptadores no virtuales, con gateway, Ethernet/WiFi y menor métrica. La detección de virtuales usa tipo y nombre/descripción: es una prioridad, no una prohibición. WSL, Docker, Hyper-V y VPN siguen como fallback, y el usuario puede elegir explícitamente una interfaz activa.

Cada socket se enlaza a `(IPv4 local, puerto efímero)` y permite broadcast. Primero se consultan IP conocidas que pertenecen a esa subred; después broadcast dirigido y limitado (`255.255.255.255`). Si faltan identidades, se prueba cada host por unicast. Una respuesta positiva al broadcast puede evitar el escaneo y las interfaces secundarias.

Al elegir explícitamente una interfaz, también se pueden consultar las IP conocidas fuera de su prefijo (por ejemplo, un túnel VPN /32 con una ruta ya configurada). Solo se admiten respuestas de esas IP explícitas; no se escanea su subred remota ni se crean rutas. Lo mismo aplica a la CLI con una sola `--interface` y `--ip`.

Límites predeterminados: 12 probes unicast concurrentes, 60 datagramas/s compartidos por toda la búsqueda, dos intentos, espera de broadcast de 0,8 s y de unicast de 0,35 s, máximo de 512 hosts por subred, ocho interfaces y 45 s por búsqueda completa. Una red mayor se informa como omitida para unicast; no se presenta un barrido parcial arbitrario como búsqueda completa. El límite total devuelve resultados parciales con una advertencia. No se escanean otras subredes ni Internet. Se puede ingresar una IP manual en Settings o consultar hasta dos con `discovery_cli --ip` si pertenecen a una interfaz elegida.

## Protocolo y validación

Se verificaron puerto UDP **38899**, `getPilot`, `getSystemConfig` y la identidad MAC en el [código de pywizlight](https://github.com/sbidy/pywizlight/blob/master/pywizlight/bulb.py), además de su [descubrimiento por broadcast](https://github.com/sbidy/pywizlight/blob/master/pywizlight/discovery.py). Se usa el transporte y las órdenes existentes de pywizlight para iluminación. La enumeración sigue la documentación Microsoft de [GetAdaptersAddresses](https://learn.microsoft.com/en-us/windows/win32/api/iphlpapi/nf-iphlpapi-getadaptersaddresses), [adaptadores](https://learn.microsoft.com/en-us/windows/win32/api/iptypes/ns-iptypes-ip_adapter_addresses_lh) y [direcciones unicast](https://learn.microsoft.com/en-us/windows/win32/api/iptypes/ns-iptypes-ip_adapter_unicast_address_lh).

La búsqueda propia usa únicamente `getPilot` y `getSystemConfig`. Evita el método `registration` de la biblioteca para no alterar registros de clientes; nunca envía `setPilot`, resetea dispositivos ni cambia iluminación. Las respuestas requieren JSON acotado, método esperado, ausencia de error, objeto `result`, IP de la subred, puerto 38899 y MAC individual válida. Pilot exige estado booleano; SystemConfig exige módulo o firmware. No se considera bombilla a cualquier servicio UDP ni a un JSON con solo una MAC.

Las respuestas repetidas de un mismo MAC/IP se combinan. Una MAC en varias IP o varias MAC en una IP se muestran como conflicto y quedan fuera de la conciliación. Esto es identificación por la información WiZ de la LAN, no autenticación criptográfica contra suplantación en una red hostil.

## Persistencia y migración

`BulbConfig.mac` es opcional, normalizada a doce dígitos hexadecimales en minúscula. Los JSON anteriores se siguen leyendo sin reescritura. Antes de aprender identidades por primera vez se conserva `config.before-device-identity.json`; no se sobrescribe ese respaldo. Los archivos inválidos siguen protegidos por `Storage`.

Una MAC conocida actualiza su IP conservando `id`, nombre y todas las escenas/asociaciones del canal. Se admiten intercambios de IP de dos MAC conocidas en una sola escritura atómica. No se aceptan MAC duplicadas entre canales ni cambios que colisionen con una dirección ocupada por otro canal no identificado.

Para configuraciones antiguas, una respuesta válida en la IP configurada permite aprender su MAC. Si esa IP ya no corresponde a la nueva red, no hay evidencia de qué dispositivo era Luz 1 o Luz 2: se ofrece vinculación explícita de los resultados sin exigir escribir direcciones. En una instalación inicial con direcciones ficticias y hasta dos candidatos, se asignan por orden estable de MAC. Con más candidatos se pide seleccionar, sin adivinar.

No se asigna la identidad de otra bombilla a un canal conocido por coincidir su dirección. Antes de enviar ajustes a un dispositivo vinculado, iluminación consulta `getPilot` y verifica MAC; después verifica de nuevo el estado. Una identidad distinta/ausente detiene el ajuste y genera un error recuperable. La lectura directa evita depender de consultas de modelo opcionales para mostrar estado.

No se modificaron datos personales durante el desarrollo. Los tests escriben en directorios temporales aislados. Un ejecutable anterior no interpreta el campo MAC: para volver a él, hay que cerrar la versión nueva y restaurar una copia del archivo IP-only anterior. No se reemplaza automáticamente el ejecutable que esté en uso.

## Recuperación, UI y OBS

La búsqueda comienza al iniciar una sesión normal y se puede iniciar desde Buscar bombillas o Reconectar. Tk consume progreso/resultados por cola; enumeración y red quedan fuera de su hilo. Cancelar invalida la generación de resultados y cierra transportes, conservando las vinculaciones. Se ignoran resultados de búsquedas anteriores.

Se mantienen las lecturas WiZ cada 12 s. Cada 30 s se revisa la firma de interfaces y la necesidad de recuperación. Las búsquedas por fallas se espacian 60, 120, 240 y hasta 300 s; una recuperación reinicia el intervalo y un cambio detectado de interfaz/red permite buscar inmediatamente. No se intenta descubrir continuamente mientras ambas luces están sanas.

Las actualizaciones de dirección esperan a que terminen órdenes, sliders y ediciones de IP. Settings conserva una MAC al editar una IP manual. Al cambiar una MAC explícitamente, se descarta la captura OBS anterior de ese canal; si cambia solamente la dirección de la misma MAC, la captura puede seguir a esa identidad para restaurarla al finalizar el stream. El control manual, escenas, atajos, bandeja e instancia única mantienen sus puertos existentes. OBS sigue siendo opcional y desactivado por defecto.

La escena de inicio espera lecturas nuevas satisfactorias de ambos canales para no aplicarse a direcciones antiguas antes del descubrimiento. Se solicita una sola vez al estar listas las luces; una acción explícita del usuario cancela esa aplicación pendiente. Si una interfaz seleccionada cambia de IP, se sigue el mismo adaptador; si desaparece se vuelve a selección automática.

El diagnóstico muestra interfaces detectadas/utilizadas, máscara/subred/broadcast, cantidades de datagramas, respuestas inválidas, ventanas de espera sin respuesta válida, dispositivos, conflictos, errores, límites y cancelación. Distingue **hechos** de **hipótesis**. El usuario puede copiarlo; contiene IP/MAC locales. No se cambia firewall, aislamiento, router ni adaptadores de Windows.

## Validación y resultado real

Los tests simulan UDP y WiZ para comprobar broadcast, fallback unicast, múltiples interfaces, virtuales necesarias/no necesarias, deduplicación, mensajes inválidos, fallas de socket/inventario, límites, timeouts, cancelación, migración, persistencia, dispositivos ausentes y cambios de IP. También comprueban que una MAC equivocada nunca recibe un ajuste, y que las capturas OBS siguen la misma identidad. Los widgets se prueban con runtime falso y el portapapeles se simula en la prueba.

Se ejecutó descubrimiento LAN de lectura el **2/12/2026**, usando el servicio nuevo, y se confirmó con el código final. La última búsqueda encontró **dos bombillas**, de MAC distintas, por la interfaz física Ethernet, con **4 consultas enviadas, 2 datagramas válidos recibidos, 0 inválidos y 0 ventanas sin respuesta**, en aproximadamente **0,9 s**. Respondieron a broadcast; no fue necesario unicast ni WSL. El módulo informado por ambas fue `ESP25_SHRGB_01`. Las direcciones e identificadores reales se guardan solo en el informe local ignorado `build/network-diagnostics/discovery-real-20261202.json`.

Después se realizaron dos lecturas directas `getPilot`, una por bombilla, mediante `LightingService.execute(..., "refresh", expected_mac=...)`: ambas devolvieron estado legible y la MAC esperada. Estas dos consultas son independientes de las cuatro de descubrimiento. Se guardaron en `build/network-diagnostics/readback-real-20261202.json`; no se envió ningún ajuste de luz ni se escribieron configuraciones personales.

Este resultado confirma UDP WiZ accesible en ese momento, incluso con la topología mesh descrita. No demuestra qué causó los intentos manuales anteriores ni certifica otras posiciones, sesiones, firmwares o cambios del router. No se cambió encendido, brillo ni color.

## Cómo probar

```powershell
# Toda la suite; los widgets y servicios WiZ están aislados/simulados.
$env:WIZ_GUI_TESTS = '1'
$env:WIZ_NATIVE_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
Remove-Item Env:WIZ_GUI_TESTS, Env:WIZ_NATIVE_TESTS
# Diagnóstico real de lectura, sin UI ni modificaciones personales:
.\.venv\Scripts\python.exe -m wiz_controller.discovery_cli
```

Para probar la UI nueva sin hardware: usar los tests `test_ui.py`. Para uso normal, abrir una sola instancia del código/paquete nuevo cuando puedas cerrar voluntariamente la versión anterior; no abrirla en paralelo para probar. Una sesión normal sí controla luces al usar sus botones, escenas, atajos u OBS. El diagnóstico CLI es el método de validación de red sin acciones de iluminación.

Pendiente manualmente: reinicio físico del router, apagado de alimentación, cambio real de DHCP, traslado a otra LAN, selección explícita de VPN/virtual y OBS real durante un cambio de IP. Esos caminos están simulados en tests; la búsqueda LAN positiva no equivale a realizarlos físicamente.
