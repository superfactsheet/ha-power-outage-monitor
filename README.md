# Power Outage Monitor

Home Assistant custom integration that lists **all power outages** and tells them apart from **device reboots** (mini PC updates/restarts, router reboots), using only two uptime sensors:

- the mini PC uptime sensor (e.g. `sensor.192_168_0_9_uptime`)
- the router uptime sensor (e.g. `sensor.archer_ax53_temps_de_fonctionnement`)

## How it works

1. Each uptime sensor value is converted into a **boot timestamp** (the integration handles timestamp sensors, duration-in-seconds sensors, `HH:MM:SS` and `X days, HH:MM:SS` formats). When a boot timestamp moves forward by more than **boot delta** (default 60 s), the uptime has **rolled back**: that device rebooted.
2. Every 60 s (and on every change of either sensor) each boot timestamp is compared with the previous one.
3. The reboot is classified:
   - **Power outage** if the mini PC uptime rolled back **and the router uptime also rolled back within window seconds of the PC boot** (default 1800 s): both devices lost power at the same time. The outage is *confirmed by the router uptime rollback*, never by a possibly stale router reading.
   - **Mini PC reboot** if only the mini PC uptime rolled back (update, manual restart, crash).
   - **Router reboot** if only the router uptime rolled back (router update, manual restart).
4. **Outage start and duration come from the mini PC information**: the start is the last heartbeat HA recorded on the mini PC before the gap (`last_seen`, persisted with HA `Store`, so it survives the power cut itself), and the end is the mini PC boot timestamp computed from the PC uptime sensor. Duration = end − start.
5. Right after a power cut, HA starts with the mini PC while the router may not be reachable yet, so the router sensor can still hold a stale reading. The PC event is then kept **pending** (with `last_seen` and the boot timestamps **frozen**, so the start estimate does not drift and the rollback stays detectable) and reclassified as soon as the router sensor produces a fresh reading: router rollback within the window → confirmed outage; no rollback → mini PC reboot (after 1 h timeout at the latest). A check 45 s after Home Assistant starts catches reboots that happened while HA itself was down.
6. A restart of Home Assistant alone changes neither boot timestamp, so it is ignored.
7. State is persisted with HA `Store` and survives restarts and power cuts (last 100 events kept).

## Requirements

- The mini PC must **power on automatically after a power cut**: BIOS setting `Restore on AC Power Loss` = `Power On`.
- The router must be on **mains power (not on a UPS)**, so it also reboots during a real outage (its uptime rollback is what confirms the outage).
- Both uptime sensors must exist in Home Assistant.

## Installation

### Via the Home Assistant Marketplace (recommended, HA 2026.11+)

1. Create a **release** on this repository (Releases > Draft a new release, tag `v1.4.1`) so the Marketplace can detect the version.
2. In HA: **Settings > Devices & Services > Marketplace > ⋮ (top right) > Custom repositories**, add `https://github.com/superfactsheet/ha-power-outage-monitor` with category **Integration**.
3. Install **Power Outage Monitor**, then **restart Home Assistant**.

### Via HACS

1. HACS > ⋮ > Custom repositories: add `https://github.com/superfactsheet/ha-power-outage-monitor`, category **Integration**.
2. Install **Power Outage Monitor** and restart HA.

### Manual

Copy `custom_components/power_outage_monitor/` into your `config/custom_components/` folder and restart HA.

### Update from an older version

Upload the new files over the old ones (or reinstall via the Marketplace/HACS after publishing the release), restart HA. Your counters and history are preserved.

## Configuration

**Settings > Devices & Services > Add integration > Power Outage Monitor**, then fill in:

