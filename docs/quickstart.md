# English quick start

ReelNester 0.2 creates an offline, reviewable preview of a media library. Previews leave all media in place. You can explicitly apply a verified plan and roll back the latest batch. Its CLI, JSON keys and Python modules use English. The interactive report, match explanations and manual review hints use Chinese.

## Try it offline

Use Python 3.11 or later on macOS or Linux. For the pinned development tools, inspect `mise.toml`, then run `mise trust ./mise.toml`, `mise install` and `mise run check`. No runtime packages, tokens or media are needed. From an extracted source tree, run

```sh
python3 -m reelnester demo --state ./demo-state
```

Choose a new or empty path. Open `demo-state/review.html` in a browser. Expect four files, three verified proposals including a subtitle, and one video routed to manual review. All four original files remain under `demo-state/sample-media`. The replay should report `verification.ok=true` and `projected_moves=0`.

Check both archive digests against a trusted build before installing its wheel. In the distribution directory, use a fresh environment outside the checkout.

```sh
TRY=$(mktemp -d)
python3 -I -m venv "$TRY/env"
"$TRY/env/bin/python" -I -m pip --isolated install --no-index --no-deps ./reelnester-0.2.0-py3-none-any.whl
"$TRY/env/bin/reelnester" demo --state "$TRY/preview"
"$TRY/env/bin/reelnester" verify --state "$TRY/preview" --root "$TRY/preview/sample-media" --live
```

Different builds can share version 0.2.0. Keep the previous environment and record both wheel digests. Finish or roll back any pending execution with the original tools before upgrading. Back up the media, configuration, full state, cache and execution journal. Rehearse on a separate copy and repeat live verification and preflight. See the [distribution check](../CONTRIBUTING.md#build-a-distribution) and [recovery steps](distribution.md).

## Preview real files

Use a trusted local state directory outside the source tree. Choose a separate state directory for each library. A run without an explicit baseline treats ordinary files as new.

```sh
umask 077
python3 -m reelnester all --root ./library --state ./preview
```

For an organized library, use `scan` first, check the returned inventory, and save its `scan_id`. After adding new files, run `all` with `--baseline-scan SCAN_ID` using the same root and state. New, modified and uniquely relocated files enter review. `_Incoming` and `_Review/NeedsIdentification` are reconsidered every time. No preview is automatically promoted to a baseline.

Metadata providers are offline by default. Missing cache records may leave most files unresolved. For online lookups, provide your own `TMDB_ACCESS_TOKEN` via the process environment or specify `sops_file` in a private [TOML config](../examples/local.toml) with an encrypted `themoviedb.access_token`. For the latter, install the optional pinned tool with `mise install sops`. Then use `all --config ./library.toml --online`. Opting into `--web` adds TVmaze and Cinemeta searches. Cleaned title fragments may still disclose private names. Use `--probe` for optional ffprobe measurements. [SSH sources](../examples/ssh.toml) require a trusted noninteractive SSH connection and remote Python 3.8 or later, even when metadata lookups are offline.

Review `verification.json` first. Check `ok`, `unavailable`, `projected_unavailable` and `live`. A successful replay establishes structural consistency. Check the actual matches before acting on any path. Open `review.html` to filter by file type, reason or path. Read `changes.json` for the path changes, `review.json` for pending items, and `plan.json` for every node. A pending file can also have a proposed path into the review area.

`verify --state ./preview` rechecks local exports and replay. Add `--live --root ./library` to compare against the source again. Exit codes are 0 for completion, 1 for a failed verification condition, and 2 for an input or operational error. Treat the state directory as private. See [security](../SECURITY.md) and [contributing](../CONTRIBUTING.md).

## Apply a reviewed plan

Set `best_version = true` in your private configuration before previewing to rank comparable copies of the same edition. This uses FFmpeg and ffprobe, with a matching local `probe_root` for SSH libraries. Alternate copies go to `_Review/Duplicates`. Ambiguous inputs stay under review. Check `selections.json`, particularly when replacing an existing primary.

Back up the library and stop other writers. Use a POSIX filesystem with hard links and a writable parent on the same volume. Keep the same host, account, state and source. The worker uses a private staging directory next to the library and a separate journal below `~/.local/state/reelnester` on the execution host.

```sh
mise run preflight -- --config ./library.toml
```

Inspect `preflight.json`. Only after confirming the moves, substitute the full fingerprint for `FINGERPRINT` and run the following commands.

```sh
mise run apply -- --config ./library.toml --fingerprint FINGERPRINT
mise run status -- --config ./library.toml
```

Expect `execution.json` to show `ok=true`, `state=applied` and `cleanup_pending=false`. Use its `baseline_scan` for the next preview with the same state. The default carries forward pending corrections for unchanged files. An explicit corrections file replaces them.

If interrupted, inspect `status`. Use `mise run resume -- --config ./library.toml --run-id RUN_ID` to continue forward. To reverse the latest batch or continue an interrupted reversal, use `mise run rollback -- --config ./library.toml --run-id RUN_ID`. Never remove unverified files or staging directories. Preserve the journal and local catalog. See [recovery details](execution.md).
