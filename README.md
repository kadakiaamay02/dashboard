# Laezy Dashboard

An Angular app, hosted on your web Pi at its own domain, for your three Raspberry Pis and the websites they host:

- **Every Pi at a glance:** online or not, temperature, load, memory, disk, uptime, pending updates, power warnings, and each service's state (`nfc-alarm`, `matrix`…) with buttons for its logs and a restart.
- **Deploy with one button.** It runs the Pi's deploy command, and the output streams live into the console at the bottom.
- **Add a new website from a form.** The web server config, git clone, build and HTTPS certificate are all done for you.
- **Websites and the API:** status, response time, days left on the HTTPS certificate, and whether DNS points at your Pi.
- **No more SSH sessions:** a terminal in the browser, services with live logs, a file editor, and a page per website with rollback and a maintenance switch.
- **A small AI on your own Pi:** it explains failed deploys and services, writes a morning summary, and sums up each site's visitors. Nothing leaves your network.
- **Sign-in:** a password plus a 6-digit code from an authenticator app. Every action is written to an audit log.

```
browser ──https──▶ nginx on the web Pi ─┬─ /        Angular app (web/, built into /var/www/<domain>)
                                        └─ /api/    pi-dashboard service (server/, localhost:8765 only)
                                                        │ ssh
                                     ┌──────────────────┼──────────────────┐
                                  web Pi             NFC Pi           matrix Pi
```

## Put it online

**1. Get a domain and point it at your home.** At your registrar, add an **A record** for the domain (or a subdomain like `dash`) pointing to the same public IP as `amaypy.duckdns.org`. Ports 80 and 443 already reach the web Pi, because your other sites use them.

> A subdomain of a domain you already own, such as `dash.amaykadakia.com`, works too and costs nothing.

**2. Push this repo to GitHub** from your PC:

```powershell
cd C:\Users\amayk\code\dashboard
git add -A
git add --chmod=+x deploy.sh deploy/install.sh server/remote/add-site.sh server/remote/site-deploy.sh
git commit -m "Laezy Dashboard"
git push
```

**3. Install it on the web Pi.** SSH in and run the installer. It asks questions, so use a real terminal:

```bash
git clone https://github.com/kadakiaamay02/dashboard.git ~/dashboard
cd ~/dashboard && bash deploy/install.sh --domain dash.example.com --email amaykadakia@gmail.com
```

