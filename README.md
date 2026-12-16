# Milo's Car Hunter

Live interactive dashboard & permanent market archive for finding a safe, reliable, fuel-efficient first car (target: **May 2027**) within a **~100-mile radius of Lee's Summit, MO (64086)** — covering the KC metro, everything in between along I-70/US-50 (Warrensburg, **Sedalia**, Marshall, Boonville), **south along I-49 around Nevada, MO** (Harrisonville, Butler, Nevada, Clinton, Fort Scott KS), Lawrence/Topeka/Ottawa KS, St. Joseph MO, and the **Columbia, MO (65203)** corridor.

- **Live Dashboard:** https://hoveys.github.io/kc-car-hunter/
- **Markdown Digest:** [REPORT.md](REPORT.md)
- **CSV Watchlist:** [watchlist.csv](watchlist.csv)
- **Search Profile:** [config.json](config.json)

## Features
- **Permanent Archive (Never Deletes Old Listings):** Every qualifying car found in daily 8:00 AM Central sweeps is archived in `data/inventory.json` with full price history and automatic price-drop tracking.
- **Line-by-Line Lee's Summit, MO 64086 OTD Calculator:** Includes 8.6% MO DMV sales tax (with optional trade-in credit), exact dealer doc fee or ~$550 estimate toggle, $85/$97 MO title/plates/inspection, and a May 2027 monthly savings planner.
- **NHTSA VIN & Recall Audits:** Every VIN is decoded via NHTSA vPIC (verifying engine/turbo status to block VC-Turbo models) and cross-checked against the NHTSA Recalls API.
- **Interactive Shortlisting & Side-by-Side Comparison:** Filter by Max Est. OTD, mileage, model, corridor, AWD, 0 recalls, CPO, or price drops; compare up to 4 vehicles side by side.

## Running a Sweep Update

```bash
python3 scripts/tracker.py batch runs/YYYY-MM-DD.json "Daily KC + Columbia sweep summary"
# Or rebuild dashboard_data.js, watchlist.csv, and REPORT.md from existing archive:
python3 scripts/tracker.py rebuild
```
