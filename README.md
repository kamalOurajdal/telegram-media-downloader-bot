# n8n Telegram Media Downloader Workflow

This setup lets a Telegram user send a YouTube, Instagram, TikTok, or Facebook video link. The bot checks available qualities with `yt-dlp`, sends inline buttons for video qualities and audio MP3, then downloads and sends the selected file back.

Use only for videos you own or have permission to download. This helper does not bypass DRM, private content, logins, or paywalls.

## Files

- `media_bot.py`: helper script called by n8n.
- `Dockerfile.n8n-ytdlp`: custom n8n image with Python, yt-dlp, requests, and ffmpeg.
- `docker-compose.yml`: example local/self-hosted n8n setup.
- `n8n-workflow-import.json`: minimal n8n workflow import.

## Setup

1. Put all files in one folder.
2. Create a `.env` file:

```env
TELEGRAM_BOT_TOKEN=YOUR_BOT_TOKEN_FROM_BOTFATHER
```

3. Start n8n:

```bash
docker compose up -d --build
```

4. Open n8n at `http://localhost:5678`.
5. Import `n8n-workflow-import.json`.
6. Open the Telegram Trigger node and select your Telegram credential.
7. Activate the workflow.
8. Send `/start` to your Telegram bot, then send a supported video link.

## How the workflow works

Telegram Trigger -> Build Bot Command -> Run Media Helper

The helper script handles:

- URL validation.
- Format extraction with `yt-dlp -J`.
- Telegram inline buttons.
- User selection callback.
- Video or MP3 download.
- Sending the final media file back to Telegram.

## File size

The default `MAX_TELEGRAM_MB` is 45 MB to stay close to the public Telegram Bot API upload limit.

If you run a local Telegram Bot API server, you can set:

```env
TELEGRAM_API_BASE=http://telegram-bot-api:8081
MAX_TELEGRAM_MB=1900
```

## Common issues

### Execute Command node not available

This workflow is intended for self-hosted n8n. If you use n8n Cloud, run the helper as a separate API service and call it with an HTTP Request node instead.

### yt-dlp asks for login/cookies

Some Instagram, TikTok, Facebook, or YouTube links may require login or cookies. This template intentionally does not bypass private/authenticated content.

### Large video failed

Choose lower quality or audio only. For larger files, use a local Telegram Bot API server and increase `MAX_TELEGRAM_MB`.
