# Architecture

## Components

```
                 ┌──────────────── kiosk user, own VT ────────────────┐
                 │  labwc (Wayland)  →  browser --kiosk  →  http://127.0.0.1:8750
                 └────────────────────────────────────────────────────┘
                                         │ HTTP (loopback)
 internet ◄── collectors ◄── dashboard-backend (user dashboard, FastAPI + SQLite in /var/lib/dashboard)
                                         │ Unix socket /run/dashboard/display.sock (5 fixed operations)
                                         ▼
                         dashboard-display helper (user dashctl)
                         writes /sys/class/backlight/<BACKLIGHT>/{brightness,bl_power}
                         reads the touchscreen (no grab) to wake the panel
```

Every component runs as its own system user and can be restarted on its own.

| Unit | User | Role |
|---|---|---|
| `dashboard-backend.service` | `dashboard` | API, collectors, static frontend. Loopback only. |
| `dashboard-display.socket` / `.service` | `dashctl` | Backlight and touch wake. Socket-activated. |
| `getty@tty<N>.service` (autologin drop-in) | `kiosk` | Logs the kiosk user in; its login starts labwc and the browser. |
| `dashboard-kiosk.service` | root (oneshot) | Starts that getty and switches the screen to the kiosk VT at boot. |
| `dashboard-backup.timer` / `.service` | `dashboard` | Nightly SQLite online backup, keeps 14. |

Installed layout: code in `/opt/personal-dashboard`, configuration in `/etc/dashboard`, data in `/var/lib/dashboard`,
`dashboardctl` in `/usr/local/bin`. The source folder is only read during install.

## Backend

- `backend/dashboard/app.py`: FastAPI app, security middleware, JSON API, static files.
- `scheduler.py`: runs each collector on its own interval with a timeout, exponential back-off with jitter on failure
  (capped at the collector's own interval), and the freshness model.
- `collectors/`: one module per data source. Each has `name`, `interval` and `async fetch() -> dict`.
- `store.py`: SQLite (WAL). Last good result per source, saved papers, local tasks, settings.
- `httpclient.py`: shared outbound client: per-host spacing (arXiv asks for 3 s), size limit, error text without URLs.
- `ranking.py`: keyword-tier scoring and duplicate merging for papers.
- `reader.py`: server-side reader view. Fetches one public `https` page, refuses private addresses and redirects to them,
  ignores proxy settings, and returns plain text blocks only.
- `prayer.py`: offline prayer-time calculation (NOAA solar position, Moonsighting Committee twilight rules).
- `google.py`, `collectors/gsuite.py`: read-only Google client. GET only, three allowed hosts, no message bodies.

| Collector | Interval | Source |
|---|---|---|
| host | 15 s | `/proc`, `/sys` |
| weather | 30 min | Open-Meteo |
| news | 30 min | RSS/Atom feeds from `sources.toml` |
| aitech | 1 h | lab blogs (RSS), Hacker News API |
| research | 1 h | arXiv, OpenAlex, Crossref, Hugging Face daily papers |
| opportunities | 6 h | RSS feeds from `sources.toml` |
| prayer | 1 h | local calculation |
| calendar / gmail / gtasks | 5–10 min | Google APIs (read-only) |

### Freshness

A result is stored with the time it was obtained. It is `fresh` up to 2× the collector's interval, `stale` up to 6×,
then `unavailable`. A source that never succeeded is `unavailable` with no data. Failed fetches keep the last good
data and record the error (type and short message, never a URL, since URLs can carry tokens). When the configuration
of a source changes, its stored result is refetched rather than shown.

## Frontend

Plain ES modules, no build step, no third-party code (`frontend/js/`). The page polls `/api/state` every 10 s and
re-renders only when something visible changed. Untrusted text reaches the DOM only through `textContent`.
Inside the kiosk (`?kiosk`), links are shown as text because navigation away from the dashboard is blocked.
Language, time zone and 12/24-hour clock come from `[locale]` in the server's configuration.

## Display helper

`display/helper.py`, standard library only. Operations: `status`, `set_brightness` (5–100 %), `off`, `wake`, `restore`.
Nothing in a request is used as a path or command. `off` writes `bl_power=4` (the panel powers down, the machine keeps
running) and is refused unless the touch reader is working, so the panel can always be woken. A touch-down more than
0.6 s after `off` wakes it; the page swallows that waking tap so it does not press a button. The helper lights the
panel on start and on every exit path; the unit also does so in `ExecStopPost`.

The backend allows `off` and brightness only from loopback requests without proxy headers, so a remote viewer
behind a reverse proxy can wake the screen but not dim it or turn it off.

## Hardware configuration

`/etc/dashboard/hardware.conf` holds the machine-specific values (backlight, touchscreen name, output, rotation,
kiosk VT, browser, memory caps). `deploy/render.py` validates each value against a strict pattern and fills the
templates in `deploy/` (udev rule, helper unit, labwc config, kiosk unit, slice cap). The kiosk shell scripts read
the same file at run time.

## Security summary

- Trust boundaries: external data (feeds, pages, mail subjects) is untrusted and only ever stored and displayed as text.
  The browser can call a short list of JSON endpoints. The backend has no shell, no root and no device access.
  Only the display helper touches hardware.
- Web: Host allow-list (DNS rebinding), Origin check and CSRF token on every write, JSON-only writes, strict CSP
  (`default-src 'self'`), `no-referrer`, no API docs endpoints.
- systemd sandboxing on every unit: no capabilities, `ProtectSystem`, `ProtectHome`, private `/tmp`, restricted address
  families, memory and CPU caps. The backend has no network-online dependency, so it starts offline and shows stale data.
- No passwordless sudo anywhere. `dashboardctl` accepts a fixed set of commands; privileged ones go through `sudo`.
- Secrets: `secrets/` (git-ignored, mode 600) and copies in `/var/lib/dashboard` owned by `dashboard`, mode 600.
  Scripts check them without printing them.

## Data

`/var/lib/dashboard/dashboard.db`: sources (last good result per collector), saved papers, tasks (done tasks are
removed after 7 days), settings. Backups: `/var/lib/dashboard/backups/`, one file per night, 14 kept, same disk.
Copy them elsewhere if the data matters to you.
