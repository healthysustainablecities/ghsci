# Spatial report assets

Copied from legacy GHSCI (global-indicators `08f9614e`,
`process/configuration/assets/`), renamed to lower-case kebab-case. They are
GOHSC branding and illustrations (the cover, the logo, the 25-city map, the
threshold illustrations) and the Creative Commons licence icons, shipped as-is
for parity with the legacy report.

Two changes. `25-city-global-map.svg` has its dots on the walkability scale of
`ghsci/colours.json` at 60 %, to match the map on the next page; they were
legacy's batlow at 40 % (ADR 0031). `cover-background-sage-base-box.svg` drops its two
`mix-blend-mode` declarations (`overlay`, `saturation`). Legacy's renderer
(fpdf2) ignores blend modes and draws the polygons with plain opacity; Typst
honours them, which would change the cover's colours.

| File | Legacy file | sha256 of the legacy file |
|---|---|---|
| `cover-background-sage-base-box.svg` | `cover_background - sage - base box.svg` | `d68857a4606a96f8…` |
| `gohsc-colour-logo-transparent.svg` | `GOHSC - colour logo transparent.svg` | `cc4a90bea6c4d888…` |
| `25-city-global-map.svg` | `25 city global map.svg` | `28df71e7ce982358…` |
| `study-region-legend-patches-administrative.svg` | `study region legend patches_administrative.svg` | `3830f71092dbca06…` |
| `study-region-legend-patches-urban.svg` | `study region legend patches_urban.svg` | `1ecfb48565a355b3…` |
| `study-region-legend-patches-study-region.svg` | `study region legend patches_study region.svg` | `2875eb4dceb71e8a…` |
| `illustrative-density-thresholds-population-no-text.svg` | `illustrative density thresholds - population - no text.svg` | `fc0446580829c353…` |
| `illustrative-density-thresholds-intersections-no-text.svg` | `illustrative density thresholds - intersections - no text.svg` | `515eb0f0e779e4b0…` |
| `cc.svg` | `cc.svg` | `00ce8faff13bc848…` |
| `by.svg` | `by.svg` | `4789d49b35bbf080…` |
| `nc.svg` | `nc.svg` | `710c68b360d6326f…` |
