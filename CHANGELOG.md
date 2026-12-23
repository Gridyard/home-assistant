# Changelog

All notable changes to this integration. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-12-23

First release. It needs Home Assistant 2026.10 or later and a device whose firmware offers the local API.

### Added

- Setup by host and setup code; Home Assistant checks the code over an encrypted session.
- Discovery over mDNS (zeroconf), and a new request for the setup code when the device rejects the stored one
  five times in a row. A single rejection can come from another client that logs in at the same moment.
- The local password of a device that has one, in setup and when it is set, changed or deleted later. If it is new on
  the device, Home Assistant asks for it at once, without a login attempt; a changed one counts as a rejected login.
  The setup code stays stored for the case that the password is deleted.
- Another device at the address of an entry, for example with the same local password, delivers no readings and its
  settings cannot be changed there.
- Meter profile and meter key in setup and options.
- Meter detection by the device in setup and options, with the key of an encrypted meter and the choice between
  similar meters; removal of the meter in the options.
- Your own meter profile in setup and options, for a meter the device does not know: choose from the values the meter
  sends. It can be edited without losing what the meter does not send at the moment, selected again and deleted; a
  profile that the device stored meanwhile is not overwritten. The dialog names old data and a missing power reading
  before it creates a profile.
- A check of the sign of the power for your own meter profile, for meters that send the direction only as a bit: it
  compares a reading while drawing power with one while feeding in and stores the bit once you confirm both readings.
- Suggest the meter of your own profile for the list of the firmware: a GitHub form filled in without readings, meter
  number or anything about the device, which you check and submit yourself.
- Repair issues for a meter that sends no power until it is unlocked with its PIN, after a detection or after
  5 minutes without power, for a suspected new meter with the reason the device gives, and for a meter reading that
  jumped although the meter is the same.
- A repair issue with the likely cause when the self-check of the device finds that power, meter readings and phases
  do not fit together, and a diagnostic sensor with its result, disabled by default.
- Sensors for the values the meter profile reads, per tariff and phase, also before the meter sends them; diagnostic
  sensors for meter state, data quality, mode, meter profile, Wi-Fi network and Wi-Fi signal.
- Sensors for values the meter sends beyond its profile, such as voltage, current and frequency, with firmware that
  reads them. They appear without a reload, also those that the meter sends only once it is unlocked with its PIN.
- A power sensor for meters that send power only per phase, or import and export apart.
- Firmware update entity with a check of the releases in Gridyard/firmware, which can be switched off. It reads the
  manifest of the hardware variant the device reports and offers only releases for that variant. An install waits
  for the whole trial boot of the device, up to 11 minutes, and a failed one says why the device fell back.
- Diagnostics download without host, Wi-Fi name, setup code, local password, meter key, readings or the name of your own
  meter profile.
- Reload when the meter profile changes outside the options, for example in the gridyard app.
- Blueprint *gridyard usage report* for the energy of yesterday, last week or last month as a notification.
- README: widgets for consumption and costs of today, this week and this month with utility meters, a
  statistics graph and the widgets of the Home Assistant app.

[Unreleased]: https://github.com/Gridyard/home-assistant/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/Gridyard/home-assistant/releases/tag/v0.1.0
