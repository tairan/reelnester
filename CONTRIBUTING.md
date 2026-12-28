# Contributing

Use Python 3.11 or later on macOS or Linux. The test suite uses the standard library and disposable data. It requires no remote account, media library or API credential.

## Check a change

```sh
mise trust ./mise.toml
mise install
mise tasks validate
mise run doctor
mise run check
mise run smoke
mise run demo -- --state ./test-preview
mise run verify -- --state ./test-preview --root ./test-preview/sample-media --live
```

Review the repository configuration before trusting it. Use `mise run format` to organize imports and format code. Use a new demo directory for each run. Expect three resolved files and one pending file, no extra moves after projection, unchanged sources and a successful live comparison. The demo seeds synthetic responses. It does not exercise live providers.

- Start with a small failing test for the behavior being changed. Use made-up names and identifiers. Include both accepted and rejected examples for matching rules.
- Keep network and storage behind the existing module boundaries. See [architecture](docs/architecture.md). Preserve the read-only preview contract and explicit execution fingerprint and explain any changes to report schemas or cache keys.
- State which tests ran, what changed for users, and which environments or services remain untested.

## Reproduce the toolchain

Use a current mise with lazy tool support. A plain `mise install` installs the pinned Python, uv, Ruff and FFmpeg (including ffprobe). The offline demo and environment-based TMDB credentials do not require SOPS. Run `mise install sops` before using an encrypted configuration. Once `sops_file` is set, failure to read it blocks the request, even with a token in the environment.

`mise run doctor` reports tool versions or installation hints. It exits unsuccessfully for a missing or failed required tool. A missing SOPS is advisory. The diagnostic skips the download that a lazy SOPS shim would normally start. The command does not inspect credentials, user configuration or media. Run `python tools/doctor.py` directly to diagnose an existing PATH without mise installing missing tools.

To update a version, change its pin in `mise.toml`, run `mise install` (and `mise install sops` for SOPS), then repeat the checks above, `mise run benchmark` and the reproducible build below. Compare results in a fresh checkout and review changes to the exported source before merging. CI uses those same tasks and repeats the demo from the installed wheel.

## Build a distribution

The repository pins `uv` and `ruff` in `mise.toml`. Use a fresh or empty output directory. The build needs access to the build backend on its first run. Pass `--offline` when the backend is cached.

```sh
mise run build -- --out-dir dist
mise exec -- python dist/source/tools/build_release.py --offline --out-dir rebuilt
(cd rebuilt && shasum -a 256 -c ../dist/SHA256SUMS)
```

On Linux, `sha256sum --check` can replace `shasum -a 256 -c`. Use the same Python version and build backend for the rebuild. The tool exports an allowlisted `source/` directory, normalizes the source archive, builds a wheel from that archive and checks the files, contents and digests. Checksums compare artifacts from a trusted build. They do not certify publisher identity.

Before sharing, inspect `dist/source` and install the wheel in a fresh virtual environment outside the checkout. Run `reelnester demo` and `reelnester verify` there. Share only the reviewed public export or its verified archives. Building never uploads files.
