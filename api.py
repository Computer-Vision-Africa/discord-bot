"""Single-worker FastAPI entry point for the main1.py Discord publisher."""
import os
import re
import secrets
import subprocess
import sys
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


def monitor(process):
    # Only expose progress and counts. Never return raw subprocess logs.
    with process.stdout as output:
        for line in output:
            topic = re.fullmatch(r"\[(\d+)/(\d+)\] #([a-z-]+)", line.strip())
            with lock:
                if topic:
                    latest.update(index=int(topic[1]), total=int(topic[2]), topic=topic[3])
                elif line.startswith("Posted https://discord.com/channels/"):
                    latest["posted"] += 1
                elif line.startswith("#") and ": " in line:
                    name = line.split(":", 1)[0][1:]
                    if re.fullmatch("[a-z-]+", name):
                        latest["failed_topics"].append(name)
    code = process.wait()
    with lock:
        latest.update(status="completed" if code == 0 else "failed", exit_code=code)


@app.post("/post-all", status_code=202, dependencies=[Depends(authorize)])
def post_all():
    """Start the full batch and return immediately. Use one Uvicorn worker."""
    with lock:
        if latest["status"] == "running":
            raise HTTPException(409, "A batch is already running.")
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
        latest.update(run_id=uuid4().hex, status="running", posted=0, failed_topics=[])
        Thread(target=monitor, args=(process,), daemon=True).start()
        return {"run_id": latest["run_id"], "status": "running", "status_url": "/status"}


@app.get("/status", dependencies=[Depends(authorize)])
def get_status():
    """Return the latest batch in this server process."""
    with lock:
        return {**latest, "failed_topics": list(latest.get("failed_topics", []))}
