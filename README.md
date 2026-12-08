# Power Outage Monitor

Home Assistant custom integration that lists **all power outages** and tells them apart from **device reboots** (mini PC updates/restarts, router reboots), using only two uptime sensors:

- the mini PC uptime sensor (e.g. `sensor.192_168_0_9_uptime`)
- the router uptime sensor (e.g. `sensor.archer_ax53_temps_de_fonctionnement`)

## How it works

1. Each uptime sensor value is converted into a **boot timestamp** (the integration handles timestamp sensors, duration-in-seconds sensors, `HH:MM:SS` and `X days, HH:MM:SS` formats).
2. Every 60 s (and on every change of either sensor) each boot timestamp is compared with the previous one. If it moved forward by more than **boot delta** (default 60 s), that device rebooted.
3. The reboot is classified:
   - **Power outage** if the mini PC rebooted and the router booted within **window** seconds of it (default 1800 s): both devices lost power at the same time.
   - **Mini PC reboot** if only the mini PC rebooted (update, manual restart, crash).
   - **Router reboot** if only the router rebooted (router update, manual restart).
4. A check 45 s after Home Assistant starts catches reboots that happened while HA itself was down (e.g. during a power cut).
5. A restart of Home Assistant alone changes neither boot timestamp, so it is ignored.
6. State is persisted with HA `Store` and survives restarts and power cuts (last 100 events kept).

## Requirements

- The mini PC must **power on automatically after a power cut**: BIOS setting `Restore on AC Power Loss` = `Power On`.
- The router must be on **mains power (not on a UPS)**, so it also reboots during a real outage.
- Both uptime sensors must exist in Home Assistant.

## Installation

### Via the Home Assistant Marketplace (recommended, HA 2026.11+)

1. Create a **release** on this repository (Releases > Draft a new release, tag `v1.1.0`) so the Marketplace can detect the version.
2. In HA: **Settings > Devices & Services > Marketplace > ⋮ (top right) > Custom repositories**, add `https://github.com/superfactsheet/ha-power-outage-monitor` with category **Integration**.
3. Install **Power Outage Monitor**, then **restart Home Assistant**.

### Via HACS

1. HACS > ⋮ > Custom repositories: add `https://github.com/superfactsheet/ha-power-outage-monitor`, category **Integration**.
2. Install **Power Outage Monitor** and restart HA.

### Manual

Copy `custom_components/power_outage_monitor/` into your `config/custom_components/` folder and restart HA.

### Update from 1.0.0

Upload the new files over the old ones (or reinstall via the Marketplace after publishing release `v1.1.0`), restart HA. Your counters and history are preserved.

## Configuration

**Settings > Devices & Services > Add integration > Power Outage Monitor**, then fill in:

| Field | Example | Meaning |
| --- | --- | --- |
| Name | Power Outage Monitor | Integration instance name |
| Mini PC uptime sensor | `sensor.192_168_0_9_uptime` | uptime sensor of the mini PC |
| Router uptime sensor | `sensor.archer_ax53_temps_de_fonctionnement` | uptime sensor of the router |
| Power outage window (s) | 1800 | max delay between PC and router boot to call it an outage |
| Boot change threshold (s) | 60 | min boot timestamp jump to count as a reboot |

## Entities created

| Entity | Type | Description |
| --- | --- | --- |
| `binary_sensor.<name>_recent_power_outage` | binary sensor (problem) | ON for 60 s after each power outage; attributes: `total_coupures`, `total_redemarrages_pc`, `total_redemarrages_routeur`, `derniere_coupure*`, `historique` (last 10 events) |
| `sensor.<name>_last_outage_start` | timestamp | estimated start of the last outage |
| `sensor.<name>_last_outage_duration` | duration (min) | estimated duration of the last outage |
| `sensor.<name>_power_outage_count` | counter | total power outages |
| `sensor.<name>_mini_pc_reboot_count` | counter | total mini PC only reboots |
| `sensor.<name>_router_reboot_count` | counter | total router only reboots (since v1.1.0) |

## Dashboard example

```yaml
type: vertical-stack
cards:
  - type: entities
    entities:
      - binary_sensor.power_outage_monitor_recent_power_outage
      - sensor.power_outage_monitor_last_outage_start
      - sensor.power_outage_monitor_last_outage_duration
      - sensor.power_outage_monitor_power_outage_count
      - sensor.power_outage_monitor_mini_pc_reboot_count
      - sensor.power_outage_monitor_router_reboot_count
  - type: history-graph
    entities:
      - binary_sensor.power_outage_monitor_recent_power_outage
    hours_to_show: 168
```

## Changelog

- **v1.3.0**: deferred classification. If the router sensor reading is missing or stale when the PC boots (e.g. HA just started after a power cut and the router has not reconnected yet), the event is kept pending and reclassified as a power outage as soon as the router reading comes back within the window (timeout 1 h). Fixes real outages being misclassified as PC reboots when the router takes time to reconnect.
- **v1.2.1**: fix Repairs issue import for HA 2026.11+ (`homeassistant.helpers.issue_registry` instead of the removed `homeassistant.issues`).
- **v1.2.0**: bundles `examples/dashboard.yaml` in the release and shows a Repairs issue with a direct link to it after setup. No behavior change.
- **v1.1.0**: added router only reboot detection and the `router_reboot_count` sensor plus the `total_redemarrages_routeur` attribute.
- **v1.0.0**: initial release. Power outage vs mini PC reboot classification, 4 sensors, 1 problem binary sensor, EN/FR translations.

## Notes

- The outage start/duration are **estimates**: the start is the last moment HA saw the device alive before the gap, and the duration runs until it booted again.
- Events are stored in `.storage/power_outage_monitor_<entry_id>`; the recorder history of the sensors is purged like any other entity (default 10 days).

## Français

L'intégration distingue les vraies coupures de courant (PC et routeur redémarrés en même temps) des redémarrages seuls du mini PC ou du routeur. Installation via le Marketplace HA (dépôt personnalisé) ou HACS, puis redémarrage de HA et ajout de l'intégration avec les deux capteurs d'uptime.
