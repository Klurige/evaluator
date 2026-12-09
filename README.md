# Evaluator

A custom integration for [Home Assistant](https://www.home-assistant.io/).

## Installation via HACS

1. In HACS, open the menu (⋮) → **Custom repositories**.
2. Add `https://github.com/Klurige/evaluator` with type **Integration**.
3. Search for **Evaluator** in HACS and download it.
4. Restart Home Assistant.
5. Go to **Settings → Devices & services → Add integration** and pick **Evaluator**.

## Manual installation

Copy `custom_components/evaluator` into the `custom_components` folder of your
Home Assistant configuration and restart.

## Releasing

Bump `version` in `custom_components/evaluator/manifest.json` and push to
`master`. After validation passes, CI tags the commit and creates a GitHub
release that HACS picks up.
