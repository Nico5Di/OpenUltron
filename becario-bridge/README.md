# Puente Becario: OpenUltron con el cerebro del Becario

OpenUltron pone los oídos (palabra de activación, reconocimiento de voz),
el orbe/HUD y los comandos instantáneos del PC. El cerebro sigue siendo el
Becario: Qwen3.6 local en OpenCode, con su identidad, sus herramientas y
sus permisos. La voz es Dave (Pocket TTS `spanish_24l`), leída por el
puente; en ajustes de Ultron hay que elegir el motor de voz
**Becario (Dave, vía puente local)** para que Ultron no hable encima.

```
Nico habla → Ultron (wake word + STT)
           → puente 127.0.0.1:8790 (finge ser un proveedor OpenAI)
           → opencode serve 127.0.0.1:4096, agente becario
           → Qwen3.6 local + herramientas de OpenCode
           → texto al HUD + Dave lo lee en voz alta
```

## Instalar (Windows, PowerShell 7)

```powershell
pwsh -ExecutionPolicy Bypass -File .\instalar-puente.ps1
pwsh -ExecutionPolicy Bypass -File "$env:USERPROFILE\OpenUltron-becario\becario-bridge\arrancar-becario-ultron.ps1"
```

El instalador clona el fork `Nico5Di/OpenUltron` (rama `becario-edition`,
con español es-ES y `code_task`), instala dependencias con `uv` y npm,
genera las claves locales en `IA-local\becario-bridge\config.json` y apunta
Ultron al puente en `~/.openjarvis/cloud-keys.env`
(`ULTRON_PROVIDER=custom`). Ninguna clave sale del PC y no hace falta
ninguna cuenta de nube para el cerebro.

En Ultron: **Language you speak → Español (España)** y
**Voice engine → Becario (Dave, vía puente local)**.

## Seguridad

- Todo escucha solo en `127.0.0.1`: puente, `opencode serve`, Pocket TTS.
- El puente exige la clave local; `opencode serve` exige su contraseña.
- Los permisos de OpenCode **nunca se aprueban por voz**: el puente los
  rechaza y el Becario explica que hay que hacerlo desde OpenCode.
- Gmail, Pilot y demás extras de Ultron quedan fuera de esta prueba.
- Las herramientas de Ultron no se pasan al Becario (ya tiene las suyas);
  los comandos instantáneos de Ultron siguen funcionando antes del cerebro.

## Límites conocidos

- Latencia de Qwen: pensar lleva su tiempo; el puente manda keepalives
  para que Ultron no corte la espera.
- Una sola sesión persistente del Becario para la conversación por voz
  (`IA-local\becario-bridge\session.json`; bórralo para empezar de cero).
- Si Pocket TTS no responde, la respuesta queda en texto en el HUD.
