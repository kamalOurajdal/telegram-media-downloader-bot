#!/usr/bin/env python3
"""
Telegram media helper for n8n.

Use only for videos you own or have permission to download.
It does not bypass DRM, private content, or paywalls.
"""

from __future__ import annotations

import base64
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_API_BASE = os.environ.get("TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/")
YTDLP_BIN = os.environ.get("YTDLP_BIN", "/opt/yt/bin/yt-dlp")
DATA_DIR = Path(os.environ.get("MEDIA_BOT_DATA_DIR", "/data/media"))
SESSIONS_FILE = DATA_DIR / "sessions.json"
MAX_TELEGRAM_MB = int(os.environ.get("MAX_TELEGRAM_MB", "45"))
SESSION_TTL_SECONDS = int(os.environ.get("SESSION_TTL_SECONDS", "3600"))
DOWNLOAD_TIMEOUT_SECONDS = int(os.environ.get("DOWNLOAD_TIMEOUT_SECONDS", "1800"))
INFO_TIMEOUT_SECONDS = int(os.environ.get("INFO_TIMEOUT_SECONDS", "90"))

SUPPORTED_DOMAINS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "youtu.be",
    "instagram.com",
    "www.instagram.com",
    "tiktok.com",
    "www.tiktok.com",
    "vm.tiktok.com",
    "vt.tiktok.com",
    "facebook.com",
    "www.facebook.com",
    "m.facebook.com",
    "fb.watch",
}

URL_RE = re.compile(r"https?://[^\s<>\"]+")


class BotError(Exception):
    pass


def ensure_ready() -> None:
    if not BOT_TOKEN:
        raise BotError("Missing TELEGRAM_BOT_TOKEN environment variable.")
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def telegram_api(method: str, data: dict[str, Any] | None = None, files: dict[str, Any] | None = None) -> dict[str, Any]:
    ensure_ready()
    url = f"{TELEGRAM_API_BASE}/bot{BOT_TOKEN}/{method}"
    response = requests.post(url, data=data or {}, files=files, timeout=600)
    try:
        payload = response.json()
    except Exception:
        payload = {"ok": False, "description": response.text[:500]}

    if not response.ok or not payload.get("ok"):
        raise BotError(payload.get("description", f"Telegram API error: HTTP {response.status_code}"))

    return payload


def send_message(chat_id: str | int, text: str, reply_markup: dict[str, Any] | None = None) -> None:
    data: dict[str, Any] = {
        "chat_id": str(chat_id),
        "text": text[:4096],
        "disable_web_page_preview": "true",
    }
    if reply_markup:
        data["reply_markup"] = json.dumps(reply_markup)
    telegram_api("sendMessage", data=data)


def answer_callback(callback_query_id: str | None, text: str = "Working...") -> None:
    if not callback_query_id:
        return
    try:
        telegram_api("answerCallbackQuery", data={"callback_query_id": callback_query_id, "text": text[:200]})
    except Exception:
        # Callback answering is nice to have, not critical.
        pass


def send_file(chat_id: str | int, file_path: Path, caption: str, is_audio: bool) -> None:
    size_mb = file_path.stat().st_size / (1024 * 1024)
    if size_mb > MAX_TELEGRAM_MB:
        send_message(
            chat_id,
            f"The file is {size_mb:.1f} MB, which is bigger than the configured limit ({MAX_TELEGRAM_MB} MB).\n"
            "Try a lower quality or audio only. If you use a local Telegram Bot API server, increase MAX_TELEGRAM_MB.",
        )
        return

    method = "sendAudio" if is_audio else "sendVideo"
    field_name = "audio" if is_audio else "video"

    with file_path.open("rb") as media:
        data = {"chat_id": str(chat_id), "caption": caption[:1024]}
        if not is_audio:
            data["supports_streaming"] = "true"
        try:
            telegram_api(method, data=data, files={field_name: media})
            return
        except Exception:
            # Some files are not accepted as video/audio. Send as document as a fallback.
            media.seek(0)
            telegram_api("sendDocument", data={"chat_id": str(chat_id), "caption": caption[:1024]}, files={"document": media})


def extract_first_url(text: str) -> str | None:
    match = URL_RE.search(text or "")
    return match.group(0).strip() if match else None


def validate_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"}:
        raise BotError("Please send a valid http/https link.")
    hostname = (parsed.hostname or "").lower()
    if hostname not in SUPPORTED_DOMAINS:
        raise BotError(
            "Unsupported link. Supported platforms: YouTube, Instagram, TikTok, and Facebook."
        )
    return url.strip()


