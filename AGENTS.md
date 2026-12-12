# Repository instructions

## Project

This repository contains the Ariston NET custom integration for Home Assistant. The integration uses the separately published `ariston` Python package for cloud API access. Keep Home Assistant setup, coordinators, entities, and API client behavior in their respective projects.

## Code map

- `custom_components/ariston/manifest.json` declares the integration version and pinned runtime package.
- `custom_components/ariston/__init__.py` sets up config entries, coordinators, platforms, services, and setup rate-limit handling.
- `config_flow.py` implements account setup and integration options.
- `coordinator.py` schedules device, energy, and bus-error updates and translates Ariston rate limits into Home Assistant update failures.
- `const.py` defines integration keys and default scan intervals.
- `climate.py`, `sensor.py`, `binary_sensor.py`, `number.py`, `select.py`, `switch.py`, `water_heater.py`, `energy.py`, `entity.py`, and `revision.py` implement platforms and shared entity behavior.
- `tests/` contains fixture-based config-flow, coordinator, platform, entity, and sensor tests.
- `.github/workflows/` runs pytest, hassfest, HACS validation, CodeQL, and release packaging.

## Ariston API dependency

The protocol client lives in [python-ariston-api](https://github.com/fustom/python-ariston-api). Make protocol, retry, and transport changes there. For a dependency update, keep these files aligned:

- `custom_components/ariston/manifest.json`
- `requirements.txt`
- `requirements_test.in`
- `requirements_test.txt`

Use a published API package version. Regenerate the test lock after changing `requirements_test.in`; do not edit its package hashes by hand. The manifest's `version` is the integration release version and is separate from the `ariston` package version.

The dependency update in this branch sets integration version `0.20.20` and API pin `ariston==0.19.27`. Later releases can change these values; read `manifest.json` for the current versions. API `0.19.27` uses smaller GALEVO property requests after a failed large batch, stops property recovery when it receives HTTP 429, and redacts known private fields from debug JSON while preserving the returned response. Keep tests for these behaviors in the API package.

## Polling and rate limits

The default intervals are 180 seconds for device and zone state, 60 minutes for energy data, and 600 seconds for bus errors. The options flow lets users change these intervals.

The integration creates a main device coordinator and optional energy and bus-error coordinators. A 429 during setup raises `ConfigEntryNotReady`; a 429 during a refresh becomes `UpdateFailed`. The API client's block is shared by coordinators that use the same client. The setup cooldown below is a separate per-entry guard. Respect the retry delay from the API client and keep Home Assistant's scheduled retry after the known block expires.

When setup has no known retry delay, the integration starts with a 60-second cooldown and doubles it after repeated blocks, up to 900 seconds. It keeps this state in Home Assistant memory per config entry and API account/URL, and clears it after successful setup or when the account/API URL changes. It does not survive a Home Assistant restart. Test first setup and later polling separately when changing rate-limit behavior.

## Tests and checks

CI runs on Ubuntu 24.04 with Python 3.14.2. Install the hash-locked test dependencies and run the test suite:

```sh
python -m pip install --require-hashes --only-binary=:all: -r requirements_test.txt
python -m pytest
```

Pytest coverage is configured in `pyproject.toml` and must remain at or above 90% for `custom_components.ariston`. Pull requests also run hassfest, HACS validation, and CodeQL.

Regenerate the test lock after editing `requirements_test.in`:

```sh
uv pip compile requirements_test.in --python 3.14.2 --python-version 3.14.2 --universal --generate-hashes --refresh-package ariston --output-file requirements_test.txt
```

Confirm the hashes match the published package and run `git diff --check`. The pytest Home Assistant fixtures may not run on Windows because `fcntl` is unavailable; use the Linux CI test result for that environment.

## Releases and privacy

Set the integration version in `manifest.json`. Publishing a GitHub release runs the release workflow, which creates and uploads the integration ZIP. The current minimum Home Assistant version in `hacs.json` is `2026.10.4`; keep it accurate when changing compatibility.

Do not log credentials, tokens, cookies, or full request bodies. The API package keeps JSON debug logs but redacts known private fields. Gateway, device, and account IDs remain visible for diagnostics; remove those IDs and other account details before sharing logs, as described in the README.
