# Personal dashboard

An always-on research dashboard for a spare touchscreen laptop or tablet PC running Linux.
It shows the time, weather, new papers ranked by your own research topics, news headlines, AI and tech posts,
calls for papers, your local tasks, and (optionally) Google Calendar, Gmail and Google Tasks, prayer times and
the state of the machine itself. It runs full-screen in portrait as a kiosk, with on-screen brightness and
"Screen off" controls; a touch wakes the screen.

Built to sit next to other services on a small home server without disturbing them: the backend only listens on
`127.0.0.1`, every part runs as its own unprivileged user, and nothing needs passwordless sudo.

## What it shows

| Page | Content |
|---|---|
| Home | Clock, weather, prayer times (optional), Calendar and Gmail summaries (optional), open tasks, machine status, top 3 papers, two headlines |
| Research | Papers from arXiv, OpenAlex, Crossref and Hugging Face daily papers, ranked by `config/topics.toml`; save papers and export them as BibTeX; calls for papers and other opportunities |
| News | Headlines by category from RSS feeds; AI lab and project posts; popular Hacker News stories |
| Tasks | Local to-do list; Google Tasks and Calendar if connected |
| Server | CPU, temperature, memory, disk, load, network, battery |
| Settings | Privacy mode, Home/Focus/Night mode, brightness, touch test, status of every data source |

Principles the code follows:

- **No fake data.** A source that has never worked says so. Every card shows when it was last updated, and data
  turns "stale" and then "unavailable" when updates stop.
- **No AI summaries.** Titles, abstracts and headlines are shown as the source published them. Ranking is keyword-based
  and explained in `config/topics.toml`.
- **No invented facts.** Deadlines and eligibility are shown only when the source states them.
- **Untrusted input stays text.** Feed and page content only reaches the page through `textContent`; the reader view
  fetches public pages on the server and shows plain text.
- **Private details hidden by default.** Calendar titles, mail senders and subjects appear only after a tap on
  "Show details" and hide again after 30 seconds.

## Requirements

- Linux with systemd. Tested on Debian 13; any recent distribution with the packages below should work.
- Python 3.11 or newer with `fastapi`, `uvicorn`, `httpx`, `feedparser`, `pydantic`
  (Debian/Ubuntu: `sudo apt install python3-fastapi python3-uvicorn python3-httpx python3-feedparser`, or `pip install -r requirements.txt`).
- For the kiosk: `labwc`, `wlr-randr`, a Chromium-based browser (Google Chrome or Chromium), `curl`,
  `acl` (`setfacl`) and `kbd` (`chvt`, `fgconsole`).
- A screen with a controllable backlight (`/sys/class/backlight/...`). A touchscreen is optional but needed for touch-to-wake.

## Quick start: try it in a normal browser

No installation, no root:

```sh
pip install -r requirements.txt          # or the distribution packages above
PYTHONPATH=backend python3 -m dashboard  # serves http://127.0.0.1:8750
```

Open <http://127.0.0.1:8750>. Edit the files in `config/` first: at least the location in `sources.toml` and the
time zone and units in `dashboard.toml`. The development server keeps its data in `var/`.

## Install as a kiosk

Read `install.sh` first; each step prints the commands it runs and backs up any existing file to `backups/<date>/`.

```sh
./install.sh check              # what is missing; reads deploy/hardware.conf.example until /etc/dashboard/hardware.conf exists
sudo ./install.sh users         # service users: kiosk, dashctl, dashboard
sudo ./install.sh app           # backend, frontend, units; copies config/*.toml and hardware.conf to /etc/dashboard if missing
sudoedit /etc/dashboard/hardware.conf   # backlight, touchscreen, output, rotation, browser
./install.sh check              # again, now against your hardware.conf
sudo ./install.sh start         # start the backend
sudo ./install.sh display       # brightness / Screen off / touch wake
sudo ./install.sh kiosk         # full-screen session on its own virtual terminal
sudo systemctl start dashboard-kiosk.service    # try it; Ctrl+Alt+F1/F2 returns to the desktop
sudo ./install.sh enable        # start everything at boot
```

Then open the touch test on the screen (Settings → Touch test). If touch is rotated or mirrored, fix `TRANSFORM`,
`OUTPUT` or `TOUCH_DEVICE` in `/etc/dashboard/hardware.conf` and run `sudo ./install.sh kiosk` again.

Day to day:

```sh
dashboardctl status             # units, health, memory, installed version
dashboardctl restart            # after editing /etc/dashboard/*.toml
dashboardctl logs 100
dashboardctl kiosk stop|start
sudo ./install.sh app && dashboardctl restart     # after updating the code
```

The kiosk browser keeps old JavaScript until it restarts. Restart only the browser with
`sudo pkill -u kiosk -f -- --kiosk`; the kiosk supervisor starts a fresh one within seconds.

