# Hosted agent installers (EXE / MSI only)

KirraNVR serves the Windows Desktop Agent from
**Sources → 💻 Desktop Agents → ⬇️ Download Windows agent** as the ready
**Setup EXE** or **MSI** only. The installers are large (~145–155 MB) and
are **not in git** — an admin places them in a downloads folder on the
KirraNVR server, and the app verifies size + SHA256 before serving
(admin-only, Range/resume):

- `$KIRRANVR_DOWNLOADS_DIR`, else `<KirraNVR home>/downloads`
  (native/LXC/Docker: `/opt/kirranvr/downloads`), else
  `/srv/kirranvr/downloads`

| File | Version | Size | SHA256 |
|---|---|---|---|
| `KirraNVRAgent-Setup-0.3.7.exe` | 0.3.7 | 144,779,265 bytes | `8d24045473342fcdc6ebcdc8dd368ff7a347c2ed9a558c15652105ea27d323b9` |
| `KirraNVRAgent-0.3.7.msi` | 0.3.7 | 155,279,360 bytes | `98fecf4d28fde3ab30ffe49617472aed33f436ce345e8166aac697c4d3ba1aef` |

Until a file is placed, the download card and endpoint say plainly it is
not hosted yet and where to place it. A file whose size/SHA256 does not
match the table is never served.

The old `KirraNVRAgent-BuildKit-0.3.7.zip.b64` in this folder is a
developer build kit only — KirraNVR does not serve it (no BuildKit
download from the app, for agent or server). Developers build the
EXE/MSI from `agent/` in the repo.
