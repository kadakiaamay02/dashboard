# Pi Dashboard

One page on your PC for your three Raspberry Pis and the websites they host:

- **See every Pi at a glance:** online or not, temperature, load, memory, disk, uptime, pending updates, power warnings, and the state of each service (`nfc-alarm`, `matrix`…).
- **Deploy with one button.** It runs the Pi's deploy command over SSH, and the output streams live into the console at the bottom.
- **Add a new website from a form.** No scripting: web root, nginx/Apache/Caddy config, git clone, first build and HTTPS certificate are all done for you.
- **Watch the websites and the API:** HTTP status, response time, days left on the HTTPS certificate, and whether DNS points at your Pi.

It runs on your PC and only answers to `localhost`. Nothing is installed on the Pis: the helper scripts in `remote/` are sent over SSH each time they run.

## Start it

```powershell
cd C:\Users\amayk\code\dashboard
.\setup-ssh-keys.ps1        # one time only: asks for each Pi's password once
.\start-dashboard.ps1       # opens http://localhost:8765
```

The first start creates `config.json` from `config.example.json`, which already has your three Pis and websites. `config.json` is git-ignored, so your edits stay local.

## Check these on first run

Open **⋯ → Settings…** on a Pi card to change any of these. Changes save to `config.json`.

| Pi | What to check |
| --- | --- |
| **LED matrix** | Its host is `matrix.local`. If the card says the hostname wasn't found, put its IP address in instead. |
| **Web server** | The deploy command is a guess (`cd ~/Unifi-API && ./deploy.sh`). Set it to whatever you run to update the API. Add the API's service name to *Services to watch* if it runs under systemd. |
| **LED matrix** | The deploy command is a guess too (`cd ~/display && ./deploy.sh`). |
| **NFC alarm** | Already matches your `deploy.sh`. |

Only three of your four sites are listed. Add the fourth with **+ Add website → Track a site that's already live**.

## Deploying

- **A Pi:** press **Deploy** on its card. You'll see the exact command first. While a deploy runs, the button is locked so two deploys can't overlap.
- **A website:** press **Deploy** on its row. It runs `remote/site-deploy.sh`, which:
  1. pulls the latest code in `~/<domain>` on the Pi
  2. runs `npm ci` only if `package.json` changed, then `ng build --configuration production`
  3. publishes to `/var/www/<domain>/public_html` in one swap, so visitors never see a half-copied site
  4. checks the site answers, and puts the previous version back if it doesn't

  A failed build leaves the live site untouched. Edits made directly on the Pi block the deploy, so they can't be overwritten.

  If a site already has its own deploy script (like the one for shivanishaha.com that emails you), use **Track a site that's already live** and enter that script as the custom deploy command.

Every action is saved as a text file in `logs/`.

## Adding a new website

1. **Point the domain at your Pi first.** At your registrar, add an **A record** for `@` and one for `www`, both pointing to your public IP. The dashboard header shows this IP, read from `amaypy.duckdns.org`.
2. Press **+ Add website**, enter the domain, choose what it is (Angular app, static HTML, or an app on a local port), and optionally paste the GitHub repo.
3. Press **Set it up**. On the web Pi, `remote/add-site.sh` then:
   - clones the repo to `~/<domain>`
   - creates `/var/www/<domain>/public_html` with a "coming soon" page
   - writes the web server config for whichever server you run (nginx, Apache or Caddy), with deep-link support for Angular routes and hidden files like `.git` blocked
   - tests the config before reloading; if the server rejects it, the config is removed again so your other sites can't go down
   - gets a Let's Encrypt certificate and turns on the http→https redirect (it installs certbot the first time if needed)
   - runs the first build and deploy

If DNS isn't pointing at the Pi yet, the site is still created on plain http. Press **Get HTTPS** on its row once DNS is ready.

**Private repos:** the Pi clones with its own GitHub access. If cloning fails, add a deploy key for that repo on the Pi.

## Requirements on the Pis

- SSH enabled, and your PC's key added (`setup-ssh-keys.ps1` does this).
- Passwordless `sudo` for your user. This is the Raspberry Pi OS default, and restarts, deploys and site setup need it.
- `python3`, which Raspberry Pi OS includes, for the status checks.
- On the web Pi: Node/npm for Angular builds. Node installed with nvm is picked up automatically.

## How it's built

| File | What it does |
| --- | --- |
| `app.py` | Flask server: status polling every 30 s, actions, live output streaming |
| `static/index.html` | The dashboard page |
| `remote/status.py` | Runs on a Pi and reports its health as JSON |
| `remote/add-site.sh` | Sets up a new domain on the web Pi |
| `remote/site-deploy.sh` | Pulls, builds and publishes one website |
| `config.example.json` | Your Pis and sites, copied to `config.json` on first run |

**Safety:** the server listens on `127.0.0.1` only and rejects requests whose `Host` isn't localhost. Every action needs a header that other websites can't send, so a page you visit can't trigger a deploy or a reboot. Domains, branches, service names and links are validated, and every argument sent to a Pi is shell-quoted.

## Troubleshooting

| The card says | Fix |
| --- | --- |
| SSH key not accepted | Run `.\setup-ssh-keys.ps1 <pi-id>` |
| Pi didn't answer | The Pi is off or on another network. Check its IP in UniFi. |
| Hostname not found | Use the IP address instead of a `.local` name |
| This user needs passwordless sudo | On the Pi: `echo "$USER ALL=(ALL) NOPASSWD: ALL" \| sudo tee /etc/sudoers.d/010_$USER` |
| Site **DNS: elsewhere** | The domain's A record points somewhere other than your public IP |

Use another port with `$env:DASHBOARD_PORT=9000; .\start-dashboard.ps1`.
