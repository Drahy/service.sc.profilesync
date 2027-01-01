# SC Profile Sync releases

Ship every functional change to the addon or its packaged Stream Cinema
navigation and history modules as a new version on the canonical main branch.
Group changes for the same requested fix into one release. Update addon.xml,
the Kra User-Agent and the English release notes. Keep changes to unrelated
optional integrations out of the service release notes.

Run the release tests with the matching installed SC common directory where
available. Build the public feed with tools/build_repository.py and commit
the versioned packages, manifests and checksums with the implementation.
Keep existing versioned packages. The main push verifies the package, tags
that commit and publishes the GitHub release. Check the actual release,
checksums and feed. Separate publication from device installation and from
runtime verification in the handoff.

Check the notebook, Sony and Samsung separately. Preserve ongoing playback,
device-specific fixes, saved positions and credentials. Install the optional
Stream Cinema adapters explicitly on a compatible build. Do not copy user
profiles between devices or include private data in packages. If a device is
unavailable, record the remaining step and resume it when available.
