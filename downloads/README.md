# Bundled downloads

`KirraNVRAgent-BuildKit-0.3.7.zip.b64` is the Windows Desktop Agent
BuildKit 0.3.7 zip, base64-encoded (the KirraSyncAU GitHub push path is
UTF-8 only, so the binary zip itself cannot be committed from Muse).
KirraNVR decodes it and verifies size + SHA256 before serving it from
**Sources → 💻 Desktop Agents → ⬇️ Download Windows agent**; a real
`KirraNVRAgent-BuildKit-0.3.7.zip` placed beside it is served instead.

- File: `KirraNVRAgent-BuildKit-0.3.7.zip`
- Size: 63,692 bytes
- SHA256: `ece52d5e67e0ebd98c6ef1c57e1edfab2461e1164470bb849142a257e1afe148`

Decode by hand: `base64 -d KirraNVRAgent-BuildKit-0.3.7.zip.b64 > KirraNVRAgent-BuildKit-0.3.7.zip`
