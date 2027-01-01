# claude-code-ambient

Turn [Claude Code](https://claude.com/claude-code) hook events into ambient light effects on your devices.
For example, your lights blink green when Claude finishes, then return to exactly what they showed before.

> **Status:** early development. The `console` test driver, the Nanoleaf, Logitech G102 and NuPhy Air75 V3 drivers
> and the Claude Code hook integration (`UserPromptSubmit` and `Stop`) work. More devices (Philips Hue) and the
> `Notification` event are still to come.

## Requirements

- macOS
- Python 3.12+ and [uv](https://docs.astral.sh/uv/)

## Try it

```sh
uv sync
uv run ambient test console flash '#f00' --duration 2 --times 3
uv run ambient config validate --config examples/config.yaml
```

## Devices

### Nanoleaf (Lines and other panels)

The device must be on the same network as your Mac.

```sh
uv run ambient discover nanoleaf                 # lists devices found via mDNS
uv run ambient pair lines --driver nanoleaf      # then hold the power button 5-7 s until the lights flash
uv run ambient test lines flash '#ff0000' --duration 2 --times 3
```

`pair` finds the device (or use `--host`), then adds `host`, `port` and `token` under `devices.lines` in your config.
It backs up the previous file to `config.yaml.bak` and keeps its comments. After an effect, the lights return to
their previous scene or color, brightness, and on/off state. A dynamic scene started from another app (screen mirroring,
rhythm, external control) can't be selected again by name, so it comes back as its last solid color.

```yaml
devices:
  lines:
    driver: nanoleaf
    host: 192.168.1.50   # filled in by `pair`
    port: 16021
    token: "..."         # filled in by `pair`
    transition: 0.5      # seconds to fade into each frame; 0 = sharp
```

### Logitech G102 / G203 LIGHTSYNC

Connect the mouse with its USB cable. No pairing or extra macOS permission is needed, and it works while G HUB is
running.

```sh
uv run ambient discover logitech_g102
uv run ambient test logitech_g102 flash '#00ff00' --duration 2 --times 3
```

The mouse ignores lighting changes while it runs its onboard profile, so during an effect it is switched to software
control, the way G HUB and OpenRGB drive it. Nothing is saved to the mouse's memory. The mouse can't report its
current color, so afterwards:

- In onboard memory mode (the default without G HUB), it is switched back and the lighting and DPI step of the active
  onboard profile come back exactly.
- When G HUB controls the mouse, it is set to the `baseline` color from your config. Without a `baseline`, the effect is
  skipped with an error in the log.

```yaml
devices:
  mouse:
    driver: logitech_g102
    baseline: { color: "#ffffff", brightness: 60 }   # only used when G HUB controls the mouse
    transition: 0.25   # seconds to fade into each frame, like Nanoleaf's built-in fading; 0 = sharp
    cycle: 7.94        # seconds per onboard color cycle, to fade from its current color; 0 = no cycle, switch at once
```

### NuPhy Air75 V3

> **Requires the USB cable.** The keyboard only accepts lighting commands over USB. Over Bluetooth it can't be
> controlled at all, and the 2.4 GHz dongle isn't supported (untested). While it isn't on the cable, its effects are
> skipped with an error in the log; other devices still play.

It needs firmware 1.0.16.6 or later (update it at [nuphy.io](https://nuphy.io)); older firmware has no per-key custom
lighting. No macOS permission is needed. Close NuPhyIO while effects play, since both talk to the same interface.

```sh
uv run ambient discover nuphy_air75_v3
uv run ambient test nuphy_air75_v3 flash '#00ff00' --duration 2 --times 3
```

During an effect the keyboard is switched to its custom lighting effect, and the keys are painted in RAM frame by
frame. Afterwards the previous lighting effect is selected again; the side lights and brightness are never changed.
The keyboard saves its lighting effect to its own memory, so each effect makes two small writes to it (switching in
and back). If the custom effect was already active, nothing is written and its key colors are repainted instead.
The keys follow the keyboard's own brightness setting.

```yaml
devices:
  keyboard:
    driver: nuphy_air75_v3
    transition: 0.25   # seconds to fade into each frame; 0 = sharp
    gamma: 2.8         # corrects colors that look too pale on these LEDs; 1 = off
```

## Claude Code hooks

```sh
uv run ambient install-hooks --dry-run   # show the change to ~/.claude/settings.json
uv run ambient install-hooks             # add the hooks (backs the file up first)
uv run ambient simulate Stop             # play what a hook would, in the foreground
uv run ambient logs                      # errors from hooks end up here, never in Claude Code
uv run ambient uninstall-hooks
```

`install-hooks` adds `<absolute path>/ambient fire` for `UserPromptSubmit` and `Stop`, next to any hooks you already have,
and is safe to re-run. `ambient fire` reads the hook's JSON from stdin, starts a detached worker that plays the effects,
and exits within a few tens of milliseconds, silently and always with status 0.

Devices playing the same event get ready first and then start together, and return to their previous state together. A
device that isn't ready within 2 s is left to play on its own.

A `pulse` first dims each device's own lights and brings them back afterwards, over `fade` seconds each (default 0.8, added to
`duration`; 0 switches at once). Nanoleaf scenes can't be dimmed this way, so they switch at once.

Each device is locked while an effect plays, so overlapping events queue up (for up to 10 s, then they're dropped) instead of
capturing each other's flashes. The device's state before the effect is saved to `~/.cache/ambient/baseline/` until it has
been restored, so an interrupted effect is still undone by the next one.

## Daemon and web UI

```sh
uv run ambient ui              # start the daemon in the background if needed, open the web UI
uv run ambient daemon status   # is it running, and on which URL?
uv run ambient daemon stop     # stop it; hooks go back to direct mode
uv run ambient daemon run      # run it in the foreground instead, e.g. to watch it while debugging
```

The daemon is optional and mainly hosts the web UI. While it runs, `ambient fire` hands events to it over a unix socket
(`~/.config/ambient/ambientd.sock`) instead of starting a worker; when it's stopped, hooks fall back to the worker as
above, so nothing has to be reinstalled. It still opens each device per effect and takes the same per-device locks, so it
never conflicts with `ambient test` or a worker.

The web UI (<http://127.0.0.1:8765> by default, `--port` to change) edits the whole config: effects per event with a
color picker and a **Preview** button, devices with discovery, pairing, options and baseline, plus hook install status and
the log. Saving validates the config first, keeps your YAML comments, and copies the previous file to `config.yaml.bak`.
The daemon listens on loopback only and refuses requests from other sites' pages.

## Configuration

`ambient` reads `~/.config/ambient/config.yaml`. Set `AMBIENT_CONFIG` or pass `--config` to use a different file.
See [`examples/config.yaml`](examples/config.yaml) for an example.

Each hook event maps to one or more effects on one or more devices:

| Effect  | Params                                      | Meaning                                         |
|---------|---------------------------------------------|-------------------------------------------------|
| `solid` | `color`, `brightness?`, `duration`          | Show a color for `duration`, then restore       |
| `flash` | `color`, `brightness?`, `duration`, `times` | Blink `times` within `duration`, then restore   |
| `pulse` | `color`, `brightness?`, `duration`, `times` | Fade in and out `times` times, then restore     |

## Development

```sh
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

The web UI lives in `web/` (Svelte + TypeScript + Vite). Its build is committed in `src/ambient/web_dist/`, so only
changing the UI needs Node:

```sh
cd web && npm ci
npm run dev     # hot reload on :5173, proxying /api to a daemon on :8765 (`ambient ui --no-open`)
npm run check   # type-check
npm run build   # rebuild src/ambient/web_dist/; commit the result
```

## License

MIT
