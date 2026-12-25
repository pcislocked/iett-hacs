# İETT — Istanbul Bus Tracker for Home Assistant (v2.1)

**100% Standalone & Serverless** Home Assistant integration for real-time Istanbul bus telemetry, stop departure boards, route monitoring, and city-wide traffic congestion metrics.

No external middleware or proxy server needed — communicates directly with official İETT SOAP, NTCAPI, and İBB TKM endpoints.

The integration needs no `iett-middle` API key. Use tracker entities for background automations or add the [included dashboard card](https://github.com/pcislocked/iett-hacs#lovelace-configuration-examples) for on-demand data. The separate Sarı Hat webpage is optional.

---

## Key Features

- **🌆 4 Automatic Root Sensors:**
  - `sensor.istanbul_trafik_yogunlugu_genel` (%)
  - `sensor.istanbul_trafik_yogunlugu_avrupa` (%)
  - `sensor.istanbul_trafik_yogunlugu_anadolu` (%)
  - `sensor.iett_aktif_filo_boyutu` (Active fleet size; integer-only state, 16 KB SQLite recorder safe)

- **🚏 1a) Stop Tracker:**
  - Search by 6-digit code or name with live direction (`➔ Kadıköy`) and district (`Beşiktaş`) enrichment
  - Route filter: All routes or selected routes passing by the stop
  - Vehicle quantity filter: Nearest N vehicles (1–10) or all approaching vehicles
  - Independent sensors for ETA in minutes and the estimated arrival clock time
  - Configurable entity attributes: Route number, license plate, ETA (min), arrival clock time (HH:MM), coordinates, distance to stop (m), distance to Home Zone / custom point (m), vehicle speed (km/h or mph), and equipment (A/C, WiFi, USB, Accessibility)
  - Optional GPS device tracker for approaching buses

- **🚌 1b) Route Tracker:**
  - Active bus count (with Gidiş/Dönüş direction breakdown)
  - Timetable departures with depar filtering (All depars, Base route only, or Selected depar code)
  - Announcement count, active notice text and binary alert (`binary_sensor.hat_500t_sefer_uyarisi`)

- **🎯 1c) Single Vehicle Tracking:**
  - Kapı No with one or two letters, a hyphen and three to five digits, e.g. `C-1753`
  - Live GPS device tracker (`device_tracker.arac_c_1753_konum`)
  - Real-time plate, speed, route, and status entities (gracefully transitions to "Bilinmiyor" when vehicle is off-duty)

- **📊 On-Demand Lovelace Card (`<iett-card>`):**
  - Works **with or without sensor entities** via built-in WebSocket API
  - Card polling pauses when the browser reports a hidden tab
  - Stop board `time_format` accepts `relative` (default), `absolute` or `both`. Use `max_items` for 1–30 rows.
  - 3 visual themes: `led` (classic LED matrix), `modern` (clean transit cards), and `native` (Home Assistant theme styling)
  - Visual card editor with live search for stops and routes

---

## Installation via HACS

1. In HACS, go to **Integrations** → **Custom repositories**.
2. Add `https://github.com/pcislocked/iett-hacs` as an **Integration**.
3. Install **İETT Istanbul Bus Tracker**.
4. Restart Home Assistant.
5. Go to **Settings** → **Devices & Services** → **Add Integration** → **İETT**.

To refresh the shared fleet cache manually, run `iett.refresh_fleet` in Developer Tools without parameters.