The installer goes through these steps (it's safe to run again):

1. Sets up Python for the API.
2. Creates your login. It shows a QR code: scan it with Google Authenticator, 1Password, Authy or similar, and type the code it shows.
3. Gives the web Pi an SSH key and copies it to the other two Pis. It asks each Pi's password once.
4. Starts the API as the `pi-dashboard` service. It listens on localhost only and starts on boot.
5. Sets up nginx for the domain, gets the HTTPS certificate, and builds and publishes the app.

Then open `https://your-domain` and sign in.

If DNS wasn't pointing at the Pi yet, the site still goes up on plain http. Press **Get HTTPS** on its row once DNS has updated.

## Check these on first sign-in

On a Pi's card, open **⋯ → Settings…** to change any of these:

| Pi | What to check |
| --- | --- |
| **LED matrix** | Its host is `matrix.local`. If the card says the Pi didn't answer, put in its IP address and run `ssh-copy-id laezy@<ip>` on the web Pi. |
| **Web server** | The deploy command is a guess (`cd ~/Unifi-API && ./deploy.sh`). Set it to what you run to update the API, and add the API's service name under *Services to watch*. |
| **LED matrix** | The deploy command is a guess too (`cd ~/display && ./deploy.sh`). |

The installer adds the dashboard itself to the websites list. Add your fourth site with **+ Add website → Track a site that's already live**.

## Installing system updates

When a Pi card shows **N updates**, click it, or use **⋯ → Install updates…**. In the live console, the dashboard then:

1. refreshes the package lists and shows what will change, including anything that would be removed
2. installs everything (`apt full-upgrade`), waiting if the Pi is already updating itself
3. keeps any config file you've changed; the new default is saved next to it as `<file>.dpkg-dist`
4. tells you when a restart is needed for kernel or firmware updates; the card then shows **Restart needed** with a **Reboot now** button

Updates can take several minutes, longer on a Pi Zero. Deploys to that Pi wait until the update is finished.

**Automatic security updates:** **⋯ → Turn on automatic security updates…** installs `unattended-upgrades` on that Pi. Security updates then install by themselves once a day. Other updates still wait for **Install updates**. The Pi never restarts by itself: when an update needs a restart, the card and the morning summary say so. It never runs `autoremove`, which on Raspberry Pi OS can take desktop parts with it. The card shows **auto updates** while it's on.

## Uptime

Every check (every 30 seconds) is kept for 35 days in `server/logs/uptime.db`. The sites table shows the last 30 days as a strip: green is all up, amber some downtime, red more than 1% down, grey no checks. A site's page has the **Uptime** card: the percentage, the average response time, a response-time chart (24 hours, 7 days or 30 days) and the list of outages. An outage is two or more failed checks in a row, so one slow answer doesn't count. The morning summary mentions any site that was down the day before.

## Settings

**Settings** in the header has four parts.

### Notifications

Turn them on from your phone. On an iPhone, first add the dashboard to the Home Screen (Share › Add to Home Screen), then open **Settings › Notifications** from there. Each device that turns them on gets them. You choose what's worth one:

- a website goes down (after two failed checks in a row, about a minute) and when it's back
- a Pi goes offline, or a service fails
- a deploy fails, or an auto-deploy is rolled back
- a certificate has under 14 days left (once a day at most, between 9 and 9)
- a nightly backup fails

Tapping one opens the dashboard; for a down site or a failed service it opens **Fix it** on it. It's standard Web Push: the keys are made on the Pi and kept in `server/data/push.json`.

### Auto-deploy

When you push to a repo's main branch, every site and Pi built from that repo deploys by itself. A website is checked afterwards; if it answered before the deploy and doesn't now, it's rolled back to the version before and you get a notification. Pi apps check themselves (Unifi-API's `deploy.sh` does).

To set it up, add a webhook to each repo on GitHub (**Settings › Webhooks › Add webhook**). The settings page shows what to paste: the URL (`https://<your domain>/api/hooks/github`), content type `application/json`, the secret, and "Just the push event". Deliveries without the right signature are refused.

The dashboard finds each site's and Pi's repo from its folder's git remote. A Pi's is found from the folder its deploy command `cd`s into. If it can't find one, set `"repo": "owner/name"` on that site or Pi in `config.json`. Each can be switched off. A push while that site or Pi is busy waits until it's free. **Recent pushes** lists what each push started.

### Backups

Every night (03:30 by default) each Pi is backed up onto a USB drive plugged into the web Pi. A backup is the same file `deploy/migrate/backup.sh` makes: the settings, websites, certificates, your home folder and safe copies of the databases. So `restore.sh` can rebuild a Pi from it on a fresh card. The dashboard streams it over SSH straight onto the drive; nothing is written to the Pi's own card. The last 7 per Pi are kept; when the drive gets full, the oldest goes first.

Setting up the drive: plug it in, then **Find USB drives**. **Use this drive** mounts it at `/mnt/pi-backups`, now and after every restart (with `nofail`, so the Pi still starts without it). **Erase and format…** makes it ext4 first; you type ERASE to confirm. The system's own disk is never offered. FAT32 drives can't hold files over 4 GB; ext4 or exFAT can.

Each Pi card shows when it was last backed up. A failed backup, or none for 2 days, shows on the card, in the morning summary and as a notification.

### Sign-in

**Add a passkey** on each phone or computer you use. The device asks for Face ID, a fingerprint or its PIN and keeps the passkey. After that, **Sign in with a passkey** works there instead of the password and code. A passkey only works on the dashboard's own address, so a fake site can't use it. The password and code always work too.

**Signed in now** lists every device that's signed in, with its address and when it was last seen. Sign any of them out, or all but this one, which is worth doing if a phone is lost.

### Wall frame

