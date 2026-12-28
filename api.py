"""Single-worker FastAPI entry point for the main1.py Discord publisher."""
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path
from threading import Lock, Thread
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

ROOT = Path(__file__).resolve().parent
app = FastAPI(title="Discord resource publisher")
bearer = HTTPBearer(auto_error=False)
lock = Lock()
latest = {"status": "idle"}


@app.get("/health", include_in_schema=False)
def health():
    return {"status": "ok"}


def authorize(credentials: HTTPAuthorizationCredentials = Depends(bearer)):
    key = os.environ.get("BOT_API_KEY")
    if not key:
        if os.getenv("ALLOW_PUBLIC_POSTING", "").lower() == "true":
            return
        raise HTTPException(503, "Publishing disabled. Configure API access on the server.")
    if not credentials or not secrets.compare_digest(credentials.credentials.encode(), key.encode()):
        raise HTTPException(401, "Invalid API key", headers={"WWW-Authenticate": "Bearer"})


# Subprocess exceptions can contain webhook tokens. Only publish known diagnostics.
SAFE_REASON = re.compile(
    r"(?:Discord HTTP [1-5]\d{2}(?: code \d{1,6})?|Discord timeout|Discord connection error|"
    r"Invalid Discord receipt|Missing or mismatched Discord receipt\.)"
    r"(?: \(delivery unconfirmed, retry blocked\))?"
)


def monitor(process):
    # Only expose progress and counts. Never return raw subprocess logs.
    with process.stdout as output:
        for line in output:
            topic = re.fullmatch(r"\[(\d+)/(\d+)\] #([a-z-]+)", line.strip())
            with lock:
                if topic:
                    latest.update(index=int(topic[1]), total=int(topic[2]), topic=topic[3])
                elif limit := re.fullmatch(
                    r"Discord limit scope=(global|user|shared|unknown) format=(json|other) delay=(\d+)",
                    line.strip(),
                ):
                    latest["last_rate_limit"] = {
                        "topic": latest.get("topic"), "scope": limit[1],
                        "format": limit[2], "server_delay_seconds": int(limit[3]) or None,
                    }
                    print(line.strip(), flush=True)
                elif wait := re.fullmatch(r"Discord 429 waiting (\d+)s before retry ([1-3])/3", line.strip()):
                    latest.update(retry_at=int(time.time()) + int(wait[1]) + 1, retry_attempt=int(wait[2]))
                    print(line.strip(), flush=True)
                elif line.strip() == "Discord retry resuming":
                    latest.pop("retry_at", None)
                    latest.pop("retry_attempt", None)
                elif cooldown := re.fullmatch(r"Discord cooldown (\d+)s", line.strip()):
                    latest.update(retry_at=int(time.time()) + int(cooldown[1]) + 1)
                    print(line.strip(), flush=True)
                elif line.startswith("Posted https://discord.com/channels/"):
                    latest["posted"] += 1
                elif line.startswith("FAILED #"):
                    name, _, reason = line.strip()[8:].partition(": ")
                    if name == latest.get("topic") and name not in latest["failed_topics"]:
                        latest["failed_topics"].append(name)
                        safe = reason if SAFE_REASON.fullmatch(reason) else "Topic processing failed"
                        latest["errors"][name] = safe
                        print(f"Publisher failed #{name}: {safe}", flush=True)
                elif line.startswith(("History RPC failed.", "Supabase requires", "Unconfirmed history",
                                      "Unconfirmed reservation.", "Incomplete delivery history.")):
                    latest["errors"]["batch"] = "Supabase history operation failed"
                elif line.startswith(("Set WEBHOOK_", "Invalid Discord webhook", "Check SUPABASE_",
                                      "Invalid ledger UUID", "The rules webhook")):
                    latest["errors"]["batch"] = "Invalid publisher configuration"
    code = process.wait()
    with lock:
        if code and not latest["errors"]:
            latest["errors"]["batch"] = "Publisher exited unexpectedly"
        print(f"Publisher exit={code} posted={latest['posted']} errors={latest['errors']}", flush=True)
        latest.update(status="completed" if code == 0 else "failed", exit_code=code)


@app.post("/post-all", status_code=202, dependencies=[Depends(authorize)])
def post_all():
    """Start the full batch and return immediately. Use one Uvicorn worker."""
    with lock:
        if latest["status"] == "running":
            raise HTTPException(409, "A batch is already running.")
        remaining = latest.get("retry_at", 0) - int(time.time())
        if remaining > 0:
            raise HTTPException(429, "Discord cooldown active.", headers={"Retry-After": str(remaining)})
        try:
            process = subprocess.Popen(
                [sys.executable, "-u", "main1.py", "all", "--post"],
                cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                env={k: v for k, v in os.environ.items() if k != "BOT_API_KEY"},
                text=True, encoding="utf-8", errors="replace",
            )
        except OSError:
            raise HTTPException(503, "Could not start the bot.") from None
        latest.clear()
        latest.update(run_id=uuid4().hex, status="running", posted=0, failed_topics=[], errors={})
        Thread(target=monitor, args=(process,), daemon=True).start()
        return {"run_id": latest["run_id"], "status": "running", "status_url": "/status"}


@app.post("/status", dependencies=[Depends(authorize)], include_in_schema=False)
@app.get("/status", dependencies=[Depends(authorize)])
def get_status():
    """Return the latest batch in this server process."""
    with lock:
        return {**latest, "errors": dict(latest.get("errors", {})), "failed_topics": list(latest.get("failed_topics", []))}
