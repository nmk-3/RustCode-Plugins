# RustCode Plugins

English · [日本語](README.ja.md)

Official language packs and a controlled distribution format for reviewed official extensions for the [RustCode editor](https://github.com/nmk-3/RustCode). This repository is prepared for `nmk-3/RustCode-Plugins`; it does not replace the existing bundled language packs in the main editor repository.

## Supported packs

English is built into RustCode and has no downloadable pack.

| Plugin ID | Locale |
| --- | --- |
| `chinese-simplified-language-pack` | `zh-CN` |
| `chinese-traditional-language-pack` | `zh-TW` |
| `french-language-pack` | `fr` |
| `german-language-pack` | `de` |
| `japanese-language-pack` | `ja` |
| `korean-language-pack` | `ko` |
| `portuguese-brazil-language-pack` | `pt-BR` |
| `russian-language-pack` | `ru` |
| `spanish-language-pack` | `es` |

Each language-pack source directory contains its existing `plugin.toml`, README and one JSON translation table. It contains no script, DLL, executable, permissions or external process. Existing custom plugins are not part of this project.

## Release assets

`release.json` binds the current RustCode core to an independent stable release version and explicitly lists retained older cores. Release **v1.0.2** targets RustCode **0.3.3** and retains language assets for **0.3.1** and **0.3.2** from the published v1.0.0 and v1.0.1 releases. The stock manifest version remains 1.0.0, matching the manifests shipped in the editor; it is independent of the global release tag.

For example, the Japanese update for RustCode 0.3.3 is `RustCode-v0.3.3-japanese-language-pack.json` plus `RustCode-v0.3.3-japanese-language-pack.json.sha256`. Each JSON asset consists solely of the validated source translation table, unchanged byte for byte. No archive or executable is required for updates. The app must independently validate the plugin identity, exact core version, GitHub release asset size and API SHA-256 digest before applying a translation. The sidecar is intended for manual integrity checks; never trust a mutable branch URL as an update source.

Through v1.0.2, releases include the current core plus each explicitly retained historical source snapshot under `retained/<core>/`, validated against its own catalog and published asset SHA-256 digests and sizes. All 36 retained v0.3.1 and v0.3.2 assets are reproduced byte for byte; the v0.3.3 asset names use the same validated translation contents as v0.3.2. **Starting with the next global release after v1.0.2, include only the target core's assets.** Set `retained_cores` explicitly to `[]`; the generator refuses a nonempty list for later release tags. Keep historical snapshots and published releases unchanged. Any compatible core, including an older core needing a correction, may be the sole target. There are no published runtime extensions yet; optional reviewed runtime packages also target only that core. Do not rewrite or delete historic release assets/receipts; if runtime code or permissions change, increment that plugin version. An installed plugin whose version is unchanged must retain its existing verified enrollment receipt.

The published release must be stable, not a prerelease. The release tag is the global pack release version (`v1.0.2`), not the RustCode core version. Each individual asset must match the running core exactly. Historical compatible assets stay available in their original releases. Before publishing the first target-only release, confirm compatibility of the application's release selection logic. Clients that only look at the latest stable release may no longer find an older compatible asset; their existing bundled or cached packs remain a fallback. This producer change does not itself update installed clients.

## Local verification

Requires Python 3.11 or newer (standard library only, no pip dependencies).

```sh
python -B tests/test_build.py
python -B tools/build.py validate --tag v1.0.2
python -B tools/build.py build --tag v1.0.2 --output ../RustCode-Plugins-v1.0.2-assets
python -B tools/build.py verify --tag v1.0.2 --output ../RustCode-Plugins-v1.0.2-assets
```

Choose a new output directory for each build; existing files are never overwritten. The scripts perform no network access, install, tag, push, or external publication. They reject invalid/duplicate JSON, missing/extra/locked keys, changed placeholders, unsafe characters, unexpected paths, incorrect IDs and versions, and invalid language-only or runtime manifests. With no optional runtime extensions, v1.0.2 has exactly 27 JSONs and 27 matching SHA-256 sidecars (54 assets covering three core versions). A later target-only release has 9 JSONs and 9 matching SHA-256 sidecars (18 language assets), with no duplicated previous-core assets. Each reviewed runtime extension adds a receipt, payload and manual-install ZIP with matching sidecars.

## Maintainer workflow

1. For the target core version, copy `docs/i18n-keys.json` and the nine shipped translation JSONs and manifests from the exact RustCode source used for that release. Keep `catalog/locked-keys.json` identical to the core's `i18n::LOCKED_KEYS`. Verify the normalized-LF manifest and translation SHA-256 against the core's shipped fingerprints. `catalog/source.json` records the base commit and LF-normalized source/catalog digests, not a claim that an uncommitted snapshot was published. Recheck against the final core release commit before publishing.
2. For a release after v1.0.2, set canonical `core_version` and `pack_version` in `release.json`, using a new global tag, and explicitly set `retained_cores` to `[]`. Keep `manifest_version` and each language manifest identical to the shipped core manifest so manually copied official stock packs remain recognizable. Leave existing historical source/catalog/digest snapshots in `retained/<core>/` and keep the older release tags/assets unchanged. A later correction may target an older exact core without republishing any other core. Keep locale IDs and security-fixed English strings unchanged, and preserve placeholders, original line-break limits and readable text.
3. Update `RELEASE_NOTES.md` in English and Japanese for the exact release tag (the first line must be `# RustCode Plugins v<pack_version>`). Record compatible core versions, changes and limitations. Run local validation and CI. Review translations and any optional extension code and permissions before tagging.
4. Once the repository has been created and connected by its owner, an explicitly pushed matching version tag causes GitHub Actions to validate, build, transfer and create a **draft** release only. The workflow checks the GitHub-reported SHA-256 digest and size of each draft asset. A failure leaves the draft unpublished. Verify all 54 language assets for v1.0.2, or 18 target-only language assets for a later release (plus exactly six for each approved target-core runtime extension), and their exact target core version(s); only then may the owner publish the stable release manually. Before publishing a draft that includes a new or updated runtime extension, replace or supplement its default release description with the changes for each extension ID and version, including any permission changes. View changes in RustCode opens this exact official release page. Do not overwrite existing published assets. New corrections require a new pack release tag.

## Optional official runtime extensions

The v1.0.0 and v1.0.1 releases and the v1.0.2 preparation contain **no runtime extension packages**. Fixtures used by the tests are not release assets. Language pack updates still fetch only the matching individual JSON. To prepare a reviewed official extension later, place its distributable files in `official-runtime/<canonical-id>/` with `plugin.toml` at the root. IDs are lowercase ASCII letters, digits, `_` or `-`, at most 64 characters; built-in language IDs are reserved. The manifest's plugin version is independent of the global release tag. Both versions, and the core version, use canonical three-part decimal components from 0 to 65535.

For an extension ID `sample-tool` targeting RustCode 0.3.3, the release producer emits:

- `RustCode-v0.3.3-sample-tool.receipt.json`: schema 1, exact ID, plugin/core versions, release tag and an ordered file list with relative path, byte length and SHA-256.
- `RustCode-v0.3.3-sample-tool.plugin.json`: schema 1, the same ordered paths with exact file bytes in standard padded base64. This is the update payload, not a script to execute.
- `RustCode-v0.3.3-sample-tool.zip`: deterministic manual-install archive, containing the identical file tree under `sample-tool/` and receipt bytes verbatim as `sample-tool/rustcode-official.json`.

Each has its own SHA-256 sidecar. The app independently checks the pinned official release and receipt/payload integrity. For the initial manual install of an official extension, verify the official tagged download, extract the ZIP to a directory you own and choose the extracted ID folder in RustCode's plugin installation UI. Keep its receipt with the files. A receipt alone is not a signature or proof of enrollment: do not accept an edited receipt, a self-asserted official manifest ID, a mutable branch download, or unrelated user-created plugin as an official update target.

The producer allows only bounded source, text and image/data files, never shipped executables, DLLs or arbitrary external commands. Path components are portable ASCII, 1–96 characters, with at most eight components and 240 bytes per relative path. No traversal, links, case-insensitive collision, Windows reserved names, `__pycache__` components or supplied `rustcode-official.json` is allowed. Each extension has at most 256 files, 499 combined file/directory entries (500 including the manual-install receipt) and 16 MiB total decoded bytes; its receipt and payload are limited to 512 KiB and 24 MiB respectively. A release is additionally limited to 16 runtime extensions and 128 MiB combined runtime assets to bound build memory.

A Rhai entry is a relative `.rhai` file (default `main.rhai`); declarative-only contributions may omit it. A process plugin must declare `process` permission and exactly `["python", "relative.py"]`, `["python3", "relative.py"]` or `["node", "relative.js"]` (also `.mjs` or `.cjs`), with no flags, additional arguments, absolute paths or supplied executable. These package restrictions are not a sandbox for external code: review all code and dependencies before release. The editor must independently validate the package and obtain the applicable update and permission approvals before activating code; never grant new or expanded permissions silently. Unsupported, locally changed or unverified packages must not be automatically overwritten. Ordinary custom plugins remain outside this release mechanism.

Before publishing any runtime extension, test its initial manual install, approval behavior, subsequent confirmed update, integrity failures and rollback on supported platforms using disposable installations. The local asset validation tests do not establish native updater behavior.

License: MIT; see [LICENSE](LICENSE).
