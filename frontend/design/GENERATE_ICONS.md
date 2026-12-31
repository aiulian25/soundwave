# Generate SoundWave icons

Use Python 3 with Pillow from the backend requirements. From the repository root,
run `bash scripts/update-logo.sh` with the approved `frontend/public/img/logo.png`.
The older `scripts/generate-pwa-icons.sh` calls the same generator.

Under `frontend/public/img/icons/` this replaces square PNGs at 72, 96, 128, 144,
152, 192, 384 and 512 pixels, padded maskable icons at 192 and 512, and the
180-pixel Apple touch icon. It writes a 16/32/48-pixel ICO to both
`frontend/public/img/favicon.ico` and the compatibility path `frontend/public/favicon.ico`.
Screenshots and source SVGs are separate.

Inspect `frontend/design/icon-preview.html`, run `npm test -- toolchain` and
`npm run build` in frontend, then check the served files with
`npm run e2e -- manifest-assets.spec.ts` against the local test stack.
Bump the service worker shell version when changing the branding.
