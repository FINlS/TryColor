# ColorReality

ColorReality is a digital paint preview and comparison tool, not a paint measurement instrument. The Russian Telegram Mini App brings private projects, photo uploads, brush editing, repaint previews, favorites, and digital catalog matching into one screen inside Telegram. The chat bot can still open projects and has a fallback menu. Flutter development is deferred.

## Telegram

The bot uses long polling, so chat mode does not need Flutter, a public URL, a webhook, or the standalone API process. It needs Python 3.14.5, PostgreSQL 17, and outbound access to `api.telegram.org`. The Mini App needs its own reachable HTTPS origin; its editor is served by the same bot process on a separate loopback listener.

### Mini App Launch

1. Configure a trusted reverse proxy on an HTTPS origin you control. Forward only `/miniapp` and `/miniapp/*` to `127.0.0.1:8766` (`MINI_APP_PORT` overrides the port). Preserve the paths and `Authorization` headers. Allow photo bodies up to 20 MiB and set a response timeout of at least 150 seconds for optional CPU segmentation. Do not cache responses, log credentials or request bodies, or publish PostgreSQL or the main API. Do not override framing with `X-Frame-Options: DENY` or `SAMEORIGIN`; the Mini App already limits framing to Telegram Web.
2. Stop any earlier bot process, then start the launcher from the repository root with `-MiniAppUrl` set to the public origin, without a path. The launcher applies migrations against the same database, and the bot prompts for the BotFather token without echoing it. `-Check` checks local settings and migrations without contacting Telegram, but does not verify public reachability.

```powershell
.\infrastructure\start-telegram.ps1 -MiniAppUrl 'https://colors.example.org'
```

For an existing PostgreSQL server, set `MINI_APP_PUBLIC_URL` to that HTTPS origin and launch `python -m app.telegram_bot` instead. For example, this Caddy site for `colors.example.org` proxies the Mini App and returns 404 for other paths. Replace the hostname with yours; DNS and public TLS must already be arranged for your host.

```caddyfile
colors.example.org {
    @miniapp path /miniapp /miniapp/*
    handle @miniapp {
        reverse_proxy 127.0.0.1:8766
    }
    handle {
        respond 404
    }
}
```

In the bot's private Telegram chat, choose **ColorReality** in the chat menu or **Открыть ColorReality** after `/start`. You can open an existing photo or surface directly from the chat. The Mini App authenticates the Telegram launch and opens the same projects as the chat bot: upload a photo, draw a mask with your finger, choose a color, and compare or save versions without leaving Telegram. The browser shell alone cannot access photos or edit projects. Opening outside Telegram shows an instruction to launch it from the bot. If a session expires, reopen it from Telegram.

For a live smoke test, confirm that the HTTPS `/miniapp/` page loads from the phone, then open it from the bot. Create a test project, draw and erase parts of a mask, save two variants, reopen the project, and compare the variants. The browser integration test uses signed fixture launch data and does not replace this check on a Telegram client.

### Windows local launch

From the repository root, with Python dependencies installed and the PostgreSQL 17 binaries on `PATH`, run `./infrastructure/start-telegram.ps1`. Use `-Python` to select a Python executable and `-PgBin` to point to a PostgreSQL `bin` directory. Add `-Check` to initialize the database, apply migrations, and check storage without using a Telegram token.

The launcher keeps the local database and media in `%LOCALAPPDATA%\ColorReality\Telegram` by default, uses PostgreSQL on `127.0.0.1:55435`, and stops PostgreSQL when it exits normally. Store the database and media together. The local database password is protected by Windows for the current account; it is separate from the BotFather token, which the launcher does not save. Keep the terminal running while using the bot.

### Existing PostgreSQL server