A screen in a room that shows the time, each Pi, each website with its last 30 days, and anything that needs attention. When nothing does, it shows the morning summary. It's made for a 10.1" 1280×800 screen in landscape, such as Waveshare's 10.1" IPS HDMI touch display, and scales to fit other screens. On a strip of a screen, such as Waveshare's 9.3" 1600×600, it switches to three columns; pick that screen in Settings when you make the key, so the setup command also sets its resolution. A 3D-printable case for both screens is in `deploy/frame/case/`.

1. Plug the screen into a Pi with **Raspberry Pi OS with desktop** (Bookworm or newer). A Pi 4 with 2 GB is plenty.
2. Under **Settings › Wall frame**, press **Make a frame key**. It shows a command once.
3. Run that command on the frame's Pi as your normal user, then `sudo reboot`.

From then on the Pi signs in to the desktop by itself and opens the frame full screen. If the browser closes, it opens again. It also restarts once a day, and after a power cut it comes back by itself. Set **Night** hours to turn the screen off: the Pi checks every minute and switches the HDMI output off and on with `wlr-randr`. Its log is `~/.config/laezy-frame/frame.log`. To undo it, run the same command with `--remove` in place of the key at the end.

A frame key can only read the frame's summary, which has names and figures but no addresses, logs or settings. It can't deploy, restart, fix or open anything. Tapping a problem shows its details. **Remove** a key and that screen goes blank within a minute. The key travels after the `#` in the frame's address, so it never shows up in the web server's logs. Any browser works as a frame too: open the address shown with the key.

## Adding another Raspberry Pi

Press **+ Add a Raspberry Pi**, the dashed card after your Pis.

1. Enter a name, its IP address and its user name.
2. Copy the one-line command shown in the dialog and paste it once in a terminal on the new Pi. It adds the dashboard's SSH key, which is public, not a password.
3. Press **Test connection**. It says in plain words whether the dashboard can log in, and whether the user has passwordless sudo for restarts and reboots.
4. Add the Pi's deploy command and the services to watch, then press **Add Pi**.

To take a Pi off the dashboard, use **⋯ → Settings… → Remove**. Nothing on the Pi changes.

## Working on a Pi without logging in

Each Pi card has three buttons:

| Button | What you get |
| --- | --- |
| **⌨ Terminal** | A full shell on the Pi in the browser (`htop`, `nano` and colours work). Closing the tab doesn't end it: come back within 15 minutes and it reconnects. On a phone, a key bar adds Esc, Tab, Ctrl and the arrows. |
| **⚙ Services** | Every systemd service, with failed ones first. Start, stop, restart, choose whether it starts at boot, and **Logs** to follow its journal live. ★ puts a service on the Pi's card. Stopping SSH, the web server or the network asks you twice. |
| **📁 Files** | Browse folders, edit text files (Ctrl+S saves), upload and download. Turn on **sudo** for system files such as `/etc`. Every save keeps the previous version (the last 10, in `~/.pi-dashboard-backups` on the Pi), and **History** puts one back. If the file changed on the Pi while you were editing, you're asked before it's overwritten. |

The service chips on a card open their log live too.

## Managing a website

**Versions:** every deploy gives a site the next version number (0.0.1, 0.0.2, …) and publishes `version.html` with it, the deploy time and the commit, plus `version.json` for scripts: `https://<site>/version.html`. Only a deploy that worked uses up a number. A rollback brings back the earlier page, so it always shows what's live. The count is kept in `/var/www/<site>/.version`; to jump ahead, put a number there (`echo 1.0.0 | sudo tee /var/www/<site>/.version`) and the next deploy is 1.0.1. A site's own `version.html`, if it has one, is replaced. Proxy sites (an app behind the web server) don't get one, since the app serves every page.

Click a site's name in the websites list (the ↗ next to it opens the site itself). Its page shows:

- **Status:** response code, HTTPS days left and which names the certificate covers, DNS, and whether `www.` redirects
- **Code:** the version and the commit that's live, and **Check for updates** to see if GitHub has newer commits
- **Files:** the published folder, the source folder and the web server config, each opening in the file editor
- **Logs:** **Watch live** follows the visits or error log
- **Recent deploys** from `~/.site_deploy.log`

And buttons for:

