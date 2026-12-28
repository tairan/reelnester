# Security and privacy

Use a library you are authorized to inspect and a trusted local state directory. Restrict access to the directory and use a read-only media mount or SSH account where possible. Preview commands leave media in place. Explicit apply, resume and rollback commands can move files and change their metadata.

- Inventories, logs, caches, HTML and evidence contain private paths, titles, metadata, source references and technical details. Keep the entire state directory private. Run one command at a time against a given state.
- The [v1 extension interface](docs/interfaces.md) reads local data and accepts JSON proposals. Keep snapshots private and inspect the exact scope of a request before sharing it. Request identifiers bind inputs but cannot authenticate a provider. External programs run separately with the permissions you give them. Restrict their access to files, credentials and networks. Keep responses outside the state directory and never redirect output over an input.
- Use an environment-provided TMDB token or point `sops_file` at your own encrypted YAML. Never store tokens in examples, aliases, correction notes, issue descriptions or command arguments. Rotate any exposed credentials through the issuing service.
- Provider networking needs `--online`. TMDB receives candidate titles, years or identifiers. `--web` adds title lookups with TVmaze or Cinemeta. Candidate terms can contain residual private text. SSH scans and network mounts still access the configured source. For metadata previews, online lookups send explicit IDs and locales to TMDB and opaque poster names to its image service without credentials. Offline reports have no remote script or image dependencies. Keep metadata bundles private and verify their source. Imported provider names are declarations, not signatures. The independent export never changes the media tree.
- Use trusted SSH host keys and maintained Python, SQLite and ffprobe installations. Treat media, NFO and manually supplied references as untrusted input. A metadata fingerprint can detect many replacements but does not authenticate file contents. A live scan is a point-in-time comparison.
- Run the public export tool in [CONTRIBUTING.md](CONTRIBUTING.md) and review its output before sharing. The file allowlist and pattern checks cannot detect every sensitive string. Do not distribute a raw development workspace.

## Execution

For [incoming deliveries](docs/arrivals.md), use separate trusted intake, state and destination directories. Stop writing the group before publishing its completion list. Only `arrivals --run` with an enabled policy can transfer files. An explicit move also requires seeding off. Hard links share writes. Keep seeded files immutable or choose copy. Keep the destination private until the entire group finishes, since an interrupted copy can leave a partial file. Use one state directory for all triggers of a given intake and destination.

Use a trusted, exclusive account on a POSIX filesystem that supports hard links, directory syncing and file locks. Back up the library and stop other writers before a batch. Keep the local catalog and the journal on the execution host. Never share either store or expose the same-volume private staging area to other writers. Use `status` to check the latest run after any interruption.

Review every proposed move including changes to existing versions. An execution fingerprint binds a plan to a snapshot. It does not establish authorship or authenticate other users of the same account. The journal and staging links help recover interrupted operations. A backup is still needed for media loss, storage faults or hostile changes. See [execution and recovery](docs/execution.md).

## Reporting a problem

Contact the project maintainer privately using the distribution host’s private security reporting channel, if enabled. Share the affected version, operating system, minimal synthetic reproduction, observed behavior and impact. Withhold real sample files, secrets, hostnames and private library paths. If no private channel exists, request a contact method without posting sensitive details publicly.
