# ROUND K — v1.7.1

## 1. Sidebar perimeter gutters
- [x] Move all horizontal padding into a single `.sb-body` gutter (14 px)
- [x] Strip per-widget margins so segmented control, adapter, device-ID, routing, timeout, Scan, chips, log toggle, filter and cards all align
- [x] One scroller only (`.sb-body`); device list no longer clipped

## 2. Obscure / undescribed points
- [x] Add two deliberately obscure AVs to the simulator (AV_17_XDCR, Spare AV 3)
- [x] Row shows only the real name — never an invented description
- [x] Drawer subtitle: "no description on device" in italic grey + object-type legend
- [x] POINT DETAIL Description reads "Not reported by this controller"
- [x] Verified live: no clutter, no invention

## 3. Sidebar clutter on the summary page
- [x] Hide the filter + device-card list while on the discovered-devices summary
- [x] Replace with a "Jump to controller" select (name · instance — address/network)
- [x] Restore the full list when a controller is opened
- [x] Verified live

## 4. Release
- [x] Version 1.7.1 in server, installer, rail footer
- [x] Cache-bust styles.css?v=52, app.js?v=59
- [x] Full test suite green
- [x] Source zip and one-file build rebuilt, smoke test green
- [x] Screenshots refreshed and committed
