# Bundled downloads

`KirraNVRAgent-BuildKit-0.3.5.zip.b64` is the Windows Desktop Agent
BuildKit 0.3.5 zip, base64-encoded (the KirraSyncAU GitHub push path is
UTF-8 only, so the binary zip itself cannot be committed from Muse).
KirraNVR decodes it and verifies size + SHA256 before serving it from
**Sources → 💻 Desktop Agents → ⬇️ Download Windows agent**; a real
`KirraNVRAgent-BuildKit-0.3.5.zip` placed beside it is served instead.

- File: `KirraNVRAgent-BuildKit-0.3.5.zip`
- Size: 60,464 bytes
- SHA256: `314cb2e2b0caca8e6b45b8a6455502139719150f8b86b1c197e034c3d3a86df5`

Decode by hand: `base64 -d KirraNVRAgent-BuildKit-0.3.5.zip.b64 > KirraNVRAgent-BuildKit-0.3.5.zip`
