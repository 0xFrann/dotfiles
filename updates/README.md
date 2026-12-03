# Actualizaciones semanales

Dos tandas: `env_batch.py` (Homebrew y herramientas) y `dev_batch.py` (repos de
`~/dev`). Al terminar se abre una ventana en iTerm2 (o Terminal) con los
resultados, las acciones manuales, los proyectos que se pueden archivar y los
issues `pendiente`. **Sin `--apply` todo es simulación.**

## Abrir y ejecutar

```bash
/usr/bin/python3 updates/run.py           # simulación y ventana
/usr/bin/python3 updates/run.py --apply   # actualizar de verdad
/usr/bin/python3 updates/run.py --show    # solo ver los últimos resultados
```

Arriba hay un resumen. Las secciones y líneas con `▸` se abren con clic o Enter.
Teclado: ↑↓ elige línea, Tab o ←→ pasa por botones y líneas, RePág/AvPág o la
rueda desplazan, `q` sale. Para archivar, primero abre el proyecto.

- **Ejecutar pendientes**: pide confirmación y corre las acciones manuales en
  orden (puedes escribir contraseñas). Si una falla, sigue con las demás.
  Ejecuta de verdad aunque el informe sea una simulación.
- **Pedir ayuda al agente**: abre `claude` con los fallos, pidiendo permiso para
  cada cosa.
- **Archivar**: se elige proyecto por proyecto; nunca va en la cadena.

## Activar y desactivar

```bash
./updates/install.sh              # activar (las ejecuciones programadas aplican cambios)
./updates/install.sh --uninstall  # desactivar
```

Hazlo desde la copia principal del repo: los agentes apuntan a esa carpeta.

## Cuándo corre

- Domingos a las 03:00. Si el Mac está dormido, al despertar. No lo despierta.
- Solo si no hay agentes ni procesos de desarrollo activos; ante la duda, no corre.
- Si queda pendiente, reintenta cada día a las 03:00 y 5 minutos después de
  iniciar sesión, siempre con la misma comprobación.
- Queda pendiente también si una tanda se rompe o no termina su informe.
- Tras 2 semanas sin poder correr por estar ocupado, abre la ventana con una
  simulación y dice qué lo bloquea (como mucho una vez por semana).
- Como máximo una vez con éxito por semana (de domingo 03:00 a domingo 03:00).

## Registros

En `~/.local/state/dotfiles-updates/`: `updates.log`, `env.log`, `dev.log` y los
informes `report-*.json`. Para saber por qué no corre:

```bash
/usr/bin/python3 updates/schedule.py status
```
