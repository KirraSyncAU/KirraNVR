# Bundled downloads

`KirraNVRAgent-BuildKit-0.3.6.zip.b64` is the Windows Desktop Agent
BuildKit 0.3.6 zip, base64-encoded (the KirraSyncAU GitHub push path is
UTF-8 only, so the binary zip itself cannot be committed from Muse).
KirraNVR decodes it and verifies size + SHA256 before serving it from
**Sources → 💻 Desktop Agents → ⬇️ Download Windows agent**; a real
`KirraNVRAgent-BuildKit-0.3.6.zip` placed beside it is served instead.

- File: `KirraNVRAgent-BuildKit-0.3.6.zip`
- Size: 62,995 bytes
- SHA256: `9951fc4ce84c690a5715513bf634e22289deb107ae97c312dd010962a743d0ec`

Decode by hand: `base64 -d KirraNVRAgent-BuildKit-0.3.6.zip.b64 > KirraNVRAgent-BuildKit-0.3.6.zip`
