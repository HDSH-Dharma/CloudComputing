# FilamentIQ

Cloud-based 3D print monitoring and filament management with AI sensor fusion (Cloud Computing, Group 6).

Team: Flabianos Jason Muljono (0706012410019), Hafizd Dharma Saputra Hardiono (0706012410023), Maverick Effenberg (0706012410062).

Live: https://cc.mav.my.id · New here? Start with [docs/onboarding.md](docs/onboarding.md).

## Team & responsibilities

The split follows the three parts of the system. Each person also owns one slice of the AI.

### Dharma: Infrastructure, database & backend logic
Owns the repo and the foundation everyone builds on. Lives in `supabase/`, `packages/shared/`, `.github/`, `ecosystem.config.cjs`, `docs/`.

- [x] GitHub repo: branch protection, PR rules, secret scanning, CI/CD (GitHub Actions)
- [x] Domainesia VPS: CloudPanel site `cc.mav.my.id`, Node 22, PM2, HTTPS, deploy user
- [x] Supabase: project, CLI, schema migrations, RLS policies, Auth, Storage buckets, Edge Function secrets
- [x] G-code upload and parser (filament length/weight, duration, temperatures, layer height): `gcode-parse`
- [x] Filament ledger: spool registration, weigh-ins, discrepancy vs estimate, cost views
- [x] AI Material Usage Assistant backend: Gemini function calling, DB tools, step limit, result reuse, retries: `assistant-chat`
- [x] Per-user AI quota (`use_assistant_quota`, shared by the assistant and the video demo)
- [x] Video detection demo backend: `monitor-demo` (Gemini Vision on two frames, 20 s timeout)
- [x] Supabase Realtime on every page: open tabs update when the user's data changes
- [x] Phase 4: hardening, RLS audit, deployment fixes; help with chart queries if Flabianos is overloaded

### Maverick: Printer & monitoring pipeline
Owns the sensor-fusion core, since it depends on his physical printer. Lives in `apps/worker/`.

- [x] Printer telemetry adapters for OctoPrint, Moonraker, and Bambu LAN MQTT
- [ ] Secure tunnel from the local printer network to the cloud (Cloudflare Tunnel or Tailscale)
- [x] Polling worker: telemetry + snapshots into Supabase (tables `telemetry`, `snapshots`, bucket `snapshots`)
- [x] Smart Trigger: camera alignment, pixel-difference / SSIM motion scoring, scheduled and motion-based Gemini calls
- [x] Gemini Vision prompt (reference vs current + telemetry) validated against the monitoring result contract
- [x] Telegram bot webhook account linking (`/start CODE`), warning alerts, configurable snapshot delivery, and optional telemetry
- [x] Worker safety: required `PRINTER_IDS`, Gemini key in a header, hourly cleanup of old snapshots/telemetry
- [x] Worker unit tests (pytest) and a Python CI job
- [x] Start/Pause monitoring from the website (local control endpoint with a token) and camera hand-off from the Overview preview
- [ ] Test data: sample G-code, recorded/induced failures, real spool weigh-ins
- [ ] Hardware setup for the final demo

### Flabianos: Frontend & UX
Owns everything the user sees. Lives in `apps/web/`.

- [x] Next.js app shell, Tailwind, auth pages, supabase-js integration
- [x] Pages: G-code upload, spool inventory, post-print weight entry, printer setup
- [x] Dashboard: job totals, remaining inventory, cost calculator
- [x] Recharts: temperature telemetry, estimated vs actual consumption, spend per day/project
- [x] Live monitoring view: latest snapshot, telemetry history, alert log
- [x] Chat UI for the AI Material Assistant
- [x] Video detection demo page (`/monitoring/demo`): motion algorithm in the browser + Gemini every 10 s
- [x] Telegram account linking and notification preferences UI

### Shared interfaces
Agreed contracts live in [`supabase/functions/_shared/contracts.ts`](supabase/functions/_shared/contracts.ts) (imported as `@filamentiq/shared`): table/view/RPC/bucket names, storage paths, the monitoring JSON (`status: normal | warning`, `confidence`, `reason`), G-code metadata, and API request/response schemas. Reference: [docs/backend.md](docs/backend.md). Changes to it are announced in the PR.

### Phases
| Phase | Maverick | Dharma | Flabianos |
|---|---|---|---|
| 1. Foundation | Printer API proof of concept, tunnel | ✅ Repo, CI/CD, VPS, schema, RLS, Auth | App shell, auth pages, mock data |
| 2. Core features | Polling worker, Smart Trigger | ✅ G-code parser, ledger logic | Upload, inventory, weight-entry pages |
| 3. AI & alerts | Gemini Vision, Telegram alerts | ✅ Function-calling assistant | Dashboard charts, monitoring view, chat UI |
| 4. Integration & demo | End-to-end failure tests, demo setup | ✅ Hardening, RLS audit, deployment fixes | Polish, responsive fixes, demo flow |

## Architecture

```
Browser (Next.js on Domainesia VPS, PM2) ──supabase-js──► Supabase Postgres (RLS) / Auth / Storage
        │                                                        ▲
        └── POST /functions/v1/gcode-parse ──────────────────────┤  (runs as the user, RLS applies)
        └── POST /functions/v1/assistant-chat ── Gemini ◄─tools──┘
        └── POST /functions/v1/monitor-demo ── Gemini Vision (video demo, frames not stored)
Telegram ──► /functions/v1/telegram-webhook (/start CODE links the chat)
Printer (OctoPrint/Moonraker/Bambu) ──LAN──► monitoring worker ──service role──► telemetry / snapshots / monitoring_events
                                                        └── Gemini Vision (T-10 vs now) ──► Telegram (warning only)
Supabase Realtime (RLS) ──► every open tab: monitoring streams new rows, other pages refresh their data
```

