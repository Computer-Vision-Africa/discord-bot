"""Supabase Data API client for the private delivery ledger."""
import os
import re
from contextlib import contextmanager
from uuid import uuid4

import requests

# Non-secret readiness marker returned by the verified 156-record import.
DEFAULT_LEDGER_ID = "76e8dad0-74be-4e7c-8777-37b6e5ec4839"


class HistoryError(Exception):
    pass


def valid_id(value):
    return isinstance(value, str) and bool(re.fullmatch(
        r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", value))


@contextmanager
def connection():
    url = os.getenv("SUPABASE_URL", "").removesuffix("/")
    key = os.getenv("SUPABASE_API_KEY", "")
    marker = os.getenv("HISTORY_IMPORT_ID") or DEFAULT_LEDGER_ID
    if not re.fullmatch(r"https://[a-z0-9]+\.supabase\.co", url) or not re.fullmatch(
            r"sb_secret_[A-Za-z0-9_-]+", key):
        raise HistoryError("Check SUPABASE_URL and SUPABASE_API_KEY.")
    if not valid_id(marker):
        raise HistoryError("Invalid ledger UUID override. Remove HISTORY_IMPORT_ID to use the verified ledger.")
    with requests.Session() as session:
        session.trust_env = False
        session.headers["apikey"] = key

        def rpc(operation, **payload):
            body = {"op": operation, "marker": marker, "payload": payload}
            try:
                response = session.post(
                    url + "/rest/v1/rpc/bot_history_v2",
                    json=body,
                    timeout=(5, 30), allow_redirects=False)
                if response.status_code == 400:
                    error = response.json()
                    if isinstance(error, dict) and error.get("message") == "bootstrap still enabled":
                        raise HistoryError("Supabase requires the database owner to revoke bootstrap execution before posting.")
                if response.status_code == 200:
                    result = response.json()
                    if isinstance(result, dict) and result.get("op") == operation:
                        return result
            except (requests.RequestException, ValueError):
                pass
            raise HistoryError("History RPC failed. Check configuration, schema and readiness.") from None

        yield rpc


def seen_keys(db):
    result = db("seen")
    keys = result.get("keys")
    if (not isinstance(keys, list) or not all(isinstance(k, str) and k for k in keys)
            or type(result.get("total")) is not int or result["total"] != len(keys)
            or len(set(keys)) != len(keys)):
        raise HistoryError("Incomplete delivery history.")
    return set(keys)


def reserve(db, key, topic):
    token = str(uuid4())
    result = db("reserve", url=key, topic=topic, token=token)
    if result == {"op": "reserve", "token": None}:
        return None
    if result != {"op": "reserve", "token": token}:
        raise HistoryError("Unconfirmed reservation.")
    return token


def finish(db, key, topic, token, accepted):
    op = "confirm" if accepted else "release"
    if db(op, url=key, topic=topic, token=token) != {"op": op, "token": token}:
        raise HistoryError("Unconfirmed history change. Reconcile delivery.")