def run_command(args: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            args,
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.CalledProcessError as exc:
        message = (exc.stderr or exc.stdout or str(exc))[-1500:]
        raise BotError(f"yt-dlp failed:\n{message}")
    except subprocess.TimeoutExpired:
        raise BotError("The operation timed out. Try a shorter video or a lower quality.")


def load_sessions() -> dict[str, Any]:
    if not SESSIONS_FILE.exists():
        return {}
    try:
        with SESSIONS_FILE.open("r", encoding="utf-8") as f:
            sessions = json.load(f)
    except Exception:
        return {}

    now = int(time.time())
    return {
        sid: value
        for sid, value in sessions.items()
        if now - int(value.get("created_at", 0)) <= SESSION_TTL_SECONDS
    }


def save_sessions(sessions: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp_file = SESSIONS_FILE.with_suffix(".tmp")
    with tmp_file.open("w", encoding="utf-8") as f:
        json.dump(sessions, f, ensure_ascii=False, indent=2)
    tmp_file.replace(SESSIONS_FILE)


def create_session(url: str, chat_id: str | int, title: str) -> str:
    sessions = load_sessions()
    sid = base64.urlsafe_b64encode(os.urandom(6)).decode("ascii").rstrip("=")
    sessions[sid] = {
        "url": url,
        "chat_id": str(chat_id),
        "title": title,
        "created_at": int(time.time()),
    }
    save_sessions(sessions)
    return sid


def get_session(sid: str) -> dict[str, Any]:
    sessions = load_sessions()
    session = sessions.get(sid)
    if not session:
        raise BotError("This selection expired. Please send the link again.")
    return session


def get_info(url: str) -> dict[str, Any]:
    completed = run_command(
        [YTDLP_BIN, "-J", "--no-playlist", "--no-warnings", url],
        timeout=INFO_TIMEOUT_SECONDS,
    )
    return json.loads(completed.stdout)


def available_video_options(info: dict[str, Any]) -> list[int]:
    heights = []
    for fmt in info.get("formats", []):
        if fmt.get("vcodec") != "none" and isinstance(fmt.get("height"), int):
            heights.append(int(fmt["height"]))

    if not heights:
        return []

    max_height = max(heights)
    preferred = [2160, 1440, 1080, 720, 480, 360]
    return [height for height in preferred if max_height >= height]


def handle_url(chat_id: str | int, url: str) -> None:
    url = validate_url(url)
    send_message(chat_id, "Checking available formats...")
    info = get_info(url)
    title = (info.get("title") or "video")[:120]
    sid = create_session(url, chat_id, title)

    buttons: list[list[dict[str, str]]] = []
    for height in available_video_options(info):
        buttons.append([
            {
                "text": f"Video up to {height}p",
                "callback_data": f"dl|{sid}|v|{height}",
            }
        ])

    buttons.append([
        {
            "text": "Audio MP3",
            "callback_data": f"dl|{sid}|a|mp3",
        }
    ])

    if not buttons:
        raise BotError("I could not detect downloadable formats for this link.")

    text = f"Choose a format for:\n{title}"
    send_message(chat_id, text, reply_markup={"inline_keyboard": buttons})


def newest_media_file(directory: Path) -> Path:
    files = [Path(p) for p in glob.glob(str(directory / "*")) if not p.endswith(".part")]
    files = [p for p in files if p.is_file()]
    if not files:
        raise BotError("Download finished, but I could not find the output file.")
    return max(files, key=lambda p: p.stat().st_mtime)


def download_selection(chat_id: str | int, callback_query_id: str | None, callback_data: str) -> None:
    parts = callback_data.split("|")
    if len(parts) != 4 or parts[0] != "dl":
        raise BotError("Invalid selection.")

    _, sid, kind, quality = parts
    session = get_session(sid)
    if str(session.get("chat_id")) != str(chat_id):
        raise BotError("This selection belongs to another chat.")

    url = session["url"]
    title = session.get("title", "media")
    answer_callback(callback_query_id, "Preparing your media...")
    send_message(chat_id, "Downloading and preparing your file...")

    tmpdir = Path(tempfile.mkdtemp(prefix="media-bot-"))
    try:
        output_template = str(tmpdir / "%(title).80s.%(ext)s")

        if kind == "a":
            command = [
                YTDLP_BIN,
                "--no-playlist",
                "--no-warnings",
                "-x",
                "--audio-format",
                "mp3",
                "--audio-quality",
                "0",
                "-o",
                output_template,
                url,
            ]
            is_audio = True
            caption = f"Audio: {title}"
        elif kind == "v" and quality.isdigit():
            height = int(quality)
            selector = (
                f"bv*[height<={height}][ext=mp4]+ba[ext=m4a]/"
                f"b[height<={height}][ext=mp4]/"
                f"bv*[height<={height}]+ba/"
                f"b[height<={height}]"
            )
            command = [
                YTDLP_BIN,
                "--no-playlist",
                "--no-warnings",
                "-f",
                selector,
                "--merge-output-format",
                "mp4",
                "-o",
                output_template,
                url,
            ]
            is_audio = False
            caption = f"Video up to {height}p: {title}"
        else:
            raise BotError("Invalid format selection.")

        run_command(command, timeout=DOWNLOAD_TIMEOUT_SECONDS)
        file_path = newest_media_file(tmpdir)
        send_file(chat_id, file_path, caption=caption, is_audio=is_audio)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def handle_payload(payload: dict[str, Any]) -> None:
    chat_id = payload.get("chat_id")
    if not chat_id:
        return

    if payload.get("type") == "callback":
        callback_data = payload.get("callback_data", "")
        callback_query_id = payload.get("callback_query_id")
        if callback_data.startswith("dl|"):
            download_selection(chat_id, callback_query_id, callback_data)
        return

    text = payload.get("text", "")
    if text.startswith("/start") or text.startswith("/help"):
        send_message(
            chat_id,
            "Send me a YouTube, Instagram, TikTok, or Facebook video link.\n"
            "I will show available video qualities and an audio-only option.\n\n"
            "Use this only for content you own or have permission to download.",
        )
        return

    url = extract_first_url(text)
    if not url:
        send_message(chat_id, "Please send a valid video link.")
        return

    handle_url(chat_id, url)


def main() -> int:
    try:
        ensure_ready()
        if len(sys.argv) < 2:
            raise BotError("Missing base64 payload argument.")
        payload_json = base64.b64decode(sys.argv[1]).decode("utf-8")
        payload = json.loads(payload_json)
        handle_payload(payload)
        return 0
    except BotError as exc:
        # Try to notify the user if chat_id exists in the payload.
        try:
            payload = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8")) if len(sys.argv) > 1 else {}
            chat_id = payload.get("chat_id")
            if chat_id:
                send_message(chat_id, f"Sorry, I could not process this link.\n\n{exc}")
        except Exception:
            pass
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Unexpected error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
