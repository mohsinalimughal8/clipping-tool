"""YouTube connection (OAuth, one sign-in per channel) and video upload via the YouTube Data API v3."""
import json
import os
import random
import re
import time
from pathlib import Path

from . import config

# Google only allows plain http for the loopback redirect; oauthlib needs to be told that's fine.
os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          "https://www.googleapis.com/auth/youtube.readonly"]
CLIENT_SECRET = config.DATA_DIR / "client_secret.json"
TOKENS_DIR = config.DATA_DIR / "tokens"
REDIRECT_URI = os.getenv("YOUTUBE_REDIRECT_URI", f"http://127.0.0.1:{os.getenv('PORT', '5050')}/oauth/callback")


class AuthError(Exception):
    """The channel's sign-in is missing, expired or was revoked: it has to be reconnected."""


class QuotaError(Exception):
    """The Google Cloud project's daily API quota (or the channel's upload limit) is used up."""


class UploadError(Exception):
    pass


# ---------- Setup ----------

def client_secret_ok() -> bool:
    try:
        data = json.loads(CLIENT_SECRET.read_text(encoding="utf-8"))
        return bool((data.get("installed") or data.get("web") or {}).get("client_id"))
    except (OSError, ValueError):
        return False


def save_client_secret(raw: bytes) -> None:
    try:
        data = json.loads(raw)
    except ValueError:
        data = {}
    if not isinstance(data, dict) or not (data.get("installed") or data.get("web") or {}).get("client_id"):
        raise ValueError("That isn't an OAuth client file. Download it from Google Cloud → Credentials.")
    CLIENT_SECRET.write_bytes(raw)
    CLIENT_SECRET.chmod(0o600)


# ---------- Sign-in ----------

_pending: dict[str, tuple] = {}  # OAuth state -> (Flow, local channel id)


def auth_url(local_id: str) -> str:
    from google_auth_oauthlib.flow import Flow

    if not client_secret_ok():
        raise AuthError("Add your Google OAuth client file first (see Setup).")
    flow = Flow.from_client_secrets_file(str(CLIENT_SECRET), scopes=SCOPES, redirect_uri=REDIRECT_URI)
    # prompt=consent guarantees a refresh token; select_account lets you pick the right Google account /
    # brand channel every time.
    url, state = flow.authorization_url(access_type="offline", prompt="consent select_account",
                                        include_granted_scopes="true")
    _pending[state] = (flow, local_id)
    return url


def finish_auth(state: str, full_callback_url: str) -> tuple[str, dict]:
    """Exchange the code, save the token. Returns (local channel id, YouTube channel info)."""
    if state not in _pending:
        raise AuthError("This sign-in link expired. Click Connect again.")
    flow, local_id = _pending.pop(state)
    flow.fetch_token(authorization_response=full_callback_url)
    creds = flow.credentials
    info = _channel_info(creds)
    _token_path(local_id).write_text(creds.to_json(), encoding="utf-8")
    _token_path(local_id).chmod(0o600)
    return local_id, info


def disconnect(local_id: str) -> None:
    p = _token_path(local_id)
    if p.exists():
        try:  # also revoke at Google, best effort
            import urllib.request
            tok = json.loads(p.read_text(encoding="utf-8")).get("refresh_token")
            if tok:
                urllib.request.urlopen(urllib.request.Request(
                    "https://oauth2.googleapis.com/revoke", data=f"token={tok}".encode(),
                    headers={"Content-Type": "application/x-www-form-urlencoded"}), timeout=10)
        except Exception:
            pass
        p.unlink(missing_ok=True)


def _token_path(local_id: str) -> Path:
    TOKENS_DIR.mkdir(exist_ok=True)
    return TOKENS_DIR / f"{Path(local_id).name}.json"


def _creds(local_id: str):
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    p = _token_path(local_id)
    if not p.exists():
        raise AuthError("Not connected to YouTube.")
    creds = Credentials.from_authorized_user_file(str(p), SCOPES)
    if not creds.valid:
        try:
            creds.refresh(Request())
        except RefreshError as e:
            raise AuthError(f"YouTube sign-in expired or was revoked — reconnect this channel. ({e})")
        p.write_text(creds.to_json(), encoding="utf-8")
    return creds


def _service(creds):
    from googleapiclient.discovery import build
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def _channel_info(creds) -> dict:
    res = _service(creds).channels().list(part="snippet", mine=True).execute()
    items = res.get("items") or []
    if not items:
        raise AuthError("That Google account has no YouTube channel. Create one, then connect again.")
    sn = items[0]["snippet"]
    return {"channel_id": items[0]["id"], "title": sn.get("title"),
            "thumbnail": ((sn.get("thumbnails") or {}).get("default") or {}).get("url")}


# ---------- Video details ----------

