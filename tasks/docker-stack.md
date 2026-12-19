# Docker stack rollout

- [x] Check Docker Engine and Compose availability.
- [x] Correct the Docker base image to supported Python 3.13 and pin its verified digest.
- [x] Build the image with hash-pinned server dependencies.
- [x] Export stopped native state without reusing macOS virtual environments.
- [x] Import state into Docker's persistent named volume as UID 10001.
- [x] Rebuild and validate all 24 saved deployment environments for Linux/ARM64.
- [x] Start all five user applications and the console with Compose health checks.
- [x] Verify application IDs/versions, secret record count, ten resource reads and five HTTP paths.
- [x] Check container restart persistence.
- [x] Complete the Linux container test suite and final readiness check.

Final Linux container suite: **242 passed** in 228.59 seconds, with the test-only compiler, process tools, and async plugin installed.
Docker Compose reports healthy; all five user applications and ten resources remain available.

Directory browsing follow-up:

- [x] Add failing API coverage for directory grouping, nested prefixes and folder-only pages.
- [x] Preserve folder prefixes in explorer responses and validate delimiters.
- [x] Add folder rows, breadcrumbs, deep links, back navigation and a flat-list toggle.
- [x] Default uploads to the current folder and preserve all existing object keys.
- [x] Browser-check nested folders, special characters, deep links, uploads and 55-folder pagination.
