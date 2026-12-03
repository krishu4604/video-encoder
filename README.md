# StarMaker Live Video Prep

Converts any video into the exact StarMaker Live verified MP4 specification (`720x1280` `9:16` portrait, H.264 High L3.1, 0 B-frames, 15 fps, `1/90000` timescale, no SEI NALs, `44100 Hz` stereo AAC-LC, `vStart=0 / aStart=0`, `+faststart`).

## Deploy on Railway

This repository includes a `Dockerfile` (installing `ffmpeg` + Python dependencies) and `railway.toml` configured for Railway (`healthcheckPath = "/api/health"`).

### Option A: Deploy from GitHub (Recommended)
1. Push this folder (`starmaker-video-prep`) to a GitHub repository.
2. Open [Railway](https://railway.app/new) -> **Deploy from GitHub repo** and select the repo.
3. Railway automatically builds with `Dockerfile`, sets `$PORT`, and exposes your public HTTPS URL.

### Option B: Deploy with Railway CLI
```bash
npm i -g @railway/cli
railway login
railway init
railway up
railway domain
```

### Optional Environment Variables on Railway
- `CONVERSION_WORKERS` (default `1` on Railway, `2` locally): concurrent FFmpeg jobs.
- `JOB_TTL_SECONDS` (default `3600`): auto-prune finished jobs from ephemeral storage.
- `MAX_STORED_JOBS` (default `10`): max recent converted videos retained on disk.

## Run Locally (Windows)
Run `start_app.bat` or:
```powershell
python -m uvicorn app:app --host 127.0.0.1 --port 8765
```
When `adb.exe` is available locally, the UI also enables 1-click **Push to Phone (ADB)**.
