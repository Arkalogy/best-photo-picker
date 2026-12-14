# Security Policy

## Supported Versions

| Version | Supported          |
| ------- | ------------------ |
| 0.3.x   | :white_check_mark: |
| 0.2.x   | :x:                |
| 0.1.x   | :x:                |

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security bugs.

The preferred channel is **[GitHub Private Vulnerability Reporting](https://github.com/Arkalogy/best-photo-picker/security/advisories/new)** — click "Report a vulnerability" on that page and GitHub creates a private security advisory. This keeps the report off the public timeline while we investigate, and the advisory becomes the workspace for the fix + CVE coordination.

If GitHub PVR is unavailable for any reason, file a public issue with the `[security]` tag containing only "I'd like to report a security issue, please contact me" plus a way to reach you — the maintainer will reply to set up a private channel before you disclose any details. Do **not** include reproduction steps in the public issue.

For urgent security matters you can also email **support@arkalogy.com**. (GitHub's `users.noreply.github.com` addresses don't deliver mail — don't email those.)

**What to include:**
- Steps to reproduce (or a minimal proof-of-concept)
- The version you tested against (`bpp --version` or commit SHA)
- The deployment shape (loopback Tauri / `bpp serve --library` / Docker / LAN sharing on)
- Whether you've already disclosed this elsewhere

**What to expect:**
- Acknowledgement within 48 hours
- A coordinated disclosure timeline before any public mention
- Credit in the release notes / advisory unless you ask to remain anonymous

## Threat Model & Trust Assumptions

The full threat model — trust assumptions, scope, what's in/out of bounds, and the extension hooks for hardening into a multi-user or internet-facing deployment — lives in [`docs/security.md`](docs/security.md). The summary below is what's true for the v0.2.x line:

**Designed for single-user, local-network deployments**:

- **Loopback (Tauri desktop / local browser)** authenticates via a per-boot app session token rendered into the page's `<meta name="auth-token">` tag. The page itself renders only to a caller presenting the one-time `?_boot=` key `bpp serve` prints (the desktop app passes its own key to the server); `--open-loopback` restores the open page for single-user setups.
- **LAN clients (phones, tablets, other devices on the same Wi-Fi)** authenticate via a *persistent* share token **plus** a TOFU (Trust-On-First-Use) device-pairing flow — the owner explicitly approves each new device from the Mac before it can browse the library. Approval is per-fingerprint cookie, not per-token.
- **No telemetry or cloud account.** Photo originals and library contents are not uploaded for analysis, scoring, or selection. External network calls are limited to documented app features (the README's Privacy section has the full host list):
  - **Model registry check** — every bpp process (each CLI command, including `bpp --version`, each server start, and on macOS/Windows each worker process the server spawns) fetches a small Ed25519-signed manifest from `https://arkalogy.github.io/bppicker-registry/registry.json` at import time. HTTPS-only, host-allowlisted (redirects re-checked), 1 MB cap, 10 s timeout; the manifest itself is not cached on disk — only its `manifest_version` is recorded (per registry URL, with timestamps, under the cache directory) so an older signed manifest cannot be replayed; any failure falls back to the bundled registry. Disable with the environment variable `BPP_DISABLE_REMOTE_REGISTRY=1` (any non-empty value). One signing key is trusted today and the overlay quorum is 1 (see [`MODEL_POLICY.md`](MODEL_POLICY.md)).
  - **Model downloads** — fetched on first use of a feature that needs a missing model, from the original publishers (Google's MediaPipe storage, OpenCV's opencv_zoo, OpenAI's CDN for the CLIP tokenizer vocab, Ultralytics' and insightface's GitHub releases, NudeNet's GitHub repository) or from third-party re-hosts (Hugging Face mirrors of CLIP and SCRFD; the `simple-lama-inpainting` GitHub release for the LaMa weights). In the app, analysis asks before downloading; the CLI downloads missing models without asking. **All** bpp-managed model downloads — including the LaMa inpainting weights (only when `bppicker[inpaint]` is installed and the user clicks "Remove object") — enforce a SHA-256 pin + timeout via `bpp.utils.download.download_file()`. For LaMa specifically, bpp pre-fetches the weights itself and passes the verified path to `simple_lama_inpainting` via its documented `LAMA_MODEL` env-var override, so the library's unsafe internal `torch.hub.download_url_to_file(..., hash_prefix=None)` path never runs.
  - **Runtime dependency installs** — only when the user clicks Install (the face-recognition offer before an analysis, or the editor's Remove object tool), the app shells out to `pip install` to fetch optional packages from PyPI. TLS-only trust; transitive dependencies are NOT hash-pinned, so the user is implicitly trusting PyPI to the same degree as `pip install` from a terminal would. (The Mac desktop app already bundles these packages.)
  - **Update check** — about 5 s after the UI loads, the server calls api.github.com to see if a new version is out (cached 24 h). Can be turned off in Settings → App; the switch is stored in that browser's localStorage, so it is per-browser, not per-install.
  - **Map tiles** — only when a map is on screen (Map view, or the location map in the full-size viewer for a geo-tagged photo): the browser fetches OpenStreetMap tiles around the photo's coordinates.
  - **LAN sharing** — only when explicitly enabled; never traverses the internet (LAN-only by design).
- **Plugins are off by default and load only with explicit opt-in.** Any package on the venv path that declares a `bpp.plugins` setuptools entry-point can run arbitrary `setup()` code at process start, with the same privileges as bpp itself — filesystem, network, library access. To prevent a malicious or compromised package from auto-executing, plugin loading requires `BPP_ENABLE_PLUGINS=1` to be set in the environment. Without it, `bpp.plugins` entry-points are ignored and a one-shot INFO log records why. Plugin authoring contract + extension-point list lives in [`docs/plugins.md`](docs/plugins.md). Treat plugins like editor extensions: install only from sources you trust.
- **All metadata is local SQLite**, with WAL mode + atomic backups before mutating migrations.
- **HTTP, not HTTPS**, by default. The threat model assumes a trusted LAN. For untrusted networks (coffee shops, conference Wi-Fi), don't enable LAN sharing — or run bpp behind a TLS-terminating reverse proxy. The auth layer in `bpp/web/share.py` exposes a clean seam for swapping in OAuth/JWT/proxy-auth without rewriting the Flask integration; see `docs/security.md` for the principal/scope shape.

**In scope** for security reports:
- Authentication / authorization bypasses (app token, share token, device trust)
- Path traversal / arbitrary file access via API parameters
- Injection (SQL, command, template) in any blueprint
- Token leakage in logs, response bodies, or front-end state
- LAN-share token reuse / replay attacks
- Unsafe subprocess handling (analyze worker, video trim, ffmpeg) — e.g. argument injection via file names or parameters

**Out of scope**:
- Rate-limiting beyond the phone-pairing endpoint (not a hardening target for v0.2.x)
- DoS via expensive CPU work — the photo collection itself is the workload; analysis cost is by-design unbounded
- Anything requiring physical access to the host machine
- Issues in third-party dependencies — please report those upstream first
