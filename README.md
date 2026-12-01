# Nightscout for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)
[![GitHub release](https://img.shields.io/github/v/release/jozzi05/ha-nightscout-server)](https://github.com/jozzi05/ha-nightscout-server/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A **Home Assistant integration for [Nightscout](https://nightscout.github.io/)**, installed through HACS. It brings your **CGM glucose**, trend, **IOB**, **COB**, **loop status**, **predictions**, **basal**, profile and treatment data into [Home Assistant](https://www.home-assistant.io/) as sensors. Use them for dashboards, notifications and automations, for example lights that change colour when glucose is high, or a phone alert when a low is predicted.

> **Not medical software.** Values can be late, missing or wrong. Never use them for treatment decisions. Full terms: [docs/disclaimer.md](docs/disclaimer.md).

## Features

- **Glucose** from any CGM that uploads to Nightscout (Dexcom, FreeStyle Libre, Medtronic, Eversense...). Includes trend arrow, delta, last reading time and mg/dL or mmol/L (follows your Nightscout setting).
- **Insulin on board** split into total, bolus and net basal, plus **carbs on board**.
- **Closed loop data** from **AndroidAPS (AAPS)**, **Trio / iAPS**, **OpenAPS** and **Loop**:
  - last loop run with the algorithm's reason
  - eventual glucose and predicted low / high over the next 60 minutes
  - insulin required, autosens ratio, ISF used by the algorithm (dynamic ISF when enabled)
- **Basal:** current rate (temp basal or scheduled) and minutes left on the temp basal.
- **Profile values scheduled right now:** ISF, carb ratio, targets, insulin action time, active temporary target.
- **Treatments:** last bolus and last carbs (amount and time), last announcement.
- **Device ages:** infusion site / pod change, CGM sensor start, insulin and pump battery change. Useful for "change your site" reminders.
- **Pump and phone:** reservoir, pump battery, uploader (phone) battery, pump status.
- **Your Nightscout alarm thresholds** as sensors, so Home Assistant alerts match Nightscout.
- **Lovelace card** with glucose, trend, delta, IOB and COB, and a visual editor: [docs/lovelace-examples.md](docs/lovelace-examples.md).
- UI setup, no YAML. Polls the Nightscout REST API (API secret optional).

## Installation (HACS)

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=jozzi05&repository=ha-nightscout-server&category=integration)

Or manually:

1. Open **HACS** in Home Assistant → **Integrations** → **⋮** → **Custom repositories**.
2. Add `https://github.com/jozzi05/ha-nightscout-server`, category **Integration**.
3. Install **Nightscout** and restart Home Assistant.
4. Go to **Settings** → **Devices & services** → **Add integration** → search for **Nightscout**.

## Quick setup

1. **Nightscout URL** — same base URL you use in the browser (with `https://`). For a local server without TLS, enable **Allow insecure HTTP**.
2. **API secret** — only if your Nightscout requires it for API access; otherwise leave blank.
3. After adding the integration, open **Configure** on the Nightscout card to adjust:
   - **Polling interval** (30–300 seconds; default 60): glucose, IOB, loop, bolus and temp basal.
   - **Details refresh interval** (1–60 minutes; default 10): profile, site / sensor / insulin / battery changes and announcements. Lower it if those look out of date; raise it to send fewer requests to Nightscout.

Detailed steps and troubleshooting: [docs/setup.md](docs/setup.md).

## Sensors

Entity IDs use the key below (for example `sensor.<host>_iob_bolus`); the friendly name is the translated one (for example "Insulin on board (total)"). Glucose values use the unit set in Nightscout. Which values exist depends on your uploader (AAPS, Trio, OpenAPS, Loop, xDrip+...).

A sensor is **unavailable** when Nightscout does not have the value, with two rules:

- **Old loop / pump data is not shown as current.** IOB, COB, loop, prediction, basal, reservoir, pump and uploader values go unavailable when their newest Nightscout status is older than **15 minutes** (for example when the phone is off). `loop_last_run` stays available with attribute `stale: true`, so you can alert on it.
- `temp_target` stays available with state *unknown* when no temporary target is running (attribute `active: false`).

The Nightscout thresholds, `profile_dia`, `cgm_device` and `pump_status` are **disabled by default**; enable them under the device in Home Assistant.

| Group | Keys |
|---|---|
| Glucose | `glucose`, `delta`, `trend`, `last_reading`, `cgm_device` |
| Insulin / carbs on board | `iob` (total), `iob_bolus`, `iob_basal`, `cob` |
| Loop / algorithm | `loop_last_run` (attributes `stale`, `reason`), `eventual_bg`, `predicted_min`, `predicted_max` (next 60 min; attributes `in_minutes`, `curve`), `insulin_required`, `sensitivity_ratio`, `algorithm_isf`, `algorithm_target` |
| Basal | `basal_current` (temp basal if running, else scheduled), `basal_scheduled`, `temp_basal_remaining` |
| Profile (value scheduled now) | `active_profile`, `profile_isf`, `profile_carb_ratio`, `profile_target_low`, `profile_target_high`, `profile_dia`, `temp_target` |
| Treatments | `last_bolus`, `last_bolus_at`, `last_carbs`, `last_carbs_at`, `last_announcement` |
| Device changes | `cannula_changed`, `sensor_started`, `insulin_changed`, `pump_battery_changed` |
| Devices | `reservoir`, `pump_battery`, `uploader_battery` (phone / uploader), `pump_status` |
| Nightscout thresholds | `threshold_low`, `threshold_target_low`, `threshold_target_high`, `threshold_high` |

**Which IOB is which**

- `iob`: **total** insulin still active, `iob_bolus` + `iob_basal`. This is the "IOB" number in AAPS, Trio, Loop and the Nightscout IOB pill.
- `iob_bolus`: insulin from all boluses still active, including SMBs.
- `iob_basal`: *net* basal insulin, relative to your scheduled basal. The scheduled basal is assumed to cover your background needs, so it counts as 0. A high temp makes this positive. A low temp or a suspend makes it **negative**.
- Some apps show only the bolus part as "IOB", which is why numbers differ between apps. Loop publishes only the total.

`pump_battery` reports only a battery that the pump itself sends. The phone battery (`uploaderBattery` in Nightscout) is `uploader_battery`.

## Dashboards and graphs

Glucose history in Home Assistant comes from the **Glucose** sensor updating over time. Use the History Graph card or **mini-graph-card** with `hours_to_show` set to 2, 4, 12, or 24 for different windows.

Examples: [docs/lovelace-examples.md](docs/lovelace-examples.md). See also **[docs/disclaimer.md](docs/disclaimer.md)**.

## Automations

Examples for lights and numeric thresholds: [docs/automations.md](docs/automations.md) (includes safety and liability disclaimers).

## Example: alert when a low is predicted

```yaml
automation:
  - alias: "Nightscout: low predicted"
    triggers:
      - trigger: numeric_state
        entity_id: sensor.your_host_predicted_min
        below: 70
    actions:
      - action: notify.mobile_app_your_phone
        data:
          title: "Low predicted"
          message: >
            {{ states('sensor.your_host_predicted_min') }} in
            {{ state_attr('sensor.your_host_predicted_min', 'in_minutes') }} min,
            IOB {{ states('sensor.your_host_iob') }} U
```

More examples: [docs/automations.md](docs/automations.md).

## FAQ

**Which uploaders work?** Anything that writes to Nightscout. Glucose works with every CGM uploader (xDrip+, Dexcom Share bridge, Juggluco, LibreLink Up bridge, AAPS, Loop...). Loop, basal and prediction sensors need a closed-loop app (AAPS, Trio, iAPS, OpenAPS, Loop). Missing data simply leaves that sensor unavailable.

**Why does IOB differ from my app?** See [Which IOB is which](#sensors) above. Use `iob` for the total.

**Does it write to Nightscout?** No. It only reads.

**Is the official Home Assistant Nightscout integration the same?** No. The built-in integration exposes glucose only. This one adds IOB, COB, loop, basal, profile and treatment sensors.

**Cannula / sensor age shows unavailable.** Log a **Site Change** / **Sensor Start** or **Sensor Change** treatment in Nightscout (AAPS does this automatically). More in [docs/setup.md](docs/setup.md).

## Development / tests

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements_test.txt
pytest
```

URL and Nightscout payload parsing tests run with **pytest** alone (`pip install pytest pytest-asyncio`). Tests that exercise config-flow helpers need **Home Assistant** installed; without it, `tests/test_validate_input.py` is skipped automatically. Develop on **Python 3.14** (pinned in `.tool-versions` and CI), the version current Home Assistant runs on. The integration itself stays compatible with Python 3.11+ (Home Assistant 2024.1+).

## License and disclaimer

This is a **personal hobby project** under the **[MIT License](LICENSE)**, with **no warranty** and no promise of maintenance. Forks are welcome. It is **not** a medical device and gives no medical advice. **The author and contributors accept no liability** for misuse, reliance on displayed values, failed automations or delayed data. Read [docs/disclaimer.md](docs/disclaimer.md) before installing.