### Realtime

Tables in the `supabase_realtime` publication send each insert or update to the browser, and Realtime checks RLS first, so a user only receives their own rows.

- **Monitoring** (`monitoring-live.tsx`): new `telemetry`, `snapshots` and `monitoring_events` rows go straight into the page state.
- **Every other page** (`live-refresh.tsx`, mounted in the app layout): a change to the user's printers, spools, weigh-ins, G-code, jobs, chats or profile calls `router.refresh()`, so a second tab shows it within about a second. Realtime cannot filter deletes by owner, so deletes show when the tab is opened again.

## Repository layout

```
supabase/
  migrations/              schema, RLS + storage policies, ledger RPCs + reporting views
  seed.sql                 local demo data (demo@filamentiq.local / demo-password-123)
  functions/
    _shared/               code shared by every Edge Function (and re-exported to Node via @filamentiq/shared)
      contracts.ts         Zod schemas + table/bucket/RPC names — the team's shared interface
      gcode/parser.ts      streaming G-code metadata parser (Prusa, Orca, Bambu, Cura, raw)
      ledger.ts            filament math, cost, discrepancy, aggregation
      assistant/           Gemini function-calling loop, tools, retry, result cache
    gcode-parse/           Edge Function: parse an uploaded G-code file
    assistant-chat/        Edge Function: AI Material Usage Assistant
    monitor-demo/          Edge Function: Gemini Vision for the browser video demo
    telegram-webhook/      Edge Function: Telegram bot account linking
apps/
  web/                     Next.js frontend (deployed to the VPS with PM2)
  worker/                  Python LAN worker: camera, printer telemetry, Gemini Vision, Telegram alerts (+ pytest tests)
packages/shared/           `@filamentiq/shared` — import contracts/parser/ledger from Next.js or the worker
tests/                     vitest unit tests (parser, ledger, assistant loop, quota, auth, detection, realtime)
docs/                      backend reference + infrastructure runbook
```

## Getting started

Requirements: Node 22, pnpm 9, Docker (for local Supabase), Supabase CLI, Deno 2 (optional, for `functions:check`).

```bash
pnpm install
pnpm test            # unit tests
pnpm typecheck
supabase start       # local Postgres/Auth/Storage/Edge runtime
supabase db reset    # apply migrations + seed
cp supabase/functions/.env.example supabase/functions/.env   # add GEMINI_API_KEY
pnpm functions:serve
```

Worker tests (Python 3.10+):

```bash
pip install -r apps/worker/requirements.txt pytest
pytest apps/worker
```

CI runs on every PR: typecheck, vitest and build; Deno check of the Edge Functions; ruff and pytest for the worker; a migration reset and SQL lint; and a gitleaks secret scan. Merging to `main` deploys migrations, Edge Functions and secrets to Supabase, then rebuilds the site on the VPS.

- Backend reference for teammates (tables, RPCs, Edge Function contracts): [docs/backend.md](docs/backend.md)
- Infrastructure runbook (Supabase project, VPS/CloudPanel/PM2, GitHub secrets, branch protection): [docs/infrastructure.md](docs/infrastructure.md)
- Team onboarding (setup, PR flow, per-person guide): [docs/onboarding.md](docs/onboarding.md)
- Contribution rules: [CONTRIBUTING.md](CONTRIBUTING.md)

## LAN camera and vision worker

The Overview tab shows the DroidCam stream directly in the browser when that device can reach the camera over the LAN. Live Monitoring displays saved snapshots and telemetry from the worker. To start or pause collection from its page, configure the worker's local control token and website origin as described in [`docs/infrastructure.md`](docs/infrastructure.md); the worker still needs to run on a machine that can reach the printer and camera.

The worker must run on a machine that can reach the printer and optional DroidCam over the local network, and Supabase over the internet. For Bambu LAN MQTT, select `bambu`, enter the printer's `http://` LAN IP as Base URL, its LAN access code as the API key, and its serial number in printer setup. For DroidCam, set the phone's stream URL (commonly `http://PHONE-LAN-IP:4747/video`). Configure `apps/worker/.env` from its example, including the service-role key, Gemini key, Telegram bot token, and `PRINTER_IDS` (your own printer IDs; the worker refuses to start without it, because the service role bypasses RLS). Every hour the worker deletes snapshots and telemetry of those printers older than `RETENTION_DAYS` (default 7). Install the requirements and run `python apps/worker/filamentiq_worker.py`. The worker reads Bambu telemetry over MQTT/TLS port 8883, stores JPEG snapshots and telemetry in Supabase, uses OpenCV ECC motion compensation, and sends scheduled or motion-triggered frame pairs to Gemini Vision. The Telegram tab lets users link their bot chat, select snapshot delivery (all polls, Gemini analyses, confident warnings only, or no photos), and optionally include telemetry. Confident Gemini warnings send a Telegram warning; photos and telemetry follow each user's preferences. Telegram is warning-only and never controls or cancels a print. Set up and deploy the Telegram webhook as described in `docs/infrastructure.md`. The production bot is `@FilamentIQPrintWatchbot`.

No printer at hand? Open **Monitoring → Demo dari video** and pick a printer video: the browser detects motion and stalls, and Gemini classifies frames every 10 s. The video is not uploaded.