1. Create a bot in Telegram with `@BotFather` using `/newbot`. Keep its token private. Do not paste it into a chat or put it in the repository.
2. Start PostgreSQL and set `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, and `BLOB_ROOT` (an existing, writable private directory outside the repository and web root). Telegram-only use does not require `AUTH_JWT_SECRET`.
3. From `backend/`, run the commands below in your Python environment. The bot prompts for the token without echoing it. For unattended use, inject `TELEGRAM_BOT_TOKEN` through your secret manager. Run only one polling process for each bot token.

```sh
python -m pip install --only-binary=:all: -r requirements.txt
python -m alembic upgrade head
python -m app.telegram_bot
```

For the chat fallback, open the bot in a private chat and tap **Start**. The Russian interface guides the user through the flow without entering IDs, color codes, or coordinates:

1. **Создать проект**: enter a project name, choose **Добавить фото**, read the privacy notice, and send a photo or file without a caption.
2. **Выделить поверхность**: pick a cell on the grid, refine or save the highlighted mask. Use the add/remove brush buttons to edit a saved surface. Rotation and crop create new revisions.
3. **Выбрать цвет**: pick a named swatch or a favorite, switch **До** / **После**, and tap **Сохранить вариант**. An unsaved preview does not appear in the saved list.
4. **Мои проекты → Мои фото → Варианты**: reopen photos and compare or delete saved previews. **Оценить цвет по фото** offers a camera estimate and a catalog search, not a paint measurement.

After a bot restart, use Telegram's Start command or send `/start` to get a fresh menu. Old buttons expire; saved projects, photos, masks, and variants remain in the database. The earlier command interface is still available for existing users.

**Сравнить цвета** on the main menu shows any two palette swatches side by side with their digital ΔE00 and ΔE76 differences.

### Optional smart selection

Install the CPU runtime and pinned SlimSAM files from `backend/`:

```powershell
python -m pip install --only-binary=:all: -r requirements-smart-mask.txt
python -m app.install_smart_mask "$env:LOCALAPPDATA\ColorReality\Telegram\smart-mask"
```

Restart the Windows launcher to show **Умное выделение** on a photo. For a custom location, pass `-SmartMaskDir` or set `SMART_MASK_DIR` to the directory with both files. The installer downloads only model files and verifies their SHA-256 digests. Inference runs locally without sending photos to an AI service. The [SlimSAM ONNX export](https://huggingface.co/Xenova/slimsam-77-uniform) is published under Apache-2.0.

Pick a point on the wall, mark additional points with **Это стена** or **Это лишнее**, and check the outline before saving. The first analysis can take several seconds or longer on a CPU. The bot reuses one photo's features briefly for refinements. A failed or unavailable model leaves ordinary selection available. Smart selection proposes a mask; it does not alter the photo or estimate paint color.

**Заполнить мелкие зазоры** fills small enclosed holes in the proposed mask. It leaves gaps connected to the image edge and holes marked **Это лишнее** untouched. To try the slower SAM ViT-B instead of SlimSAM, install it into the same model directory with `python -m app.install_smart_mask DIRECTORY --backend sam-vit-b` and set `SMART_MASK_BACKEND=sam-vit-b` before launching the bot. It is opt-in because the synthetic smoke test did not demonstrate better accuracy.

### Optional local lighting analysis

The Mini App's local lighting analysis is off unless `LIGHT_MODEL_DIR` is set. It estimates linear albedo, diffuse shading, and a non-diffuse residual locally from the main photo. It does not send photos to a model service, invent reflections, or measure a paint finish. Neither startup nor inference downloads weights. Ordinary previews and reference-photo analysis do not require this model.

Model: [Marigold IID Lighting v1-1 at the pinned revision](https://huggingface.co/prs-eth/marigold-iid-lighting-v1-1/tree/08c3930bb641abf786ba44ce92547507ebefbc16). Review its [CreativeML Open RAIL++-M terms](https://huggingface.co/sd2-community/stable-diffusion-2/blob/2511124fabf8bf30c0ca9dccd9729e7f0f2fa669/LICENSE-MODEL) before installing. The model card's original SD2 license link is no longer publicly accessible; the installer retains a verified copy of the November 2022 terms from this pinned mirror. Hosted remote access is distribution under these terms. Before offering it to other users, comply with the notice, license, and enforceable use restrictions in sections 4 and 5 and Attachment A. Keep the model and its license outside the repo and web root.

**Current Windows host: not enabled.** The CPython 3.14.5 x64 environment has no model runtime installed. Its GeForce MX150 has 2 GiB of VRAM and the driver exposes CUDA 11.0. The official PyTorch index offers CPython 3.14 Windows CPU, CUDA 12.6, and CUDA 13.0 wheels, but no matching CUDA 11.8 wheel. The CUDA runtime below requires a newer driver and the FP16 weights alone occupy about 2.58 GB. The i5-8250U and roughly 8 GiB system RAM do not pass the CPU memory preflight; CPU latency was not measured. The full optional dependency set was not installed or tested locally.

Only on a suitable evaluation host, use the bot's Python environment and run from `backend/`. The CUDA preflight requires a CUDA 12.6-compatible NVIDIA driver, at least 6 GiB free VRAM on the first visible device, and at least 6 GiB available system RAM. CPU/FP32 requires at least 12 GiB available system RAM. These are screening floors, not performance guarantees. Install the appropriate binary wheels, then run the offline check before downloading weights:

```powershell
python -m pip install --only-binary=:all: --index-url https://download.pytorch.org/whl/cu126 'torch==2.14.1+cu126'
python -m pip install --only-binary=:all: 'diffusers==0.43.0' 'transformers==5.23.0' 'huggingface-hub==1.32.0' 'accelerate==1.12.0' 'safetensors==0.8.0' 'tokenizers==0.23.1' 'psutil==7.2.2'
python -m pip check
python -m app.install_light_model --check --device cuda
```

For a GPU not supported by the pinned `cu126` wheel (such as the RTX 5070 Ti), use `torch==2.14.1+cu130` from `https://download.pytorch.org/whl/cu130` with a compatible driver. For a CPU evaluation, use `torch==2.14.1+cpu` from `https://download.pytorch.org/whl/cpu` and choose `--device cpu`. Install only one Torch build per environment. Only after preflight passes and you accept the license, explicitly install the chosen safetensors (about 2.58 GB for CUDA/FP16, 5.16 GB for CPU/FP32) and configs. The installer and runtime check exact file sizes and hashes; no model code or pickle files are accepted. Use one dedicated, private directory per variant; do not modify it while the bot is running.