Remove everything with `sudo ./install.sh remove` (keeps your data in `/var/lib/dashboard` and your configs in
`/etc/dashboard`) and `sudo ./install.sh remove-users`.

## Configuration

| File (installed copy) | What it holds |
|---|---|
| `/etc/dashboard/dashboard.toml` | Port, time zone, language, 12/24-hour clock, units, enabled modules |
| `/etc/dashboard/sources.toml` | Weather location, prayer settings, news categories and feeds, AI/tech feeds, journals, opportunity feeds |
| `/etc/dashboard/topics.toml` | Your research profile: topics, tiers, keywords, arXiv queries |
| `/etc/dashboard/hardware.conf` | Backlight, touchscreen, output and rotation, kiosk VT, browser, kiosk memory cap |

The files in `config/` are examples ("AI for climate and weather"). Replace the topics with your own field;
`config/topics.toml` explains the ranking rules. Before adding a feed, check that it really returns a recent RSS or
Atom feed: many sites block automated clients.

### Prayer times (optional)

Computed locally with the Moonsighting Committee method (no network), cross-checked in the tests against an
independent implementation. Add a `[prayer]` section to `sources.toml` (there is a commented example) and add
`"prayer"` to `[modules]`. The card is labelled "calculated, not a mosque timetable". The method is defined only up to
latitude 55° north or south.

### Google Calendar, Gmail and Tasks (optional, read-only)

The dashboard asks for three read-only scopes and never requests message bodies. You need your own Google Cloud project:

1. At <https://console.cloud.google.com> create a project.
2. APIs and services → Library: enable Google Calendar API, Gmail API and Google Tasks API.
3. OAuth consent screen: user type External; add the scopes `calendar.readonly`, `gmail.readonly`, `tasks.readonly`.
   Publish the app ("In production"); in "Testing" Google ends the sign-in after 7 days.
   Google will warn that the app is unverified. That is expected for an app only you use.
4. Credentials → Create credentials → OAuth client ID → application type **Desktop app**. Download the JSON and save it
   as `secrets/google_client.json` in this folder, then `chmod 600 secrets/google_client.json`.
5. `python3 scripts/google-auth.py` (as yourself, on the machine). It prints a link; approve in your browser.
   The refresh token is saved to `secrets/google_token.json` (mode 600) and never printed.
6. `sudo ./install.sh google` copies both files to `/var/lib/dashboard` for the backend user.
7. Add `"calendar", "gmail", "gtasks"` to `[modules]` in `/etc/dashboard/dashboard.toml`, then `dashboardctl restart`.

Revoke access at any time at <https://myaccount.google.com/permissions>.

### Send to my devices (optional)

The reader view can push a link to your phone through [ntfy](https://ntfy.sh). `sudo ./install.sh ntfy` creates a
random topic, prints it once, and stores it in `secrets/` and `/var/lib/dashboard`. Subscribe to that exact topic in
the ntfy app. The topic name works like a password. Use your own ntfy server with `[notify] server` in `dashboard.toml`.

### Viewing from another device

The backend refuses to listen on anything but loopback. To view it from elsewhere, put a reverse proxy in front, for
example `tailscale serve`, and add its host name to `allowed_hosts`. Requests that arrive through a proxy can wake
the screen but never dim it or turn it off.

## Security model, in short

- Backend: user `dashboard`, loopback only, systemd sandbox (no capabilities, read-only system, memory and CPU caps),
  CSRF token and Origin check on every write, strict Content-Security-Policy, DNS-rebinding check on the Host header.
- Display helper: user `dashctl`, the only process that touches the backlight or reads the touchscreen. It accepts five
  fixed operations over a Unix socket that only the backend user can open. It always leaves the panel lit when it exits.
  The udev rule grants exactly the backlight files and one touchscreen, matched by name.
- Kiosk: user `kiosk`, no sudo, no shortcuts in the compositor, memory-capped.
- Secrets live in `secrets/` (git-ignored, mode 600) and in `/var/lib/dashboard` (owner `dashboard`, mode 600). No
  script prints them.

More detail: [ARCHITECTURE.md](ARCHITECTURE.md).

## Tests

```sh
python3 -W ignore -I -m unittest discover -s tests       # unit tests, no network, no root
python3 -I scripts/ui-locale-check.py                    # headless-browser checks (need Chrome/Chromium and python3-wsproto)
python3 -I scripts/ui-display-check.py
python3 -I scripts/ui-google-check.py
python3 -I scripts/ui-reader-check.py                    # needs direct internet access (fetches example.com)
```

The browser checks use fake hardware and a throwaway database; they never touch the real screen or your data.

## Licence

MIT. See [LICENSE](LICENSE). Weather data from [Open-Meteo](https://open-meteo.com) (CC BY 4.0).
