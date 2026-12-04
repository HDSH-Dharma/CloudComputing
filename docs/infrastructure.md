# Infrastructure runbook

Steps that need account access and cannot be done from the repo. Do them once, in order.

## 1. Supabase project
1. Create a project (region: Singapore `ap-southeast-1`). Save the DB password in a password manager.
2. Authentication → Providers → Email: enabled. URL configuration → Site URL `https://<your-domain>`, redirect `https://<your-domain>/auth/callback`.
3. Locally: `supabase login`, `supabase link --project-ref <ref>`, `supabase db push --remote` (applies `supabase/migrations`, **not** the seed).
4. Secrets: `supabase secrets set --env-file supabase/functions/.env` (GEMINI_API_KEY, TELEGRAM_BOT_TOKEN, CORS_ORIGINS, GEMINI_MODEL).
5. `supabase functions deploy`.
6. Generate DB types when the schema changes: `pnpm db:types` (local) or `supabase gen types typescript --linked`.

## 2. Domainesia VPS (CloudPanel)
1. CloudPanel → Add Site → **Node.js** site, domain `<your-domain>`, Node 22, app port `3010` (3000 is taken on our VPS; must match `ecosystem.config.cjs`). This creates a site user and the Nginx reverse proxy.
2. SSL/TLS → Let's Encrypt certificate (after the domain's A record points to the VPS IP in Domainesia DNS).
3. **Dedicated SSH user for deploys** (do not use the site user for CI):
   CloudPanel → Sites → `<your-domain>` → **SSH/FTP** → **Add SSH User**, e.g. `cc-deploy`, with a generated password.
   Create the deploy key on your laptop and add the **public** key to that user (CloudPanel SSH Keys, or its `~/.ssh/authorized_keys`):
   ```bash
   ssh-keygen -t ed25519 -f ~/.ssh/filamentiq_deploy -N "" -C "github-actions-deploy"
   ssh -i ~/.ssh/filamentiq_deploy cc-deploy@<vps-ip>
   ```
   The **private** key (`~/.ssh/filamentiq_deploy`) goes only into the GitHub secret `VPS_SSH_KEY`.