| Field | Example | Meaning |
| --- | --- | --- |
| Name | Power Outage Monitor | Integration instance name |
| Mini PC uptime sensor | `sensor.192_168_0_9_uptime` | uptime sensor of the mini PC (used for outage start/duration) |
| Router uptime sensor | `sensor.archer_ax53_temps_de_fonctionnement` | uptime sensor of the router (its rollback confirms outages) |
| Power outage window (s) | 1800 | max delay between PC and router boot to call it an outage |
| Boot change threshold (s) | 60 | min boot timestamp jump (uptime rollback) to count as a reboot |

## Entities created

| Entity | Type | Description |
| --- | --- | --- |
| `binary_sensor.<name>_recent_power_outage` | binary sensor (problem) | ON for 60 s after each power outage; attributes: `total_coupures`, `total_redemarrages_pc`, `total_redemarrages_routeur`, `derniere_coupure*`, `derniere_coupure_debut`, `derniere_coupure_fin`, `derniere_coupure_confirmee`, `historique` (last 10 events) |
| `sensor.<name>_last_outage_start` | timestamp | start of the last outage, from the mini PC info (last heartbeat before the gap) |
| `sensor.<name>_last_outage_duration` | duration (min) | duration of the last outage, from the mini PC info (until the PC boot) |
| `sensor.<name>_power_outage_count` | counter | total power outages |
| `sensor.<name>_mini_pc_reboot_count` | counter | total mini PC only reboots |
| `sensor.<name>_router_reboot_count` | counter | total router only reboots |

## Dashboard example

See [`examples/dashboard.yaml`](examples/dashboard.yaml) (bundled in the release; a Repairs issue in HA links to it after setup).

## Changelog

- **v1.4.1**: fixes v1.4.0, which was completely broken (every file had been overwritten with a single corrupted line, so the integration would not load at all). Restores the v1.3.0 code and implements the planned v1.4.0 behavior: outage start/duration are taken from the **mini PC information** (persisted `last_seen` heartbeat as start, PC boot time from the PC uptime sensor as end), `last_seen` and boot timestamps are **frozen while an event is pending**, and an outage is only **confirmed by a router uptime rollback** within the window instead of trusting a stale router reading.
- **v1.3.0**: deferred classification. If the router sensor reading is missing or stale when the PC boots (e.g. HA just started after a power cut and the router has not reconnected yet), the event is kept pending and reclassified as a power outage as soon as the router reading comes back within the window (timeout 1 h).
- **v1.2.1**: fix Repairs issue import for HA 2026.11+ (`homeassistant.helpers.issue_registry` instead of the removed `homeassistant.issues`).
- **v1.2.0**: bundles `examples/dashboard.yaml` in the release and shows a Repairs issue with a direct link to it after setup. No behavior change.
- **v1.1.0**: added router only reboot detection and the `router_reboot_count` sensor plus the `total_redemarrages_routeur` attribute.
- **v1.0.0**: initial release. Power outage vs mini PC reboot classification, 4 sensors, 1 problem binary sensor, EN/FR translations.

## Notes

- The outage **start** is the last moment the mini PC (which runs HA) was seen alive before the gap, and the **end** is the mini PC boot time from its uptime sensor; the **duration** runs between the two. Both come from the mini PC information, persisted across the power cut.
- An outage is only counted when the **router uptime rollback** confirms it (router boot within the window of the PC boot); the event attribute `derniere_coupure_confirmee` shows `router_uptime_rollback`.
- Events are stored in `.storage/power_outage_monitor_<entry_id>`; the recorder history of the sensors is purged like any other entity (default 10 days).

## Français

L'intégration distingue les vraies coupures de courant (PC et routeur redémarrés en même temps, confirmé par le rollback de l'uptime du routeur) des redémarrages seuls du mini PC ou du routeur. Le début et la durée de la coupure sont calculés depuis les informations du mini PC : dernier heartbeat persisté avant la coupure, et boot du PC lu sur son capteur d'uptime. Installation via le Marketplace HA (dépôt personnalisé) ou HACS, puis redémarrage de HA et ajout de l'intégration avec les deux capteurs d'uptime.