```powershell
$ModelDir = "$env:LOCALAPPDATA\ColorReality\light-model-cuda"
python -m app.install_light_model $ModelDir --device cuda --accept-license
python -m app.install_light_model $ModelDir --check --device cuda
$env:TEST_LIGHT_MODEL_DIR = $ModelDir
$env:TEST_LIGHT_MODEL_DEVICE = 'cuda'
python -m pytest -q -s tests/test_light_model.py -k real_model
```

The opt-in test requires pytest, blocks network calls, and reports cold/warm timings, peak process working set on Windows, and CUDA allocator peak memory on a synthetic image near the maximum model size. It is not a rollout test. Before setting `LIGHT_MODEL_DIR` to the verified directory and `LIGHT_MODEL_DEVICE` to `cuda` (default) or `cpu`, benchmark cold and warm operation and peak system memory on the bot host. Confirm representative three-photo previews finish within the browser's 95-second budget without slowing ordinary requests; use the same gate for CPU. Leave `LIGHT_MODEL_DIR` unset until that gate passes. To roll back both enhanced preview modes, set `LIGHTING_PREVIEWS_ENABLED=false`; ordinary previews and saved variants remain readable.

### Legacy Browser Brush

With the Mini App configured, drawing opens inside Telegram rather than in a separate browser. For older chat-only setups, **Рисовать по фото** can still open the previous browser editor. After saving there, return to the bot and open **Поверхности**. Saved masks retain the photo's native working dimensions and are versioned. New color previews use the texture-preserving render; existing saved variants are not overwritten.