| Button | What it does |
| --- | --- |
| **Deploy** | Same as the list. Each deploy keeps the previous 3 versions next to the site. |
| **Roll back** | Puts a kept version live in one swap. The version it replaces is kept too, so you can switch back; the next deploy goes forward again. |
| **Maintenance page** | Visitors see a “Back soon” page while your site is kept aside. Deploys still update it. **Go live again** swaps it back. |
| **Renew HTTPS** / **Get HTTPS** | Renews or requests the Let's Encrypt certificate. |
| **Add www + redirect** | Adds `www.<domain>` to the web server and the certificate, and redirects it to the bare domain. Add a DNS record for `www` first. |
| **Delete from the Pi** | Type the domain to confirm. Removes the web server config and certificate, moves the published files to `~/.pi-dashboard-backups/deleted-sites/`, and leaves the source code. |

### Searching a site's logs

**Explore** next to a site's logs opens a search page for its visits or its errors, a bit like Splunk:

- **Search** with plain words or fields: `status=404`, `status=5xx`, `path=/blog*`, `ref_host=linkedin.com`, `-bot`, `probe` (hacking attempts), `status>=400 -probe`, `"resume.pdf"`. Every term must match. `-` or `!=` leaves things out, `*` is a wildcard, and `a,b` means either. The **?** button lists the fields and some examples.
- **Time range** from the last 15 minutes up to 30 days. Older days come from the rotated log files, including the gzipped ones.
- **Timeline** of requests split by status (or errors by severity). Hover a bar for the numbers, click it to zoom into that stretch of time, and click a legend entry to show only that status.
- **Top values** for each field: pages, IP addresses, where visitors came from, browsers, systems. Click a value to search for it, or **−** to leave it out.
- **Lines**, newest first. Click one to see every field, with + and − buttons to add each one to the search.

The search runs on the Pi (`server/remote/logquery.py`), so only the results travel. When several sites share one log, lines from your other sites are left out when the log names the site; otherwise the page says so. The URL keeps the search, so you can bookmark one.

## The assistant (a local AI)

