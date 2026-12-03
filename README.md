# Shishi's dotfiles - macOS ricing ✨🦌

![screenshot](screenshot.png)

## What's inside

| Tool                                                   | What it does                                                    |
| ------------------------------------------------------ | --------------------------------------------------------------- |
| [AeroSpace](https://github.com/nikitabobko/AeroSpace)  | Tiling window manager (i3-like keybinds)                        |
| [JankyBorders](https://github.com/FelixKratz/JankyBorders) | Colored borders on the focused window                       |
| [SketchyBar](https://github.com/FelixKratz/SketchyBar) | Custom menu bar with workspaces, system info, app icons, optional next calendar event |
| [Cursor](https://cursor.sh)                            | Editor (VSCode fork) with settings, keybindings, and extensions |
| [iTerm2](https://iterm2.com)                           | Terminal with color scheme presets                              |
| [Raycast](https://raycast.com)                         | Spotlight replacement with extensions and custom commands        |
| [Spicetify](https://spicetify.app)                     | Spotify client customization (themes, extensions, marketplace)  |
| [Claude Code](https://claude.com/claude-code)          | Status line showing model, context use, and plan limits         |

### Themes

Switch the entire stack between color themes with one command:

- **Gruvbox Dark**
- **Nord**
- **Catppuccin Mocha**
- **Tokyo Night**

Each theme applies to JankyBorders, SketchyBar, Cursor, iTerm2, and Chrome.

## Quick start

```bash
git clone https://github.com/<you>/dotfiles.git ~/dotfiles
cd ~/dotfiles
./setup.sh
```

`setup.sh` handles everything:

1. Installs [Homebrew](https://brew.sh) if missing
2. Installs all packages, casks, and fonts via `Brewfile`
3. Starts JankyBorders and SketchyBar
4. Symlinks configs into `~/.config` and Cursor's config directory
5. Installs Cursor extensions from `cursor/extensions.txt`
6. Imports iTerm2 color presets
7. Installs Spicetify with Marketplace (pick a theme inside Spotify)

> **Note:** Sign into Raycast to sync your settings.

Dev tooling (node, pnpm, gh, docker, GPG signing, …) is separate — see [DEV-SETUP.md](DEV-SETUP.md) for the list and the one-liner.

## Scripts

| Script                            | Usage                                                           |
| --------------------------------- | --------------------------------------------------------------- |
| `scripts/switch-theme.sh <theme>` | Switch color theme across all tools                             |
| `scripts/sync-cursor.sh`          | Export currently installed Cursor extensions to `cursor/extensions.txt` |
| `scripts/reload.sh`               | Reload AeroSpace, SketchyBar, and JankyBorders                 |
| `scripts/link.sh`                 | Re-link config symlinks (called by `setup.sh`)                  |
| `scripts/setup-google-calendar.sh` | Set up Google Calendar in SketchyBar (optional, see below)     |
| `aerospace/scripts/arrange-displays.py` | Step monitor bottoms down left→right so hidden windows don't leak (see below) |
| `aerospace/scripts/session-layout.py` | Restore windows to their workspaces after a reboot; saves the layout hourly (automatic, state in `~/.local/state/aerospace/`) |
| `sketchybar/plugins/monitor_watch.sh` | Reload SketchyBar when monitors are added or removed (log in `~/.local/state/aerospace/monitors.log`) |

Run `scripts/switch-theme.sh` with no arguments to list available themes.

## Google Calendar in SketchyBar (optional)

The bar can show your next calendar event in the center. It uses the Google Calendar API with OAuth, so it works with org/shared calendars too (not just your primary).

### Setup

1. Go to [Google Cloud Console](https://console.cloud.google.com/):
   - Create a project (or pick an existing one)
   - Enable the **Google Calendar API**
   - Go to **Credentials** → **Create credentials** → **OAuth client ID** → type **Desktop app**
   - Download the JSON
2. Save it as `~/.config/sketchybar/google_calendar_credentials.json`
3. Run the setup script:

```bash
./scripts/setup-google-calendar.sh
```

That's it. The script installs Python dependencies, opens a browser for login, lists your calendars, and reloads the bar.

### Filtering calendars

After setup, a config file is created at `~/.config/sketchybar/google_calendar_config.json`. Add calendar names to the `"exclude"` array to hide them from the bar:

```json
{"exclude": ["OOO", "Holidays in Argentina"]}
```

Reload the bar after editing: `sketchybar --reload`. To see your calendars and which ones are excluded, run:

```bash
~/.config/sketchybar/.venv/bin/python3 ~/.config/sketchybar/plugins/google_calendar.py --list-calendars
```

### Troubleshooting

If something goes wrong, the bar shows a short error instead of the event name:

| Bar label                | Fix                                                                                                  |
| ------------------------ | ---------------------------------------------------------------------------------------------------- |
| `⚠ deps not installed`  | Run `./scripts/setup-google-calendar.sh`                                                             |
| `⚠ no credentials file` | Download the OAuth JSON from Google Cloud Console (step 1–2 above)                                   |
| `⚠ run --auth first`    | Run `./scripts/setup-google-calendar.sh`                                                             |
| `⚠ token expired`       | Re-run `./scripts/setup-google-calendar.sh`                                                          |
| `⚠ enable Calendar API` | Open [Calendar API](https://console.cloud.google.com/apis/library/calendar-json.googleapis.com) and click **Enable** |
| `⚠ access denied`       | Workspace admin may need to allowlist the OAuth client, or use a personal Google account              |
| `⚠ API error (NNN)`     | Run the script manually to see the full error: `~/.config/sketchybar/.venv/bin/python3 ~/.config/sketchybar/plugins/google_calendar.py` |
| `⚠ calendar error`      | Same as above — run manually to see the traceback                                                    |

> **Workspace note:** A Google Workspace admin can block third-party OAuth clients until the app is allowlisted.

## Multi-monitor: hidden windows peeking onto another monitor

**Symptom:** title bars of windows from a workspace that isn't showing (e.g.
workspace 6 on the middle monitor) appear, or blink, along the bottom edge of
the neighbouring monitor.

**Cause:** AeroSpace hides inactive workspaces by parking their windows in a
bottom corner of their monitor, almost entirely off screen. It prefers the
bottom-right corner and falls back to bottom-left when another monitor sits
past the bottom-right. macOS, though, always pulls a window back up so ~41px
of its top stays on whatever display is above it. So if a neighbour sits
above the parking spot, the hidden windows show on it (or AeroSpace and
macOS fight over the position and the window blinks). See
[AeroSpace: proper monitor arrangement](https://nikitabobko.github.io/AeroSpace/guide#proper-monitor-arrangement).

**Rule:** going left to right, each display's bottom edge must be at least
50px **lower** than its left neighbour's (a descending staircase). Then the
middle monitor parks windows bottom-left, under the higher left neighbour,
and the outer monitors park on their free outer side.

> ⚠️ Raising the right monitor instead (bottoms stepping *up*) looks right on
> paper but makes the hidden windows blink on it. Don't.

**Fix (automatic):** `aerospace/scripts/arrange-displays.py` uses
[`displayplacer`](https://github.com/jakehilborn/displayplacer) to enforce the
rule. It runs from `setup.sh` and on every AeroSpace startup
(`after-startup-command`), and does nothing when the arrangement is already
fine. To run it by hand (e.g. after re-arranging displays in System Settings):

```bash
~/.config/aerospace/scripts/arrange-displays.py --dry-run   # preview
~/.config/aerospace/scripts/arrange-displays.py             # apply
```

## Claude Code status line

`claude/statusline.sh` renders the line under the Claude Code prompt:

```
dotfiles ⎇ main · Opus 5 · ctx 23% · 5h ███░░░░░░░ 31% ↻2h14m · wk 84% ↻2d21h · $0.42
```

- **ctx** - share of the model's context window this conversation is using
- **5h** - plan usage for the rolling 5-hour session window, with time until reset
- **wk** - plan usage for the rolling 7-day window, with time until reset
- **$** - cost of the current session

Percentages turn yellow past 50% and red past 80%. The 5h/wk segments come from
the plan limits Claude reports, so they only appear on subscription auth (with an
API key there are no windows to show). Needs `jq`.

`scripts/link.sh` merges `claude/settings.partial.json` into `~/.claude/settings.json`
rather than symlinking it, because Claude Code writes to that file itself (theme,
model, and other in-app settings would be lost).

## Development

### Docs

- [AeroSpace guide](https://nikitabobko.github.io/AeroSpace/guide)
- [JankyBorders docs](https://github.com/FelixKratz/JankyBorders#configuration)
- [SketchyBar config reference](https://felixkratz.github.io/SketchyBar/config/bar)
- [Cursor docs](https://docs.cursor.sh)
- [iTerm2 docs](https://iterm2.com/documentation.html)
- [Raycast manual](https://manual.raycast.com)
- [Spicetify docs](https://spicetify.app/docs/getting-started)

### Must-know commands

**Reload configs:**

| What                   | How                                           |
| ---------------------- | --------------------------------------------- |
| Reload everything      | `scripts/reload.sh` or `alt-shift-;` then `a` |
| Reload AeroSpace only  | `alt-shift-;` then `esc`                      |
| Reload SketchyBar only | `sketchybar --reload`                         |

**AeroSpace keybindings (main mode):**

| Keys                           | Action                         |
| ------------------------------ | ------------------------------ |
| `ctrl-alt-arrows`              | Focus window                   |
| `ctrl-alt-shift-arrows`        | Move window                    |
| `alt-1` .. `alt-9`             | Switch workspace               |
| `alt-shift-1` .. `alt-shift-9` | Move window to workspace       |
| `alt-f`                        | Fullscreen                     |
| `alt-/`                        | Tiles layout                   |
| `alt-,`                        | Accordion layout               |
| `alt-tab`                      | Back-and-forth workspace       |
| `alt-shift-tab`                | Move workspace to next monitor |
| `alt-0`                        | Switch to temp workspace       |
| `alt-shift-0`                  | Move window to temp workspace  |
| `alt-shift-d`                  | Dev layout                     |
| `alt-shift-r`                  | Enter resize mode              |
| `alt-shift-;`                  | Enter service mode             |

**Resize mode** (`alt-shift-r`): `h`/`j`/`k`/`l` to resize, `b` to balance, `esc` to exit.

**Service mode** (`alt-shift-;`): `esc` reload config, `r` flatten tree, `f` toggle float, `backspace` close other windows.

## Repo structure

```
dotfiles/
├── setup.sh                  # Full setup entry point
├── Brewfile                  # Homebrew dependencies (ricing)
├── DEV-SETUP.md              # Dev tooling list, install one-liner, GPG guide
├── zsh/.zshrc                # Linked to ~/.zshrc
├── git/                      # Linked to ~/.config/git (identity, ignore)
├── claude/
│   ├── statusline.sh          # Claude Code status line (usage + limits)
│   └── settings.partial.json  # Merged into ~/.claude/settings.json by link.sh
├── scripts/
│   ├── link.sh               # Symlink configs
│   ├── switch-theme.sh       # Theme switcher
│   ├── sync-cursor.sh        # Export Cursor extensions
│   └── setup-google-calendar.sh  # Google Calendar setup (optional)
├── aerospace/
│   ├── aerospace.toml         # Window manager config
│   └── scripts/               # Aerospace helper scripts
├── borders/
│   ├── bordersrc              # JankyBorders config
│   └── colors.sh              # Active border colors (auto-generated)
├── sketchybar/
│   ├── sketchybarrc           # Bar config
│   ├── theme.sh               # Active theme + style tokens (auto-generated)
│   └── plugins/               # Bar item scripts (incl. google_calendar.py)
├── cursor/
│   ├── settings.json          # Editor settings
│   ├── keybindings.json       # Keybindings
│   └── extensions.txt         # Extension list
└── themes/
    ├── gruvbox/
    ├── nord/
    ├── catppuccin-mocha/
    └── tokyo-night/
```