For phone access, configure `BRUSH_PUBLIC_URL` as the HTTPS base URL of a trusted reverse proxy and set `BRUSH_SECRET` to a separate, randomly generated secret (at least 32 characters). Route only `/brush` and `/brush/*` to the dedicated loopback listener at `127.0.0.1:8765` (override with `BRUSH_PORT`). Do not publish the database or the general FastAPI service. Do not log authorization headers at the proxy. The bot launches the editor listener alongside polling. Without this configuration, the button explains why web drawing is unavailable and the grid brush remains available. Editor links expire after 15 minutes, grant access to one photo revision and mask, and should not be shared.

The bot does not collect an email or password, does not link Telegram to email accounts, and ignores group chats. Keep the same database and media directory together between runs. JPEG, PNG, and supported still HEIC/HEIF files have a 20 MiB upload limit; manual masks are PNG documents up to 8 MiB. Original bytes can include EXIF. Work PNGs and renders do not include the original metadata. Real iOS camera files still require acceptance testing.

Removing a photo, variant or project disables access through the bot. Schedule `python -m app.collect_media` from `backend/` with the same database and `BLOB_ROOT` to remove unreferenced files. This does not remove Telegram messages, downloaded copies, or backups. Back up and restore the database and media directory together.

### Backup and restore on Windows

Stop the bot and its local PostgreSQL normally before running `infrastructure/telegram-backup.ps1`. Use a new backup directory under a private, preferably encrypted location outside the repository. The backup contains photos, Telegram IDs, and the local Windows-protected database credential. Never share it or put it in Git.

```powershell
.\infrastructure\telegram-backup.ps1 -Action Backup -BackupDir "$env:LOCALAPPDATA\ColorReality\Telegram-copy"
.\infrastructure\telegram-backup.ps1 -Action Restore -BackupDir "$env:LOCALAPPDATA\ColorReality\Telegram-copy" -StateDir "$env:LOCALAPPDATA\ColorReality\Telegram-restored"
.\infrastructure\start-telegram.ps1 -StateDir "$env:LOCALAPPDATA\ColorReality\Telegram-restored" -Check
```

This is an offline, same-Windows-account restore for the launcher-managed PostgreSQL 17 cluster, not a cross-machine database export. It refuses to overwrite an existing destination. It does not back up the BotFather token.

The official catalog is empty by default. DEMO entries are fictional and must not be used to choose a product for purchase. Operators can validate licensed source files with `python -m app.import_catalog FILE --dry-run` and explicitly publish with `--publish`; for CSV add `--metadata METADATA.json`. Import validates the recorded source information, not the operator's rights or the publisher's identity. Digital matches are not a substitute for checking a physical paint sample.

## Requirements

- Flutter **3.50.2** with Dart **3.14.2**, plus the Android SDK and an Android device or emulator. Use `flutter doctor -v` to check the installation.
- Docker with Compose v2 for the API and PostgreSQL **17.12**.
- Python **3.14.5** for backend development outside Docker.
- macOS with Xcode for the iOS build. An iPhone will be required to verify camera and gallery behavior in a later stage.

## API and database

Configure `.env` using `.env.example`. Set a unique `POSTGRES_PASSWORD` and an independent, randomly generated `AUTH_JWT_SECRET` of at least 32 characters. Both development and production bind the API to the host loopback interface and leave PostgreSQL unpublished.

```sh
docker compose --env-file .env -f infrastructure/docker-compose.yml up --build -d
docker compose --env-file .env -f infrastructure/docker-compose.yml run --rm api alembic upgrade head
docker compose --env-file .env -f infrastructure/docker-compose.yml up --wait
```

Run migrations as a separate step before serving traffic, with only one migration process at a time. At the default port, `http://127.0.0.1:8000/health/live` reports process liveness. `http://127.0.0.1:8000/health/ready` returns `503` until PostgreSQL is reachable, the deployed schema matches the bundled Alembic revisions, and the private storage volume is writable.

`APP_ENV=development` enables `/docs` and `/openapi.json`; `APP_ENV=production` disables both. Keep Uvicorn private and terminate HTTPS at a trusted reverse proxy for pilot traffic. Manage production secrets outside the repository. The current Compose setup is not a complete pilot deployment.

