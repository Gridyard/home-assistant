# gridyard for Home Assistant

Home Assistant integration for the [gridyard](https://gridyard.de) reader, a reading head for your meter. Home
Assistant reads the device in your home network, without a gridyard account and without the gridyard cloud.

**Status:** first release. Something does not work? [Open an issue](https://github.com/Gridyard/home-assistant/issues),
without setup codes, keys or readings.

## Requirements

- Home Assistant 2026.10 or later
- a gridyard reader with firmware that offers the local API, in mode *Local* or *Cloud and local*
- Home Assistant and the device in the same network, or the device reachable from Home Assistant by its IP address

## Installation

Install with [HACS](https://www.hacs.xyz/):

[![Open the repository in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Gridyard&repository=home-assistant&category=integration)

1. Select the button, or add `https://github.com/Gridyard/home-assistant` to HACS as a custom repository of type
   *Integration*.
2. Download *gridyard* in HACS.
3. Restart Home Assistant.

Without HACS, copy `custom_components/gridyard` into the `custom_components` folder of your Home Assistant
configuration and restart Home Assistant.

## Setup

### 1. Put the device on your Wi-Fi

| Way | How | Mode | Available |
| --- | --- | --- | --- |
| gridyard app without an account | *Without an account, only for Home Assistant* on the sign-in screen: scan the label, choose the meter, choose the Wi-Fi | Local | yes |
| Home Assistant only | with the WPS button of your router; Home Assistant then finds the device | Local | with a later firmware release |
| gridyard app with an account | during setup, switch on *Also local for Home Assistant* | Cloud and local | yes |

In mode *Local* the device sends nothing to gridyard. In mode *Cloud and local* it keeps sending readings to your
gridyard account, and Home Assistant reads the same values locally.

### 2. Add the device in Home Assistant

1. Home Assistant finds the device on your network and shows it under **Settings → Devices & services**. Select
   **Add**. If it does not appear, add the integration *gridyard* and enter the IP address or host name of the
   device.
2. Enter the 12-character setup code from the label of the device. If the device has its own local password, Home
   Assistant asks for that instead.
3. If the device has no meter profile yet, let the device detect your meter, or choose it from the list. Detection
   usually takes less than a minute, at most 3 minutes. Encrypted meters also need the 32-character meter key from
   your metering point operator. The device restarts with the profile; Home Assistant waits up to a minute for it.

## What you get

- **Sensors** for each value the meter profile reads: energy, power, voltage, current and more, per tariff and
  phase. A value the meter does not send is unavailable, for example the power until you
  [unlock the meter with its PIN](#repairs). With older firmware a sensor appears once the meter sends its value.
- **Power** in W, positive for import, also for a meter that sends none: from import minus export, or from the sum of
  L1 to L3. It needs every value in one unit, else the sensor is missing or unavailable. Import alone gives no *Power*.
- **Diagnostic sensors:** *Meter* (state of the meter connection), *Data quality*, *Mode*, *Meter profile*,
  *Wi-Fi network*, and disabled by default *Wi-Fi signal* and *Self-check*. *Wi-Fi network* is the name of the Wi-Fi
  stored on the device, read on setup; it stays unknown without one and with firmware that does not report it.
  *Self-check* says whether power, meter readings and phases fit together, as the device works out itself. A result
  takes from half an hour to some days; it stays unknown with firmware that has no self-check.
- **Firmware update** entity, see [Firmware updates](#firmware-updates).
- **Diagnostics download** without host, setup code, local password, meter key, readings or the name of an own meter
  profile; the device ID is shortened. It contains the Wi-Fi name; the log never does.

Home Assistant reads the device every 5 seconds. When the meter delivers no usable data, the value sensors become
unavailable; the diagnostic sensors say why.

### Energy dashboard

*Energy import* and *Energy export* are meter readings in kWh. In the energy dashboard settings, add *Energy import*
as grid consumption and *Energy export* as return to grid. Prices are set there too; the integration has no tariff
settings of its own.

### evcc

[evcc](https://evcc.io) uses the device as its grid meter through Home Assistant, with the *Home Assistant* meter of
evcc ([documentation](https://docs.evcc.io/en/smarthome/home-assistant), evcc 0.319.1):

1. In evcc under **Configuration**, add the grid meter and choose *Home Assistant* as the manufacturer.
2. Choose your Home Assistant instance and authorise evcc; Home Assistant opens its login page for that. If evcc
   runs as an app in Home Assistant, choose `http://supervisor/core`; it is authorised already.
3. Assign the sensors of the device, then select **Validate & save**:

| evcc field | Sensor |
| --- | --- |
| Power Entity | *Power* |
| Energy Entity | *Energy import* |
| Return Energy Entity | *Energy export* |
| L1–L3 Current Entity, L1–L3 Voltage Entity (optional) | *Current L1* to *L3*, *Voltage L1* to *L3* |

*Power* is positive for import from the grid and negative for export, as evcc expects of a grid meter. If your meter
reports only *Power import* and *Power export*, create a template sensor helper in Home Assistant with the unit W and
the following state, and assign it as *Power Entity*. While a sensor is unavailable, the helper stays unknown
instead of reporting a wrong value:

```jinja
{{ (states('sensor.sm_xxxxxx_power_import') | float - states('sensor.sm_xxxxxx_power_export') | float)
   if has_value('sensor.sm_xxxxxx_power_import') and has_value('sensor.sm_xxxxxx_power_export') else none }}
```

### Usage report

The blueprint *gridyard usage report* sends the energy used yesterday, last week or last month to your phone, like
the usage reports of the gridyard app:

| Report | When | Example (German, the default) | Example (English) |
| --- | --- | --- | --- |
| Day | every day, for yesterday | *Gestern 8,4 kWh* · 12 % weniger als im Schnitt der Woche davor. Eingespeist 5,1 kWh. | *Yesterday 8.4 kWh* · 12% less than the average of the week before. Exported 5.1 kWh. |
| Week | on Mondays, for Monday to Sunday | *Letzte Woche 61,2 kWh* · Etwa wie die Woche davor. Gestern 8,4 kWh. | *Last week 61.2 kWh* · About the same as the week before. Yesterday 8.4 kWh. |
| Month | on the 1st, for the month before | *November 262,0 kWh* · 5 % mehr als im Vormonat. Gestern 8,4 kWh. | *November 262.0 kWh* · 5% more than the month before. Yesterday 8.4 kWh. |

If several reports are due on one day, only the longest period comes, so there is at most one notification a day.
The day report compares with the average of the 7 days before (at least 4 with statistics), the week and month
reports with the whole period before; within ±3 % the text says *about the same*.

[![Import the blueprint into Home Assistant](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2FGridyard%2Fhome-assistant%2Fmain%2Fblueprints%2Fautomation%2Fgridyard%2Fverbrauchsbericht.yaml)

1. Select the button to import the blueprint, or import
   `https://github.com/Gridyard/home-assistant/blob/main/blueprints/automation/gridyard/verbrauchsbericht.yaml`
   under **Settings → Automations & scenes → Blueprints → Import blueprint**.
2. Select **Create automation** on the blueprint.
3. Choose *Energy import*, optionally *Energy export*, the notifier of your phone from the Home Assistant app, the
   time, the reports and the language, then save.

The values come from the long-term statistics of Home Assistant through the action
[`recorder.get_statistics`](https://www.home-assistant.io/actions/recorder.get_statistics/): the `change` of each
day in the time zone of Home Assistant. The change follows the statistics sum, which keeps counting when a replaced
meter starts again at zero ([long-term statistics](https://www.home-assistant.io/docs/configuration/long-term-statistics/)).
For the same values as in the app, Home Assistant needs the time zone of your household.

The report is skipped if a day of the period has no statistics, for example while the device was offline; Home
Assistant shows the outage on the device. A report missed while Home Assistant was not running is not sent later.
The report has no costs; Home Assistant shows them in the energy dashboard.

### Widgets

The gridyard app has widgets for the consumption and costs of today, this week and this month. Home Assistant shows
the same with its own helpers, a card and the widgets of the Home Assistant app; the integration needs nothing extra.

1. **Consumption:** under **Settings → Devices & services → Helpers → Create helper → Utility Meter**, create three
   meters with *Energy import* as *Input sensor* and the *Meter reset cycle* *Daily*, *Weekly* and *Monthly*. Turn
   *Periodically resetting* off: the meter then also counts the energy used while the device or Home Assistant was
   offline, like the app. The meters take unit and device class from *Energy import*.
2. **Costs:** set a price for *Energy import* in the [energy dashboard](#energy-dashboard). Home Assistant then adds
   the sensor *Energy import Cost*; create the same three meters with it as *Input sensor*. Home Assistant only
   multiplies the energy by the price, so a standing charge, which the app shares out over the period, is missing.
3. **Bars:** a *Statistics graph* card shows the energy per hour or day from the long-term statistics:

   ```yaml
   type: statistics-graph
   title: Consumption today
   entities:
     - sensor.sm_xxxxxx_energy_import
   stat_types:
     - change
   period: hour
   days_to_show: 1
   chart_type: bar
   ```

   For a week or a month, set `period: day` and `days_to_show: 7` or `31`. The card counts back from now; with an
   *Energy date selection* card on the same view and `energy_date_selection: true` it follows the selected day,
   week or month instead.
4. **On the phone:** add a widget of the [Home Assistant app](https://companion.home-assistant.io/) with one of the
   meters: *Entity State* on Android, *Sensors* or *Details* on iOS (*Details* also on the lock screen). Android
   updates them every 30 minutes while the screen is on by default, iOS about every 15 minutes at best.

Weeks start on Monday and months on the 1st, at 00:00 in the time zone of Home Assistant, like the calendar weeks
and months of the app; for the same values, Home Assistant needs the time zone of your household. A new meter starts
at 0, so its first period counts only from its creation.

### Options

Under **Configure** on the integration entry you can:

- **Detect meter automatically**, for example after your meter was replaced. Meanwhile the device sends no readings.
  If the meter it finds is the one it already reads, nothing changes.
- **Choose meter and settings:** change the meter profile, set a new meter key and switch the firmware update check
  on or off.
- **Create your own meter profile**, for a meter that is not in the list, or **edit** the stored one; see
  [below](#your-own-meter-profile).
- **Delete your own meter profile**, if the device stores one. If the device reads with it, it stops reading the
  meter until you choose a meter again.
- **Remove meter:** the device restarts without profile and stops reading the meter; the meter sensors stay
  unavailable until you choose a meter again. The meter key stays on the device.

Profile and key are stored on the device; changing them restarts it. Detection and removal need firmware that
supports them; older firmware says so and you can still choose the meter from the list.

If the profile changes elsewhere, for example in the gridyard app, the integration reloads within seconds and its
sensors follow the new meter. While the options dialog of the device is open, it waits until the dialog closes.

### Your own meter profile

If the detection receives your meter but does not find a profile that fits, you can create one without new firmware,
in the options and during setup. The device must have received the meter once, so run the detection first.

1. If your meter hides its power until you enter a PIN, enter the PIN first and detect the meter again. A profile
   created without power never reads it, not even after the PIN. The dialog tells you if the power is missing.
2. Home Assistant shows the values the meter sends, with their reading and code, such as
   *Power L1: 150 W (1-0:36.7.0)*. Compare them with the display of the meter and choose up to 16. If the data is
   more than a minute old, the dialog says so and offers to detect the meter again.
3. Enter a name for the meter. The device stores the profile, restarts and reads with it; each value gets a sensor.
4. Do you feed power into the grid? Then the power must have a minus while you do. If it does not, check the sign as
   described [below](#sign-of-the-power).

- The device stores one own profile. It stays when you choose another meter and is then first in the list. Creating
  another one replaces it.
- **Edit your own meter profile** changes its name and values. Everything else stays as it is, also values that the
  meter does not send at the moment. If the device stores another own profile by then, for example from the app, the
  dialog says so and overwrites nothing.
- For a profile that reads the direction separately, the edit dialog shows the power without a minus. Keep the power
  selected, or the profile loses the direction.
- Only values whose code has a clear meaning (OBIS standard) can be chosen; the form lists the others. If your meter
  sends none, [report its codes](https://github.com/Gridyard/home-assistant/issues). The page is public, so leave out
  the readings if you want to keep them private.
- The device listens at 9600 baud during the detection, so a meter that sends at another speed is not received.
  Meters with M-Bus or a Kamstrup interface only work with a profile from the list.
- This needs firmware that supports it; with older firmware the menu entry is missing.

#### Sign of the power

Some SML meters send their power without a sign and the direction separately, as a bit in a status word. Without that
bit your feed-in counts as consumption. While the device reads with your own meter profile, its options have the entry
**Check the sign of the power**:

1. Choose *I am drawing power: read* while you draw power from the grid. A large appliance such as a kettle helps.
2. Choose *I am feeding in: read* while you feed in. Keep the dialog open in between; the order does not matter.
3. Home Assistant compares both and shows the readings with the sign it found. If both are right, store it. The device
   restarts, and everything else in the profile stays as it is.

It suggests nothing if the readings do not clearly show the direction, for example because only one phase fed in or the
power was 0 W. Then read both again. If your meter sends the minus itself, the dialog says so.

#### Suggest your meter for the list

Does your own meter profile work? **Suggest your meter for the list** in the options of the device helps others with the
same meter: once it is in the firmware, the device recognizes it by itself.

1. Enter manufacturer and model from the type plate, not the meter number.
2. The dialog shows the whole suggestion: how the device reads the meter, and the codes the meter sends with their unit.
   It contains no readings, no meter number, no meter key, nothing about your device and not the name of your profile.
3. Sign in to GitHub and open the link. The form in
   [Gridyard/firmware](https://github.com/Gridyard/firmware/issues) is filled in; check it and submit it. Home Assistant
   sends nothing itself. The page is public and shows your GitHub name.

### Repairs

- **No power reading?** The meter sends no power, usually until it is unlocked with the PIN from your metering
  point operator. The notice appears when a detection finds such a meter, or after 5 minutes without power although
  the meter profile reads it; the latter needs firmware that lists the values of the profile. It explains the steps
  and disappears once power arrives or the profile changes.
- **New meter?** The device has read no valid values for 30 minutes although a signal arrives, the meter reports
  another meter number, or its reading jumped and it sends no number to tell. Let the device detect the new meter in the
  options; the notice disappears after that. A notice about missing values also goes once valid ones arrive, one about
  a jumped reading after 24 hours.
- **Meter reading jumped:** the reading is far from the previous one, but the meter number is the same. Compare the
  reading and the power with the display of the meter; if they do not match, choose the right meter in the options. The
  notice disappears after 24 hours.
- **Values do not fit together:** the self-check of the device found a contradiction, such as a power ten times too high
  for the meter reading. The notice names the likely cause. Compare the values with the display of the meter; if they do
  not match, let the device detect the meter again or edit your own meter profile. The notice disappears once the values
  fit, when the profile changes, or when the meter no longer sends the values for the check.

## Firmware updates

Every 6 hours the integration reads the manifest of the hardware variant the device reports, such as
`smartmeter-8mb.json`, from the latest release in [Gridyard/firmware](https://github.com/Gridyard/firmware). It offers
new firmware as an update if the manifest names the same variant. A release without a manifest for the variant offers
nothing. A device that reports no variant gets no offer and the integration reads nothing for it; it needs a newer
firmware over USB first. Once the device reports another variant, the integration reads its manifest right away. The integration downloads the image, checks its size and SHA-256, sends it to the
device and waits until the device confirms the new version after a trial boot, which takes 1 to 10 minutes. If the
trial boot fails, the device runs the previous version again and Home Assistant says why: a restart during the trial
boot (also a power cut), too little memory, no connection to the gridyard server, or no reading from the meter. GitHub sees the address of your Home Assistant server.
Switch the check off in the options of the integration; then no request goes to GitHub.

## Privacy

- In mode *Local* the device connects to nothing outside your network, and neither the integration nor the
  gridyard app without an account sends anything to gridyard.
- The integration collects no telemetry. Its only request outside your network is the firmware update check at
  GitHub, which you can switch off.

## Security

- The integration and the device talk over an encrypted session (ESP-IDF Security 2) that needs the setup code
  or, if one is set, the local password of the device. Without it, nobody in your network can read or change the device.
- The setup code on the label is permanent and cannot be changed. Anyone who knows it, for example a flatmate or a
  previous owner, can read the values and change the meter profile from inside your Wi-Fi. Keep the label private.
- Newer firmware can have its own local password instead; the setup code then no longer opens the local connection.
  Home Assistant cannot set this password, but asks for it as soon as the device takes nothing else.
- If you give the device away or get it second-hand, factory reset it and put it on a Wi-Fi the previous owner
  cannot reach.
- Home Assistant stores the host, the setup code and the local password in plain text in its configuration directory
  (`.storage/core.config_entries`), like the credentials of other integrations. Anyone who can read that directory
  can connect to the device in your home network.

To report a vulnerability, see [SECURITY.md](SECURITY.md).

## Troubleshooting

| Problem | What to do |
| --- | --- |
| The device is not found | Discovery uses mDNS, which does not cross VLANs or subnets. Add the integration by hand with the IP address of the device, and give the device a fixed address in your router |
| *Enter only the IP address or host name* | Leave out `http://`, a port such as `:80` and anything after the address |
| *The device rejected the setup code* | Check the code on the label: 12 characters, no I, L, O or U. Home Assistant asks again for a code that worked before only after five rejections in a row |
| *The device rejected the local password* | Enter the password that was set on the device, not the code from the label; upper and lower case count. If nobody knows it, factory reset the device: the setup code then works again, and you set up Wi-Fi and meter anew |
| *Another gridyard device answers at the address of this entry* | The router gave the address to another device. Home Assistant updates the address once it finds the right device; if it does not, give each device a fixed address in your router |
| *The device takes no login right now* | After a failed login, also of another app, the device refuses every login for up to 5 minutes, even with the right code. Wait, then try again. A device that is already set up needs nothing: Home Assistant keeps trying |
| *The firmware of the device does not support Home Assistant yet* | Update the firmware of the device |
| Only the power sensors are unavailable | The meter is probably locked, see *No power reading?* under [Repairs](#repairs) |
| Sensors become unavailable | Check the diagnostic sensor *Meter*. The local API is off in mode *Cloud* and while the setup window of the device is open |

### Known limitations

- The device accepts one client at a time. Another tool that connects to it, for example `esp_prov`, closes the
  session of Home Assistant.
- The Wi-Fi of the device cannot be changed from Home Assistant; use WPS or the gridyard app.
- The polling interval is fixed at 5 seconds.

## Removal

Delete the integration entry under **Settings → Devices & services → gridyard**, then remove *gridyard* in HACS.
The device keeps running in its mode. To take it off your network or to hand it on, factory reset it: hold its
button for at least 12 seconds, release it, then press it briefly within 5 seconds.

## Development

For maintainers. Rules for contributions: [AGENTS.md](AGENTS.md). Protocol and device logic live in the library
[`gridyard`](https://github.com/Gridyard/python-gridyard); this repository maps it to Home Assistant.

### Set up

**Where:** a clone of this repository. **Needs:** Python 3.14, as in CI.

```sh
python3.14 -m venv .venv
.venv/bin/pip install -r requirements_test.txt   # test harness, ruff and the library, all pinned
```

`requirements_test.txt` pins `pytest-homeassistant-custom-component` (and with it the Home Assistant version the
tests run against), `ruff`, and `gridyard`: from a commit of the library repository as long as the version in
`manifest.json` is not on PyPI.

### Lint and test

```sh
.venv/bin/ruff check            # lint; rules in pyproject.toml
.venv/bin/ruff format --check   # formatting; `ruff format` fixes it
.venv/bin/pytest                # all tests in tests/
```

Success: all three end without errors. CI ([ci.yml](.github/workflows/ci.yml)) runs them on every push and pull
request, together with hassfest (the manifest, translation and structure check of Home Assistant) and the HACS action.

- The tests need no device: `tests/conftest.py` replaces `GridyardClient` with a mock that answers with the examples
  of the local API contract in `tests/fixtures/` (synthetic values; source in its README). Firmware manifest and image
  are mocked as well.
- `tests/snapshots/*.ambr` hold the expected sensors and diagnostics. After an intended change, update them with
  `.venv/bin/pytest --snapshot-update` and review the diff.
- `tests/test_blueprint.py` runs the blueprint against recorder statistics of a frozen date.

### Test with a device

**Where:** a Home Assistant test instance in the same network as a device with the local API.

1. Copy `custom_components/gridyard` into `custom_components/` of the configuration directory and restart Home
   Assistant. Home Assistant installs the library from `requirements` in `manifest.json` (`gridyard==<version>`) with
   pip, so that version must be on PyPI. Success: *gridyard* appears under **Add integration**.
2. Turn on debug logs: **Settings → Devices & services → gridyard → ⋮ → Enable debug logging**, or in
   `configuration.yaml`:
   ```yaml
   logger:
     logs:
       custom_components.gridyard: debug
   ```
   Success: **Settings → System → Logs** shows a line `Finished fetching gridyard data …` every 5 seconds. Turning
   debug logging off in the UI downloads the log.
3. Add the device as in [Setup](#2-add-the-device-in-home-assistant).
4. Firmware updates against a release server of your own: set `GRIDYARD_MANIFEST_URL` in the environment of Home
   Assistant to the address of its manifests, with `{variant}` for the variant (for example
   `http://192.0.2.20:8000/{variant}.json`), and restart. Without it, the integration reads the latest release of
   [Gridyard/firmware](https://github.com/Gridyard/firmware).

To talk to a device without Home Assistant, use `gridyard-check` of the
[library](https://github.com/Gridyard/python-gridyard#usage).

### Release

1. New library version needed? Release it first
   ([library releases](https://github.com/Gridyard/python-gridyard#release)), then set `gridyard==<version>` in
   `requirements` of `custom_components/gridyard/manifest.json` and as the `gridyard` line of `requirements_test.txt`.
   The integration hides firmware releases whose `min_api` is above `API` of the library.
2. Raise `version` in `custom_components/gridyard/manifest.json` ([Semantic Versioning](https://semver.org/)).
3. In `CHANGELOG.md`, rename `## [Unreleased]` to `## [<version>] - <yyyy-mm-dd>` and add a new empty
   `## [Unreleased]` above it and update the links at the end.
4. Pull request from `stage/<task>` to `main`; CI must pass; a maintainer merges.
5. Create a GitHub release `v<version>` on the merge commit, with the section of `CHANGELOG.md` as its text. HACS offers
   GitHub releases as versions; a tag alone is not enough. Success: HACS shows the new version after its next update.

The minimum Home Assistant version is in `hacs.json` (`homeassistant`) and under [Requirements](#requirements); the
lower bounds of the library's dependencies follow the pins of that Home Assistant version. `.github/workflows/` has no
release workflow: tags and GitHub releases are not automated.

## License

[Apache-2.0](LICENSE)
