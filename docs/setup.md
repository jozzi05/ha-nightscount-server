# Nightscout connection guide

## Important — not medical software

This integration is **not** a health app or medical device. Glucose and pump values are shown for home automation only; they may be inaccurate or unavailable. **The author assumes no responsibility** for decisions made using this software. Read **[Disclaimer](disclaimer.md)** in full before relying on dashboards or automations.

It is also a **hobby project** maintained **by the author** for personal use: **you install it on your own**, there is **no guarantee** it will stay maintained or updated, and it is **MIT-licensed**—you may **fork** and adapt it freely (see the repository `LICENSE`).

---

## What you need

- A running Nightscout site you can open in a browser (hosted or self-hosted).
- If your Nightscout is **not readable without logging in**, a read-only access token (recommended) or the API secret.

## Add the integration

1. In Home Assistant: **Settings** → **Devices & services** → **Add integration**.
2. Choose **Nightscout**.
3. **Nightscout URL**
   - Paste the full base URL, for example `https://your-site.herokuapp.com` or `https://nightscout.home.example`.
   - You may omit the scheme; `https://` is assumed.
4. **Allow insecure HTTP**
   - Leave **off** for normal HTTPS sites.
   - Turn **on** only for HTTP-only installs on a trusted local network (not recommended over the internet).

Continue to the next step:

5. **Access token or API secret**
   - If your Nightscout can be read without logging in, leave this empty and submit.
   - Otherwise, paste a **read-only access token** (recommended: the integration never writes). In Nightscout, open **Admin tools**, add a subject with the role **readable**, and copy its access token.
   - The **API secret** (`API_SECRET` in Nightscout's environment variables) also works; it is sent hashed, the way uploaders send it.

After submission, Home Assistant checks the connection and the credentials with `/api/v1/status.json` and `/api/v1/entries.json`.

## Options

Open the Nightscout integration entry → **Configure**:

- **Polling interval** — how often to refresh sensors (30–300 seconds). Lower values react faster but increase load on Nightscout and your Home Assistant instance; **60 seconds** is a reasonable default.
- **Details refresh interval** — how often slow-changing data (profile, status, device changes, announcements) is refreshed (1–60 minutes, default 10).

## Units

Glucose units follow your Nightscout site settings (**mg/dL** vs **mmol/L**). The integration reads Nightscout’s reported units and displays glucose and delta accordingly.

## Troubleshooting

| Issue | What to try |
|--------|-------------|
| Cannot connect | Confirm the URL in a browser on the same network as Home Assistant. Check DNS, firewall, and that Nightscout is up. |
| Invalid access token or API secret | Check the token in Nightscout **Admin tools** (its subject needs at least the **readable** role), or that the secret matches Nightscout’s `API_SECRET`; restart Nightscout after changing env vars. |
| HTTP not allowed | Use `https://` or enable **Allow insecure HTTP** for local HTTP-only URLs. |
| Missing IOB/COB/pump fields | These depend on your uploader (e.g. AndroidAPS, Loop). If Nightscout does not receive them, sensors stay **unknown**. |
| Cannula / infusion site time wrong or jumping | Prefer **Care Portal / treatments**: use **Site Change** (or similar) entries in Nightscout so we can read a stable time from `/api/v1/treatments.json`. Pump-only timestamps can be noisy or missing depending on the uploader. |

## Diagnostics

Use **Download diagnostics** on the integration entry to share redacted configuration with maintainers (URL and credentials are redacted).
