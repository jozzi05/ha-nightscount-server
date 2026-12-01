# AGENTS.md — ha-nightscout-server
## What this is

A **Home Assistant custom integration** (HACS-distributed) that polls a [Nightscout](https://nightscout.github.io/) site and exposes glucose, trends, pump-related values, and profile data as **sensors** for dashboards and automations.

- **Not medical software.** Treat all values as best-effort automation inputs. See `docs/disclaimer.md`.
- **Hobby / MIT project** — no maintenance guarantee. Users install at their own risk.
- **Upstream repo:** `jozzi05/ha-nightscout-server` (see `manifest.json` for links).

## Layout

```
custom_components/nightscout/   # Integration code (domain: nightscout)
  __init__.py                   # Setup, unload, diagnostics, options reload
  config_flow.py                # UI config flow (URL, API secret, scan interval)
  coordinator.py                  # DataUpdateCoordinator — HTTP to Nightscout REST API
  parsers.py                      # Pure parsing (no HA imports) — unit tests target this
  sensor.py                       # Sensor entities
  url.py                          # URL normalization / validation
  const.py                        # Domain and config keys
  manifest.json                 # Integration metadata + version
  translations/en.json
docs/                           # User-facing setup, Lovelace, automations, disclaimer
tests/                          # pytest (parsers, url; config flow if HA installed)
hacs.json                       # HACS metadata (min HA 2024.1.0)
```

`custom_components/nightscout/frontend/` — Lit Lovelace card (`nightscout-card.js`); see `docs/lovelace-examples.md`.

## Architecture

1. **Config entry** stores `url`, optional `api_secret`, optional `allow_http`; **options** hold `scan_interval` (30–300 s, default 60) and `details_interval` (1–60 min, default 10).
2. **`NightscoutCoordinator`** polls every `scan_interval`:
   - `GET /api/v1/status.json`, `entries.json?count=48`, `devicestatus.json?count=48` (required)
   - Treatment queries (`coordinator.treatment_queries`), run in parallel, each date-bounded with a small `count` (Nightscout applies a short default date window, and a plain `count=N` is filled by SMBs / temp basals). Fast: temp target, temp basal, last bolus, last carbs. Slow (every `details_interval`): device changes (`CHANGE_EVENT_TYPES`, exact names), announcement; `profile.json` follows the same schedule. Auth failures fail the update; other failures keep the last good result and retry on the next poll.
   - Parsing runs in the executor (profile timezone lookup does file I/O).
3. **`parse_nightscout_payload()`** in `parsers.py` builds a frozen `NightscoutData` from per-area builders (`build_cgm`, `build_loop`, `build_basal`, `build_profile`, `build_treatments`, `build_devices`, `build_thresholds`). Loop / pump / uploader devicestatus rows older than `STALE_AFTER` (15 min) are ignored for current values.
4. **`sensor` platform** creates all entities from `SENSORS` (`NightscoutSensorEntityDescription` with `value_fn` / `attr_fn` / `unit_kind`); a sensor is unavailable when its value is `None` (except `temp_target`). Names come from `translations/en.json`; entity ids stay `sensor.<title>_<key>`. Keep keys stable: the card matches entities by `unique_id` suffix.
5. **`diagnostics.py`** provides config entry diagnostics (API secret redacted).

Auth: `api-secret` header when configured. Errors surface as `UpdateFailed` with keys like `authentication_failed`, `http_*`, `cannot_connect`, `timeout`.

## Development

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements_test.txt
pytest
```

```bash
cd custom_components/nightscout/frontend
npm ci
npm run lint && npm run format:check && npm test
```

- **Python 3.14** for development and CI (current Home Assistant and `pytest-homeassistant-custom-component` need it). Runtime code must stay compatible with **Python 3.11+** because `hacs.json` allows **Home Assistant ≥ 2024.1.0**. `tests/test_validate_input.py` skips without HA.
- **Frontend:** Vitest unit tests (`src/**/*.test.ts`) and browser component tests (`src/**/*.browser.test.ts`) via Vitest browser mode + Playwright.
- `parsers.py` and `url.py` are intentionally **HA-free** — prefer unit tests there for parsing/URL logic.
- Bump **`manifest.json` `version`** when releasing; tags drive GitHub release workflows (`.github/workflows/prepare-release.yml`, `publish-release.yml`).

## CI and branch protection

GitHub Actions workflow [`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs on every **push** and **pull_request**:

| Job | What it runs |
|-----|----------------|
| `python` | `pytest` (requires `homeassistant` from `requirements_test.txt`) |
| `frontend` | `npm run lint`, `npm run format:check`, `npm test` (unit + Playwright browser tests) |

To block merges when CI fails, configure **branch protection** on `main` (and `staging` if used): Settings → Branches → require status checks **`python`** and **`frontend`**.

## Conventions for agents

- Match existing style: type hints, `from __future__ import annotations`, minimal scope changes.
- Do **not** commit unless the user asks.
- Do **not** add markdown docs the user did not request (README/setup/disclaimer already exist).
- Redact secrets in diagnostics (`CONF_API_SECRET` already redacted in `async_get_config_entry_diagnostics`).
- When adding sensors or API calls, update **translations**, **coordinator**, **parsers**, and **tests** together.
- Glucose units follow Nightscout profile (`mmol/L` vs `mg/dL`); raw mg/dL exposed on glucose entity as `raw_mgdl` attribute.

## Related docs (humans)

| File | Purpose |
|------|---------|
| `README.md` | Install via HACS, quick start |
| `docs/setup.md` | Connection troubleshooting |
| `docs/lovelace-examples.md` | Dashboard cards |
| `docs/automations.md` | Automation examples |
| `docs/disclaimer.md` | Legal / liability |
