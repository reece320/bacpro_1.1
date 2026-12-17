# Licences: what is missing, and what bacpro ships

Brief, Phase 7: report the missing LICENSE and the dependency licences. This
report does not choose a licence for bacpro; that is the owner's decision.

## 1. bacpro itself has no licence

There is no LICENSE file in the repository, and README's "License and
attribution" section covers trademarks only. In general, without a licence, nobody but
the copyright holder may copy, modify or redistribute bacpro, whether as source
or as the built executable. That holds even where the repository is visible to
others. If others are meant to use it (colleagues, clients, other sites), the
owner should add a LICENSE file and name it in README.

## 2. What the Windows executable and installer bundle

PyInstaller packs the runtime dependencies into `bacpro.exe`. The licences
below were read from each package's own installed metadata (`License-Expression`,
`License` or the licence classifier) in the test environment, at the versions
shown. CI may build with other versions inside the ranges in requirements.txt.

| Package | Version read | Licence (as the package states it) | Role |
|---|---|---|---|
| Flask | 3.1.3 | BSD-3-Clause | runtime |
| Werkzeug | 3.1.9 | BSD-3-Clause | runtime (Flask) |
| Jinja2 | 3.1.6 | BSD License (classifier) | runtime (Flask) |
| itsdangerous | 2.2.0 | BSD License (classifier) | runtime (Flask) |
| click | 8.5.1 | BSD-3-Clause | runtime (Flask) |
| blinker | 1.9.0 | MIT License (classifier) | runtime (Flask) |
| MarkupSafe | 3.0.4 | BSD-3-Clause | runtime (Jinja2) |
| pyserial | 3.5 | BSD | runtime |
| psutil | 7.2.2 | BSD-3-Clause | runtime |
| Python itself | the build's | PSF License (not read from metadata here) | runtime, bundled by PyInstaller |

BSD and MIT licences let you redistribute, on condition that the copyright
notice and licence text go with the copies. **The executable and the installer
ship no third-party licence texts today**: nothing in bacpro.spec,
installer/bacpro.iss or the build scripts collects them. To redistribute, add
a THIRD_PARTY_LICENSES file, built from each package's licence file, to the
installer and the release.

## 3. Build-time tools (not shipped as code, but they shape the output)

| Tool | Licence | Note |
|---|---|---|
| PyInstaller 6.22.3 | "GPLv2-or-later with a special exception which allows to use PyInstaller to build and distribute non-free programs" (its metadata) | The bootloader is inside bacpro.exe; the exception covers that. |
| Pillow | not installed in the test environment; licence not verified here | build-time only (icon conversion) |
| Inno Setup (installer/bacpro.iss) | not verified here | builds the installer; check its licence terms for your use |

## 4. Test-only tools (never shipped)

| Tool | Licence (as stated) | Note |
|---|---|---|
| bacpypes3 0.2.0 | MIT (License field); its classifier says BSD License | the metadata disagrees with itself; either way test-only |
| pymodbus 3.16.3 | BSD-3-Clause | |
| pytest 9.2.0 | MIT | |
| PyYAML 6.0.5 | MIT | |
| bacnet-stack bacserv (MS/TP interop peer) | not verified here | built locally and in CI as a test peer; not distributed |
| Playwright, axe-core, ESLint (Node) | not verified here | browser tests and lint only |

## 5. Assets

`assets/icon.png` and `assets/icon.ico` came in with commit a48eabd ("Add
files via upload"), with no source recorded. The owner should confirm the
right to use them in a distributed executable.

## 6. Trademarks

README states that BACnet is a registered trademark of ASHRAE and Modbus of
Schneider Electric USA, Inc., used only to name the protocols, with no
affiliation. Nothing more is needed for this report.