To verify database failure and recovery locally, stop only `db` with `docker compose --env-file .env -f infrastructure/docker-compose.yml stop db`, then check that readiness returns `503` while liveness stays `200`. Restart `db` with `docker compose --env-file .env -f infrastructure/docker-compose.yml start db`; readiness should return to `200`. The normal `down` command keeps data volumes. Only use `down --volumes` on a disposable stack.

For unit tests, in an isolated Python environment from `backend/`:

```sh
python -m pip install --only-binary=:all: -r requirements-dev.txt
python -m pytest -q
```

For development without Compose, start PostgreSQL 17 and set `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `AUTH_JWT_SECRET`, and `BLOB_ROOT` (an existing private directory). Set `APP_ENV=development` for local API docs. From `backend/`, run `alembic upgrade head`, then `uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log --no-proxy-headers`.

To test migrations, account sessions, and Telegram project ownership on PostgreSQL 17, set `TEST_POSTGRES_MIGRATIONS=1` and run `python -m pytest -q -W error` against a disposable local server. The connection role needs permission to create and drop the test databases. To also run the Mini App mobile browser test, install `playwright==1.65.3` and run `python -m playwright install --only-shell chromium`, then set `TEST_MINIAPP_BROWSER=1`. Neither test requires a live bot token.

**Accounts.** Self-registration at `POST /api/v1/auth/register` is available only in development. In production, run `python -m app.provision_account user@example.com` from `backend/` (or pass the same command to `docker compose run --rm api`). The command prompts for the password without putting it on the command line. Login issues a 15-minute bearer access token and a one-time refresh token tied to a session that expires 30 days after login. Clients must serialize refresh requests, replace the old token on success, and sign in again if a refresh outcome is unknown. Logout and detected refresh reuse revoke the affected session. `GET/PATCH /api/v1/settings` is scoped to the current account. Login and dev registration use in-memory rate limits for the single-process pilot; behind a proxy, callers reaching the app through the same peer share its limit.

## Mobile

From `mobile/`:

```sh
flutter pub get --enforce-lockfile
flutter analyze
flutter test
flutter run -d <device>
flutter test integration_test/app_test.dart -d <device>
```

The startup screen does not yet call the API. Once connected, Android debug builds can reach the Windows host via `10.0.2.2:8000` on the emulator or `adb reverse tcp:8000 tcp:8000` on a physical device (then use `127.0.0.1:8000`). Release clients must use HTTPS. CI checks backend failure recovery, the Flutter analyzer and widget tests, Android startup, and the iOS simulator build. Simulator builds do not verify iPhone hardware behavior.

## Stage 1 verification

- Passed on Windows: backend tests, Flutter analysis, startup widget test, and lockfile resolution.
- Confirmed with standalone PostgreSQL 17.12: stopping the database changes readiness from `200` to `503` while liveness stays `200`; restarting it restores readiness. Missing private storage and invalid database credentials also fail readiness.
- The Compose CLI validated both environment modes. Starting the container stack, launching on Android, and building for the iOS simulator remain unverified locally. The CI workflow includes these checks but has not been run.

## Stage 2 color science

`backend/app/color_science/` provides standalone color conversions, sRGB gamut mapping, CIE76 and CIEDE2000. `resolve_color` takes an input space and coordinates, with an explicit `digital_srgb_d65_2` profile for XYZ or Lab. It retains the request and returns its displayable sRGB, XYZ and effective Lab coordinates. The HEX property is for display only. The difference functions take Lab values already known to be comparable; they do not perform chromatic adaptation or equate a digital swatch with a physical measurement.

Run `python -m pytest -q tests/test_color_science.py` from `backend/` to check the W3C transfer curves and D65 conversion references, gamut boundaries, and all 34 published Sharma, Wu and Dalal CIEDE2000 pairs. The Stage 1 Compose and Android acceptance checks are deferred, not passed.