A small open-source model runs on the web Pi through [Ollama](https://ollama.com). It only writes about text the dashboard hands it, such as a log or a list of facts. It never runs commands or makes decisions, and nothing is sent to an outside service.

**Set it up:** press **Set up** on the Assistant card at the top of the dashboard. On the web Pi, `server/remote/ai-setup.sh` then:
- installs Ollama and downloads `qwen3.5:2b` (about 2.7 GB, once)
- limits it so your websites stay quick: it listens on the Pi only (127.0.0.1), uses at most 3 of the 4 cores and 4 GB of memory, runs at low priority, and unloads after 5 idle minutes
- tests it and shows how fast it writes

**What it does:**

| Where | What you get |
| --- | --- |
| **Console** | When an action finishes, **✦ Explain** (or **✦ Summarise**) says what happened and what to try next. Long logs are trimmed to the lines that matter first. |
| **Services** | **✦ Explain** on a failed service reads its recent log and says why it stopped. |
| **Assistant card** | A summary written every morning at 7: problems first (Pis offline, failed services, sites down, certificates expiring, failed deploys), then the alarm's night from the NFC reader's activity log, then what's fine. **Show the facts it used** lists exactly what it was given. At 9 it also comes out of the receipt printer; **Print** sends it again. |
| **Website pages** | **✦ Summarise visitors** counts the last 24 hours or 7 days from the access log: people, page views, bots, hacking probes, top pages, where visitors came from, missing pages. Then it writes a few sentences. IP addresses never leave the Pi. |
| **LED matrix** | A short line about each plane, like “Off to Doha on a Dreamliner”, written by your API (see below). |

Answers take a while on a Pi: up to a minute for the first one while the model loads, then a few words a second. The model is small, so check commands before you run them.

**Settings** (optional, in `server/config.json`):

```json
"ai": { "model": "qwen3.5:2b", "digest_hour": 7, "digest_email": "",
        "print_hour": 9, "print_url": "http://127.0.0.1:5000/notes/print", "print_width": 32 }
```

- `model`: any model from [ollama.com/library](https://ollama.com/library). **Change model** on the card downloads it and switches. `qwen3.5:0.8b` is fastest. `qwen3.5:4b` is smarter, so it picks fixes more reliably, but it writes at about half the speed and needs an 8 GB Pi; for it the memory cap goes up to 6 GB by itself. Models of 6B and up are refused: they don't fit next to the websites.
- `digest_hour`: when the morning summary is written. `null` turns it off.
- `digest_email`: also email it to this address, using the Pi's `mail` command like your deploy emails.
- `print_hour`: when the summary goes to the receipt printer, through your API's `/notes/print` (it runs on the same Pi). The receipt has just the date and the summary; the facts are only printed on days the AI couldn't write one. If it's not written yet, it's written first. It prints once a day, only between `print_hour` and 3 hours later, so a restart in the evening doesn't print a morning summary. If the printer is off or out of paper, it tries again every 10 minutes, up to 4 times; the card shows **didn't print**, and hovering it shows why. `null` turns it off.
- `print_width`: characters per line on the receipt. 32 fits 58 mm paper; use 48 for 80 mm paper.

**Remove** on the card stops Ollama and deletes the models.

### Fix it

When something the dashboard can fix goes wrong, it's listed under **Needs attention** on the dashboard, with a **Fix it** button. Failed services on a Pi's Services page have one too.

**Fix it** looks on the Pi first (the service's log, what's holding a port, a web server config test, how much disk space could be freed) and then shows you what it would do and the exact commands. **Nothing runs until you press Fix it in that box.** Afterwards it checks whether the problem is gone and says so in the console.

The fixes are a fixed list, written in `server/fixes.py`:

| Problem | Fixes it can offer |
|---|---|
| A service failed | Restart it · start it and turn it on at boot · stop the service holding its port (e.g. nginx on port 80 when Apache needs it), then start it |
| A website is down | Start its web server · roll back to the previous version, when the site errors on the Pi itself |
| HTTPS certificate expiring or missing | Renew it · get a new one · turn automatic renewal back on |
| Disk nearly full | Empty the apt download cache and trim the system log to 200 MB |
| Pi needs a restart after updates | Restart the Pi |
| Your API isn't answering | Run its deploy command |

Plain rules decide which fixes make sense. A restart isn't offered when the config test fails, for example, because it would fail too. The AI then picks one, or none, and says why in a sentence. It can only choose from that list, and the commands are built by the dashboard, never written by the AI. Without the AI, the dashboard suggests the likeliest fix itself and says so.

If nothing on the list fits (a typo in a config file, a DNS or power problem), it says so and explains what it found.

### Flight captions on the LED matrix

Your API (`Unifi-API/app.py`) asks the same model for one line about each plane overhead, using only facts it already has: airline, aircraft, route, altitude, distance left. The line is checked before the matrix shows it, and it's dropped if it's too long, has symbols, or mentions a number or place that isn't in the facts. When there's no caption, the matrix shows its usual numbers. On the matrix, the caption scrolls in place of the V/R row.

Captions are written in the background, at most 30 an hour, and not between 10 PM and 6 AM. You can change this in the API's `.env` (all optional):

```
AI_CAPTIONS=1
AI_MODEL=qwen3.5:2b
CAPTIONS_PER_HOUR=30
CAPTION_QUIET_HOURS=22-6
```

To see what it's been writing and why a plane has no caption, open `/caption-status` on your API.

## Moving the web Pi to a new OS

The assistant needs 64-bit Raspberry Pi OS. To move the web Pi from 32-bit, use the two scripts in `deploy/migrate/`:
- `backup.sh` runs on the old system. It changes nothing, and packs everything that can't be reinstalled into one file.
- `restore.sh` runs on the freshly flashed 64-bit system. It reinstalls the programs, puts everything back, rebuilds the Python environments and Node, and checks every site answers like before.

Your old card stays untouched as a fallback. The full steps are at the top of each script.

## Updating the dashboard

Push to GitHub, then press **Deploy** on the dashboard's own row. You can also run `bash ~/dashboard/deploy.sh` on the Pi. A deploy:

- pulls and rebuilds the Angular app, and publishes it without downtime
- updates Python packages if `server/requirements.txt` changed
- restarts the API if anything in `server/` changed; the page reconnects by itself

## Login and security

| Task | Command (on the web Pi, in `~/dashboard/server`) |
| --- | --- |
| Change password | `.venv/bin/python manage.py password` |
| New phone / authenticator | `.venv/bin/python manage.py 2fa` |
| See who did what | `cat logs/audit.log` |

These also sign out every browser.

- The API runs on `127.0.0.1` and is reachable only through nginx. It refuses to answer for any domain but its own.
- After 5 wrong sign-ins from one address, that address is locked out for 15 minutes. Each authenticator code works only once.
- The session cookie is HTTPS-only, HttpOnly and SameSite=Strict, and changes need a header other sites can't send. A page you visit elsewhere can't trigger a deploy or a reboot.
- Sessions last 12 hours. Search engines are asked not to index the site.
- Each sign-in is listed under **Settings › Sign-in**, and any can be signed out from there.
- `/api/hooks/github` and `/api/frame…` are the only addresses open without signing in. The webhook only acts on a delivery signed with the webhook secret, and the frame needs a frame key and can only read its summary.
- `server/config.json`, `server/auth.json`, `server/logs/` and `server/data/` are git-ignored and stay on the Pi.

## Adding a website

1. At your registrar, point `@` and `www` at your public IP. The dashboard's add form shows it.
2. Press **+ Add website**, enter the domain, choose what it is (Angular app, static HTML, or an app on a local port), and optionally paste the GitHub repo.
3. Press **Set it up**. On the web Pi, `server/remote/add-site.sh` then:
   - clones the repo
   - creates `/var/www/<domain>/public_html`
   - writes the nginx config (Apache and Caddy work too) and tests it before reloading; a rejected config is removed again, so your other sites can't go down
   - gets the HTTPS certificate
   - runs the first build

Site deploys run `server/remote/site-deploy.sh`. It pulls the code, runs `npm ci` only when `package.json` changed, builds, publishes in one swap, and checks the site answers. A failed build leaves the live site untouched.

## Working on it locally

You need Node and Python on your PC.

```powershell
cd server; python -m venv .venv; .venv\Scripts\pip install flask qrcode
.venv\Scripts\python manage.py setup      # a local login, stored in server\auth.json
.venv\Scripts\python app.py               # API on http://localhost:8765
cd ..\web; npm install; npm start         # app on http://localhost:4200, /api is forwarded to the API
```

## Files

| Path | What it is |
| --- | --- |
| `web/` | The Angular app: `dashboard`, `assistant`, `ai-answer`, `site-logs`, `pi-card`, `sites-table`, `site-page`, `terminal`, `services-page`, `files-page`, `console`, `add-site`, `edit-pi`, `login` |
| `server/app.py` | The API: status polling every 30 s, actions, live output streaming |
| `server/streams.py` | Browser terminals and live logs (an SSH session per tab, streamed to the page) |
| `server/fixes.py` | Fix it: the problems it can fix, the fixed list of fixes, and asking the model to pick one |
| `server/uptime.py` | Uptime history: every check, per day, and the outages |
| `server/push.py` | Phone notifications: who gets them, and when a problem is worth one |
| `server/autodeploy.py` | Deploy on push: the webhook's signature and which sites and Pis a repo deploys |
| `server/backups.py` | Nightly backups onto the USB drive |
| `server/sessions.py` | Signed-in devices |
| `server/frame.py` | Frame keys and night hours for the wall frame |
| `deploy/frame/setup-frame.sh` | Sets up a Pi as the wall frame (the dashboard serves it with its address filled in) |
| `server/ai.py` | Talks to the local model: one answer at a time, log trimming, the prompts |
| `server/auth.py`, `server/manage.py` | Password and authenticator login |
| `server/remote/` | Scripts streamed to the Pis over SSH: `status.py`, `services.py`, `files.py`, `apt-upgrade.sh`, `add-site.sh`, `site-deploy.sh`, `site.py`, `site-action.sh`, `ai-setup.sh`, `digest.py`, `visitors.py`, `logquery.py`, `fixcheck.py`, `auto-updates.sh`, `usb-drive.sh` |
| `deploy/install.sh` | One-time install on the web Pi |
| `deploy.sh` | Updates the dashboard itself |
