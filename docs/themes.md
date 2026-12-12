# Themes

In 1.0.7, the four palettes under **Panel → Colours** are **Estuary**,
**Violet Dusk**, **Pine Shadow** and **Oxblood**. See the
[current add-on guide](kodi-addon.md#settings). The JSON files and
`theme-overrides.json` below describe the upstream skin adapter configuration.

Bundled themes are `generic.json` and `pellucid.json`. Theme selection defaults
to Auto based on `xbmc.getSkinDir()`.

Users may place `theme-overrides.json` below
`special://profile/addon_data/script.kodi.xray/`. Overrides are recursively
merged at runtime and survive addon updates. Layout coordinates use the
1920×1080 reference canvas. Invalid override JSON is ignored with a warning.

