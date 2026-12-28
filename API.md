# Discord resource publisher

Both Python publishers use the same Supabase Data API ledger. The health endpoint checks HTTP liveness only.

## Server prerequisites

**Keep publishers stopped until sealing and runtime verification are complete.** The trusted owner must revoke bootstrap execution from service_role on the verified ledger, refresh the schema cache and confirm that bootstrap execution is denied and runtime `seen` succeeds with the verified UUID. Keep the bootstrap function installed because the runtime checks its permissions.

Keep bot_history outside exposed schemas and deny direct API table access. Only service_role among API roles should have execution access to public.bot_history_v2. Validate permissions and concurrent reservations separately before enabling sends.

The unique URL covers every topic and both states. A successful reservation must commit before Discord is contacted. A matching attempt UUID is required to confirm or release. Only definite Discord rejections (400, 401, 403, 404, 429) permit release. Timeouts, ambiguous replies and crashes leave the key blocked. If a ledger response is lost, stop and inspect the committed state. Never expire pending rows automatically. With publishers stopped, reconcile against Discord and backups. Mark confirmed deliveries posted and release only when non-delivery is proven.

## Configuration

These are placeholders. Keep actual values in private server environment variables. Use the hosted project origin and a modern server secret key sent in the apikey header only. Public keys and legacy JWT keys are unsupported. Keep the powerful server key isolated from clients, logs and source control.

```dotenv
SUPABASE_URL=https://<project-ref>.supabase.co
SUPABASE_API_KEY=<sb_secret_...>
BOT_API_KEY=<independent-random-bearer-secret>
WEBHOOK_NEWS=https://discord.com/api/webhooks/<id>/<token>
WEBHOOK_AI_AND_ML=https://discord.com/api/webhooks/<id>/<token>
WEBHOOK_JOBS_AND_COLLABORATION=https://discord.com/api/webhooks/<id>/<token>
WEBHOOK_MEMES=https://discord.com/api/webhooks/<id>/<token>
WEBHOOK_PYTHON=https://discord.com/api/webhooks/<id>/<token>
WEBHOOK_DATA_SCIENCE=https://discord.com/api/webhooks/<id>/<token>
WEBHOOK_DATA_ENGINEERING=https://discord.com/api/webhooks/<id>/<token>
WEBHOOK_COMPUTER_VISION=https://discord.com/api/webhooks/<id>/<token>
WEBHOOK_AI_AGENTS=https://discord.com/api/webhooks/<id>/<token>
WEBHOOK_LARGE_LANGUAGE_MODELS=https://discord.com/api/webhooks/<id>/<token>
WEBHOOK_DATASETS=https://discord.com/api/webhooks/<id>/<token>
WEBHOOK_RESOURCES=https://discord.com/api/webhooks/<id>/<token>
```

The legacy main.py search also needs GROQ_API_KEY=<private-search-key>. Both publishers use the verified ledger UUID in history.py automatically. HISTORY_IMPORT_ID is an optional override for a different verified ledger. Supabase rejects a mismatched marker. By default preview only deduplicates within the run.

## Residual limits

- The server secret still carries project-wide service_role privileges. Isolate the project and restrict access to this key.
- A Discord success requires positive decimal string IDs within the unsigned 64-bit range, the requested webhook ID and exact content. Channel ID format is checked, but no independent destination mapping is configured. Missing or transformed content blocks retries even if delivery succeeded. The release policy assumes the listed rejection statuses mean no message was created. A pending claim can require manual reconciliation indefinitely.
- Historical URL equivalence remains heuristic. Redirects and alternate aliases can bypass comparison, and query sorting or tracking removal can merge distinct resources. Database uniqueness covers identical comparison keys only. Separate API workers can start overlapping batches.
- Runtime reads aggregate all keys in one response. Monitor response size and the 30-second read timeout as history grows.

## Deploy with Docker Compose

```sh
docker compose config --quiet
docker compose build
```

### Rollback

Stop triggers and drain the publisher before rolling back application code. Use a compatible release with the same Supabase ledger. Preserve all posted and pending attempts. Verify the ledger before resuming publication.

### Launch and verify

```sh
docker compose up -d --wait
curl -fsS http://127.0.0.1:8000/health
docker compose ps
```

Startup does not trigger publication. Health checks only verify the HTTP
service. Use the API routes below to check progress or publish.
The host port is loopback-only. For remote callers use an HTTPS reverse
proxy or an SSH tunnel. Keep one replica and one worker. Wait for the
current batch to finish before updating with `docker compose up -d --build --wait`.
Route HTTP traffic to port 8000.

## Run without Docker

Use the same Python interpreter for Uvicorn and the bot. The server starts
`main1.py all --post` with its own interpreter and the project directory as
the working directory. The bot reads its usual webhook configuration.

If dependencies are missing, run `python3 -m pip install -r requirements.txt`
in your chosen environment.

## Start locally

Run these in the same terminal. The key lasts for this shell session.
Keep it private. Restarting with a new key invalidates the previous one.

```sh
export BOT_API_KEY="$(openssl rand -hex 32)"
python3 -m uvicorn api:app --host 127.0.0.1 --port 8000 --workers 1 &
```

## Keyless access

Setting `ALLOW_PUBLIC_POSTING=true` with `BOT_API_KEY` unset makes both
`POST /post-all` and `GET /status` public. Anyone who can reach the URL can
start real Discord posts or inspect progress. A configured key takes precedence.
Without either setting both routes return HTTP 503. Health remains public.
For keyless requests omit the Authorization header in the examples below.

## Check status

```sh
curl -sS -H "Authorization: Bearer $BOT_API_KEY" http://127.0.0.1:8000/status
```

## Publish to all channels

This sends real messages. Call once, then poll the status route.

```sh
curl -sS -X POST -H "Authorization: Bearer $BOT_API_KEY" http://127.0.0.1:8000/post-all
```

HTTP 202 means started. HTTP 409 means a batch is running.
The status route reports the latest run ID, last topic reached, confirmed
post count and failed topics. A failed batch may have published some messages.
HTTP 401 indicates a missing or incorrect bearer token. HTTP 503 indicates
missing server configuration or a launch failure.

Use one server process without auto-reload. Run status and overlap protection
are in memory. Wait for completion before stopping or restarting the server.
Supabase delivery history persists across restarts. Use `fg` and Ctrl-C to
stop the background server in the same terminal.