4. As the deploy user, check Node is on PATH, then set up the app (PM2 runs under this user):
   ```bash
   node -v && npm -v          # if missing: install nvm + `nvm install 22` for this user
   git clone https://github.com/HDSH-Dharma/CloudComputing.git <app-dir>
   npm i -g pm2 && corepack enable
   nano ~/filamentiq.env      # NEXT_PUBLIC_SUPABASE_URL, NEXT_PUBLIC_SUPABASE_ANON_KEY (see .env.example)
   chmod 600 ~/filamentiq.env
   cd <app-dir> && pnpm install --frozen-lockfile && pnpm build
   # only once apps/web exists:
   pm2 startOrReload ecosystem.config.cjs --env production && pm2 save && pm2 startup
   ```
   `<app-dir>` must be writable by the deploy user (e.g. inside its home, or the site's `htdocs/<your-domain>/app`); put the same path in `VPS_APP_DIR`.

## 3. GitHub
**Environment `production`** (Settings → Environments) with these secrets:

| Secret | Value |
|---|---|
| `SUPABASE_ACCESS_TOKEN` | supabase.com → Account → Access tokens |
| `SUPABASE_DB_PASSWORD` | project DB password |
| `SUPABASE_PROJECT_REF` | project ref |
| `GEMINI_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET` | API keys and the Telegram webhook secret (synced to Edge Function secrets on deploy) |
| `VPS_HOST` | VPS IP address (works before DNS is ready) |
| `VPS_USER` | the dedicated SSH user, e.g. `cc-deploy` (not the site user) |
| `VPS_PORT` | SSH port, usually `22` |
| `VPS_SSH_KEY` | private key `~/.ssh/filamentiq_deploy` |
| `VPS_APP_DIR` | absolute path of `<app-dir>` |

Variables: `CORS_ORIGINS` (e.g. `https://<your-domain>,http://localhost:3000`), optional `GEMINI_MODEL`.

**Branch protection** for `main` (Settings → Rules → Rulesets, or `gh` CLI):
- Require a pull request, 1 approval, dismiss stale approvals, require review from Code Owners
- Require status checks: `Typecheck, test, build`, `Deno check Edge Functions`, `Validate Supabase migrations`, `Secret scan`
- Block force pushes and deletions
- Settings → Code security: enable secret scanning + push protection, Dependabot alerts

```bash
gh api -X PUT repos/HDSH-Dharma/CloudComputing/branches/main/protection --input - <<'JSON'
{
  "required_status_checks": { "strict": true, "contexts": ["Typecheck, test, build", "Deno check Edge Functions", "Validate Supabase migrations", "Secret scan"] },
  "enforce_admins": false,
  "required_pull_request_reviews": { "required_approving_review_count": 1, "dismiss_stale_reviews": true, "require_code_owner_reviews": true },
  "restrictions": null,
  "allow_force_pushes": false,
  "allow_deletions": false
}
JSON
```

## Secrets hygiene
- Browser only ever gets the **anon** key. Service role key: monitoring worker / Telegram bot only.
- Gemini and Telegram keys live only in Supabase Edge Function secrets and GitHub `production` environment.
- If a key leaks: rotate it at the provider first, then update GitHub + `supabase secrets set`.

## LAN camera and monitoring worker

Run `apps/worker/filamentiq_worker.py` on a machine on the printer's LAN. A cloud VPS cannot normally route to a private phone address, so the worker needs local network access to DroidCam and outbound HTTPS access to Supabase and Google AI. Install Python 3.10 or newer, then:

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\Activate.ps1
pip install -r apps/worker/requirements.txt
cp apps/worker/.env.example apps/worker/.env
```

Set the Supabase URL, service-role key, Gemini API key, and Telegram bot token in `apps/worker/.env` (do not commit it). Set `PRINTER_IDS` to your own printer ID(s): the worker uses the service role, which bypasses RLS, so it refuses to start without this filter. Every hour it deletes snapshots (files and rows) and telemetry of those printers older than `RETENTION_DAYS` (default 7). Set each printer's DroidCam stream URL from the Printers page; its phone IP varies by LAN and is intentionally not hard-coded. For a Bambu LAN printer, select the `bambu` API type, enter its LAN IP as an `http://` Base URL, save its LAN access code as the API key, and provide the printer serial number. Apply pending migrations with `pnpm dlx supabase db push --remote`. The worker needs to run on a computer that can reach the printer and camera over the LAN. Run `python apps/worker/filamentiq_worker.py`. The worker supports OctoPrint, Moonraker, and Bambu LAN MQTT telemetry; Bambu local MQTT uses TLS on port 8883 and the LAN access code. It stores snapshots and normalized telemetry with the service role, uses affine ECC registration before pixel-difference scoring, and sends selected frame pairs to Gemini Vision on motion triggers or the configured schedule. It sends Telegram warnings for confident Gemini warnings and supports optional snapshot delivery (all snapshots, warning-only, every Gemini analysis, or no photos) with an optional telemetry summary. Telegram photo mode `all` sends a photo at each worker poll and can generate frequent messages. The worker never controls or stops printers.

The Overview tab shows a direct DroidCam preview in the browser. The browser device must be able to reach the phone over the LAN. Live Monitoring can control the local worker using its small HTTP control endpoint: set `MONITOR_CONTROL_TOKEN` to a random private value and add the exact website origin to `MONITOR_CONTROL_ALLOWED_ORIGINS` in `apps/worker/.env`. Keep `MONITOR_CONTROL_HOST=127.0.0.1` when the browser and worker run on the same computer. If they run on different computers, bind to a private LAN interface and use firewall rules; do not expose the endpoint to the public internet. The worker starts monitoring right away, so a restart during a print does not silently stop alerts; set `MONITORING_START_PAUSED=true` to wait for Start instead. Run `python apps/worker/filamentiq_worker.py`, open Live Monitoring, enter `http://127.0.0.1:8765` and the same control token, then use Start or Pause. The webpage saves the control token in that browser's local storage. The helper process must be started once (or configured as an OS background service); a browser page cannot launch a program on the computer. If no control token is configured, the worker keeps the previous behavior and monitors active printers automatically.

### Telegram setup

Deploy `telegram-webhook` with JWT verification disabled by the checked-in Supabase config. Set `TELEGRAM_BOT_TOKEN` and a random `TELEGRAM_WEBHOOK_SECRET` as Supabase Function secrets, deploy the function, then register `https://api.telegram.org/bot<TOKEN>/setWebhook` with JSON fields `url` set to `https://<PROJECT_REF>.supabase.co/functions/v1/telegram-webhook` and `secret_token` set to the same webhook secret. Keep the bot token in the worker's private `.env` as well so it can send alerts/photos. Apply the Telegram preferences migration before using the controls in the Telegram tab. Set `NEXT_PUBLIC_TELEGRAM_BOT_USERNAME` in `apps/web/.env.local` to the bot username (without `@`) so the linking UI can link directly to it.
