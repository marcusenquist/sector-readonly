# Sector Alarm for Home Assistant

This is a private Home Assistant integration for local use. It reads alarm,
door lock, smart plug, temperature, humidity, and other supported sensor data
from Sector Alarm. The integration is read-only: it does not provide controls
for the alarm, locks, or smart plugs.

Minimum supported Home Assistant version: **2026.1.0**.

## Install locally

Copy the `custom_components/sector/` directory into the `custom_components/`
directory of your Home Assistant configuration. The resulting path should be:

```text
<Home Assistant configuration>/custom_components/sector/
```

Restart Home Assistant, then open **Settings > Devices & services**, choose
**Add integration**, and select **Sector Alarm**.

## Configure

Enter the Sector Alarm account email and password. If the account has more than
one panel, select the panel to connect. Home Assistant must be able to reach
Sector Alarm's cloud API.

Credentials are stored in the Home Assistant config entry. Read-only behavior
is an integration safeguard, not a separate security boundary against someone
with full control of the Home Assistant server.

On wireless alarm installations, consider the reported **Online** sensor when
assessing whether the alarm state is current.

## Local development and tests

Install the development dependencies with `scripts/setup.sh`. Run the
integration tests with:

```sh
pytest -q
```

The local Sector API faker and its standalone tests are documented in
[`sector_api_faker/README.md`](sector_api_faker/README.md). They can be used to
exercise integration behavior without connecting to a live Sector account.
Run the faker's standard-library tests with:

```sh
python -m unittest sector_api_faker.tests -v
```

## Project files

The Home Assistant integration is in `custom_components/sector/`. Its
`manifest.json` declares the integration metadata and Home Assistant dependency
requirements. `pyproject.toml`, `scripts/`, `tests/`, the API faker, and CI
workflows support local development and quality checks.