def read_details(video: Path) -> dict:
    """Title/description/hashtags from '<same name>.txt' next to the video (written by the clipper), or from the
    older 'Clip Details/<same name>.txt'. Without either, the file name is the title."""
    from .pipeline import DETAILS_FOLDER

    txt = video.with_suffix(".txt")
    if not txt.exists():
        txt = video.parent / DETAILS_FOLDER / f"{video.stem}.txt"
    title, desc, tags = video.stem, "", []
    if txt.exists():
        text = txt.read_text(encoding="utf-8", errors="replace")
        parts = dict(re.findall(r"(?ms)^(TITLE|DESCRIPTION|HASHTAGS):\s*\n(.*?)(?=^\w+:\s*$|\Z)", text))
        title = parts.get("TITLE", "").strip() or title
        desc = parts.get("DESCRIPTION", "").strip()
        tags = re.findall(r"#(\w+)", parts.get("HASHTAGS", "") or desc)
    return {"title": title, "description": desc, "tags": tags, "details_file": str(txt) if txt.exists() else None}


def video_status(local_id: str, video_ids: list[str]) -> dict[str, dict]:
    """Current YouTube status of uploaded videos (1 quota unit per 50). Missing ids were deleted on YouTube."""
    yt = _service(_creds(local_id))
    out = {}
    for i in range(0, len(video_ids), 50):
        res = yt.videos().list(part="status", id=",".join(video_ids[i:i + 50]), maxResults=50).execute()
        for it in res.get("items") or []:
            st = it.get("status") or {}
            out[it["id"]] = {"privacy": st.get("privacyStatus"), "publish_at": st.get("publishAt"),
                             "upload": st.get("uploadStatus")}
    return out


def _clean(s: str) -> str:
    return s.replace("<", "").replace(">", "")  # YouTube rejects angle brackets in titles/descriptions


def _tags(tags: list[str]) -> list[str]:
    out, total = [], 0
    for t in dict.fromkeys(tags):
        if t.lower() == "shorts":
            continue
        total += len(t) + 1
        if total > 450:
            break
        out.append(t)
    return out


# ---------- Upload ----------

RETRY_STATUS = {500, 502, 503, 504}


def upload(local_id: str, video: Path, details: dict, privacy: str = "public", category_id: str = "24",
           made_for_kids: bool = False, notify: bool = True, publish_at: float | None = None,
           progress=lambda pct: None) -> dict:
    """Resumable upload. With publish_at (unix time) the video is uploaded as private and YouTube itself makes
    it public at that time, so this computer doesn't need to be on then.
    Returns {'video_id', 'privacy', 'publish_at'} once YouTube has accepted the whole file."""
    from datetime import datetime, timezone

    import httplib2
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    creds = _creds(local_id)
    yt = _service(creds)
    title = _clean(details["title"])[:100].strip() or "Short"
    desc = _clean(details["description"])
    if "#shorts" not in desc.lower():
        desc = (desc + "\n\n#Shorts").strip()
    body = {
        "snippet": {"title": title, "description": desc[:5000], "tags": _tags(details["tags"]),
                    "categoryId": str(category_id)},
        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": bool(made_for_kids),
                   "embeddable": True},
    }
    if publish_at:
        body["status"]["privacyStatus"] = "private"  # required by YouTube for scheduled videos
        body["status"]["publishAt"] = datetime.fromtimestamp(publish_at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    media = MediaFileUpload(str(video), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media,
                             notifySubscribers=bool(notify))
    response, tries = None, 0
    while response is None:
        try:
            status, response = req.next_chunk()
            if status:
                progress(int(status.progress() * 100))
            tries = 0
        except HttpError as e:
            reason = _reason(e)
            if reason in ("quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded", "uploadLimitExceeded"):
                raise QuotaError(reason)
            if e.resp.status in (401,) or reason in ("authError", "forbidden", "youtubeSignupRequired"):
                raise AuthError(f"YouTube refused the upload ({reason}). Reconnect this channel.")
            if e.resp.status not in RETRY_STATUS:
                raise UploadError(f"YouTube rejected the upload: {reason or e}")
            tries = _backoff(tries, e)
        except (httplib2.HttpLib2Error, OSError, TimeoutError) as e:
            tries = _backoff(tries, e)
    if "id" not in response:
        raise UploadError(f"Unexpected response from YouTube: {response}")
    progress(100)
    st = response.get("status") or {}
    return {"video_id": response["id"], "privacy": st.get("privacyStatus"), "publish_at": st.get("publishAt")}


def _reason(e) -> str:
    try:
        return json.loads(e.content)["error"]["errors"][0]["reason"]
    except Exception:
        return ""


def _backoff(tries: int, err) -> int:
    tries += 1
    if tries > 8:
        raise UploadError(f"Upload kept failing: {err}")
    time.sleep(min(2 ** tries, 120) + random.random())
    return tries
