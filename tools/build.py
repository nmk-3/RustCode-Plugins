#!/usr/bin/env python3
"""Validate, build and verify official RustCode language and runtime release assets.

Python 3.11+ standard library only. No network, installation or publishing.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
from pathlib import Path
import re
import stat
import sys
import tomllib
import unicodedata
import zipfile

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "nmk-3/RustCode-Plugins"
PACKS = {
    "chinese-simplified-language-pack": "zh-CN",
    "chinese-traditional-language-pack": "zh-TW",
    "french-language-pack": "fr",
    "german-language-pack": "de",
    "japanese-language-pack": "ja",
    "korean-language-pack": "ko",
    "portuguese-brazil-language-pack": "pt-BR",
    "russian-language-pack": "ru",
    "spanish-language-pack": "es",
}
MAX_PACK_BYTES = 2 * 1024 * 1024
MAX_ENTRIES = 20_000
SEMVER = re.compile(r"(?:0|[1-9][0-9]{0,9})(?:\.(?:0|[1-9][0-9]{0,9})){2}", re.ASCII)
NAME = re.compile(r"[a-zA-Z0-9_]+", re.ASCII)


class Invalid(ValueError):
    pass


def reject(message: str) -> None:
    raise Invalid(message)


def ordinary(path: Path, *, directory: bool = False) -> None:
    """Refuse links/reparse points and non-ordinary files."""
    s = path.lstat()
    correct_type = stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode)
    if (
        not correct_type or path.is_symlink()
        or getattr(s, "st_file_attributes", 0) & 0x400
        or (not directory and s.st_nlink != 1)
    ):
        reject(f"Unsafe path: {path}")


def read(path: Path, maximum: int = MAX_PACK_BYTES) -> bytes:
    ordinary(path)
    with path.open("rb") as f:
        data = f.read(maximum + 1)
    if len(data) > maximum:
        reject(f"File exceeds limit: {path}")
    return data


def unique(pairs: list[tuple[str, object]]) -> dict:
    obj = {}
    for key, value in pairs:
        if key in obj:
            reject(f"Duplicate JSON key: {key!r}")
        obj[key] = value
    return obj


def parse_json(data: bytes):
    return json.loads(
        data.decode("utf-8"),
        object_pairs_hook=unique,
        parse_constant=lambda x: reject(f"Non-JSON number: {x}"),
    )


def hash_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def version(text: object) -> str:
    if not isinstance(text, str) or SEMVER.fullmatch(text) is None:
        reject("Expected a canonical three-part stable version")
    if any(int(n) > 0xFFFF for n in text.split(".")):
        reject("Version component exceeds u16")
    return text


def exact_dir(path: Path, names: set[str]) -> None:
    ordinary(path, directory=True)
    actual = {p.name for p in path.iterdir()}
    if actual != names:
        reject(f"Unexpected/missing paths in {path}: {sorted(actual ^ names)}")


def version_key(text: str) -> tuple[int, ...]:
    return tuple(int(n) for n in version(text).split("."))


def single_core_release(pack: str) -> bool:
    # v1.0.2 and earlier remain reproducible. Each later release targets
    # exactly one core; an older core is also a legitimate target.
    return version_key(pack) > (1, 0, 2)


def release_config(root: Path, tag: str | None = None) -> tuple[str, str, str, list[str]]:
    data = parse_json(read(root / "release.json", 4096))
    if not isinstance(data, dict):
        reject("Invalid release.json")
    fields = {"core_version", "pack_version"}
    if set(data) not in (fields, fields | {"manifest_version", "retained_cores"}):
        reject("Unexpected or missing release configuration fields")
    core, pack = version(data["core_version"]), version(data["pack_version"])
    # Legacy snapshots used the global release tag as the stock manifest version.
    # New releases must keep the exact shipped manifest version independently.
    manifest = version(data.get("manifest_version", pack))
    versions = data.get("retained_cores", [])
    if not isinstance(versions, list) or len(versions) > 4:
        reject("Expected a bounded list of retained core versions")
    retained = [version(v) for v in versions]
    if retained != sorted(set(retained), key=version_key) or any(
        version_key(v) >= version_key(core) for v in retained
    ):
        reject("Retained cores must be unique ordered older versions")
    if single_core_release(pack) and ("retained_cores" not in data or retained):
        reject("Releases after v1.0.2 must explicitly declare retained_cores: []")
    if tag is not None and tag != f"v{pack}":
        reject(f"Tag must be v{pack}")
    return core, pack, manifest, retained


def release(root: Path, tag: str | None = None) -> tuple[str, str]:
    core, pack, _, _ = release_config(root, tag)
    return core, pack


def string_list(data: bytes, description: str) -> set[str]:
    value = parse_json(data)
    if not isinstance(value, list) or not value or any(
        not isinstance(x, str) or not x.strip() or len(x.encode("utf-8")) > 2000 for x in value
    ):
        reject(f"Invalid {description}")
    result = set(value)
    if len(result) != len(value) or len(result) > MAX_ENTRIES:
        reject(f"Duplicate or excessive {description}")
    return result


def catalog(root: Path, core: str) -> tuple[set[str], set[str]]:
    folder = root / "catalog"
    exact_dir(folder, {"i18n-keys.json", "locked-keys.json", "source.json"})
    raw_keys = read(folder / "i18n-keys.json")
    raw_locked = read(folder / "locked-keys.json")
    source = parse_json(read(folder / "source.json", 8192))
    fields = {
        "core_version", "source_repository", "source_base_commit",
        "source_i18n_rs_sha256", "i18n_keys_sha256", "locked_keys_sha256",
    }
    if not isinstance(source, dict) or set(source) != fields or source["core_version"] != core:
        reject("Catalog must bind to the exact core version")
    if source["source_repository"] != "nmk-3/RustCode":
        reject("Unexpected core repository")
    if not isinstance(source["source_base_commit"], str) or re.fullmatch(
        r"[0-9a-f]{40}", source["source_base_commit"]
    ) is None:
        reject("Invalid source commit")
    if not isinstance(source["source_i18n_rs_sha256"], str) or re.fullmatch(
        r"[0-9a-f]{64}", source["source_i18n_rs_sha256"]
    ) is None:
        reject("Invalid source i18n.rs digest")
    if source["i18n_keys_sha256"] != hash_hex(raw_keys) or source[
        "locked_keys_sha256"
    ] != hash_hex(raw_locked):
        reject("Catalog digest mismatch")
    keys = string_list(raw_keys, "catalog keys")
    locked = string_list(raw_locked, "locked keys")
    if not locked <= keys or not keys - locked:
        reject("Locked keys must be a proper subset of catalog keys")
    return keys, locked


def placeholders(text: str) -> set[str]:
    """Match RustCode's placeholder scanner, including escaped braces."""
    names = set()
    i = 0
    while i < len(text):
        if text.startswith(("{{", "}}"), i):
            i += 2
            continue
        if text[i] == "{":
            end = text.find("}", i + 1)
            if end != -1 and NAME.fullmatch(text[i + 1:end]):
                names.add(text[i + 1:end])
                i = end + 1
                continue
        i += 1
    return names


def hidden(c: str) -> bool:
    value = ord(c)
    return (
        (unicodedata.category(c) == "Cc" and c != "\n")
        or value in {0xAD, 0x34F, 0x61C, 0x115F, 0x1160, 0x3164, 0xFFA0, 0x180E, 0xFEFF}
        or any(a <= value <= b for a, b in (
            (0x200B, 0x200F), (0x2028, 0x202E), (0x2060, 0x206F),
            (0xFFF9, 0xFFFB), (0xE0000, 0xE007F),
        ))
    )


def validate_translation(data: bytes, keys: set[str], locked: set[str]) -> None:
    if len(data) > MAX_PACK_BYTES:
        reject("Translation exceeds 2 MiB")
    entries = parse_json(data)
    if not isinstance(entries, dict) or len(entries) > MAX_ENTRIES:
        reject("A translation must be a bounded JSON object")
    actual = {key for key in entries if not key.startswith("//")}
    expected = keys - locked
    if actual != expected:
        reject(f"Translation key set differs: missing={len(expected - actual)}, "
               f"unexpected or locked={len(actual - expected)}")
    for key, text in entries.items():
        if not isinstance(text, str) or not text.strip():
            reject(f"Translation must be a nonempty string: {key!r}")
        key_bytes, value_bytes = len(key.encode("utf-8")), len(text.encode("utf-8"))
        if key_bytes > 2000 or value_bytes > 8000 or any(hidden(c) for c in text):
            reject(f"Translation contains forbidden controls or exceeds bounds: {key!r}")
        if key.startswith("//"):
            # RustCode ignores comment keys; comments are still bounded strings.
            continue
        if value_bytes > key_bytes * 6 + 200 or text.count("\n") > key.count("\n"):
            reject(f"Translation exceeds UI length/line bounds: {key!r}")
        if placeholders(key) != placeholders(text):
            reject(f"Placeholder mismatch: {key!r}")


def validate_manifest(raw: bytes, plugin: str, locale: str, manifest_version: str) -> None:
    if plugin not in PACKS or PACKS[plugin] != locale:
        reject("Unexpected official plugin ID/locale")
    manifest = tomllib.loads(raw.decode("utf-8"))
    fields = {"id", "name", "version", "description", "author", "contributes"}
    if set(manifest) != fields or manifest["id"] != plugin or manifest["author"] != "RustCode":
        reject(f"Invalid or non-data-only manifest: {plugin}")
    if version(manifest["version"]) != manifest_version:
        reject(f"Manifest version does not match shipped stock version: {plugin}")
    if any(not isinstance(manifest[k], str) or not manifest[k].strip() for k in ("name", "description")):
        reject(f"Missing manifest metadata: {plugin}")
    contributes = manifest["contributes"]
    if not isinstance(contributes, dict) or set(contributes) != {"translations"}:
        reject(f"Only translations may be contributed: {plugin}")
    translations = contributes["translations"]
    if not isinstance(translations, list) or len(translations) != 1:
        reject(f"Exactly one translation contribution is required: {plugin}")
    entry = translations[0]
    if (
        not isinstance(entry, dict)
        or set(entry) != {"language", "name", "file"}
        or entry["language"] != locale
        or entry["file"] != f"i18n/{locale}.json"
        or not isinstance(entry["name"], str)
        or not entry["name"].strip()
        or len(entry["name"]) > 40
        or any(hidden(c) for c in entry["name"])
    ):
        reject(f"Invalid translation contribution: {plugin}")


def asset_name(core: str, plugin: str) -> str:
    version(core)
    if plugin not in PACKS:
        reject("Unknown plugin ID")
    return f"RustCode-v{core}-{plugin}.json"



# Optional manually installed official extensions use the same strict wire
# format as the RustCode 0.3.1 receipt and payload validator.
MAX_RUNTIME_FILES = 256
MAX_RUNTIME_TREE_ENTRIES = 499  # 500 including the manual-install receipt
MAX_RUNTIME_BYTES = 16 * 1024 * 1024
MAX_RECEIPT_BYTES = 512 * 1024
MAX_PAYLOAD_BYTES = 24 * 1024 * 1024
MAX_RELEASE_BYTES = 128 * 1024 * 1024
MAX_RUNTIME_PLUGINS = 16
ID = re.compile(r"[a-z0-9_-]{1,64}", re.ASCII)
SEGMENT = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,95}", re.ASCII)
DEVICES = {"CON", "PRN", "AUX", "NUL"} | {
    f"{prefix}{n}" for prefix in ("COM", "LPT") for n in range(10)
}
TEXT_EXTENSIONS = {
    "toml", "rhai", "py", "js", "mjs", "cjs", "ts", "json", "md", "txt",
    "yaml", "yml", "css", "html", "svg",
}
IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp", "ico"}
EXTENSIONLESS = {"LICENSE", "NOTICE", "COPYING", "README"}
RUNTIME_PERMISSIONS = {
    "workspace.read", "workspace.write", "fs", "process", "network", "clipboard",
}


def runtime_id(plugin: str) -> None:
    if not ID.fullmatch(plugin) or plugin.upper() in DEVICES or plugin in PACKS:
        reject(f"Invalid or reserved official extension ID: {plugin!r}")


def portable_path(relative: str, *, file: bool) -> None:
    parts = relative.split("/")
    if len(relative) > 240 or len(parts) > 8:
        reject(f"Official extension path exceeds bounds: {relative!r}")
    for segment in parts:
        if (
            not SEGMENT.fullmatch(segment)
            or segment.endswith(".")
            or segment.split(".", 1)[0].upper() in DEVICES
            or segment.lower() in {"rustcode-official.json", "__pycache__"}
        ):
            reject(f"Unsafe official extension path: {relative!r}")
    if file:
        leaf = parts[-1]
        suffix = leaf.rpartition(".")[2] if "." in leaf else ""
        if suffix not in TEXT_EXTENSIONS | IMAGE_EXTENSIONS and leaf not in EXTENSIONLESS:
            reject(f"Unapproved official extension file type: {relative!r}")


def runtime_files(folder: Path) -> dict[str, bytes]:
    """Read only ordinary portable files; reject case collisions and links."""
    ordinary(folder, directory=True)
    files: dict[str, bytes] = {}
    folded_paths: set[str] = set()
    total = 0

    def walk(directory: Path, prefix: str = "") -> None:
        nonlocal total
        children = sorted(directory.iterdir(), key=lambda p: p.name)
        if not children:
            reject(f"Empty directory is not a receipt member: {directory}")
        for path in children:
            relative = f"{prefix}/{path.name}" if prefix else path.name
            info = path.lstat()
            is_dir = stat.S_ISDIR(info.st_mode)
            portable_path(relative, file=not is_dir)
            folded = relative.lower()
            if folded in folded_paths:
                reject(f"Case-insensitive path collision: {relative!r}")
            folded_paths.add(folded)
            if len(folded_paths) > MAX_RUNTIME_TREE_ENTRIES:
                reject("Official extension file/directory count exceeds manual-install limit")
            ordinary(path, directory=is_dir)
            if is_dir:
                walk(path, relative)
            else:
                if len(files) >= MAX_RUNTIME_FILES:
                    reject("Too many official extension files")
                raw = read(path, MAX_RUNTIME_BYTES - total)
                total += len(raw)
                # Official text sources must be UTF-8, not renamed executables.
                suffix = path.suffix[1:]
                if suffix in TEXT_EXTENSIONS or path.name in EXTENSIONLESS:
                    text = raw.decode("utf-8")
                    if "\x00" in text:
                        reject(f"NUL in official extension text: {relative!r}")
                files[relative] = raw

    walk(folder)
    return dict(sorted(files.items()))


def runtime_manifest(plugin: str, files: dict[str, bytes]) -> str:
    raw = files.get("plugin.toml", b"")
    if not raw or len(raw) > 256 * 1024:
        reject("Missing or oversized plugin.toml")
    manifest = tomllib.loads(raw.decode("utf-8"))
    fields = {
        "id", "name", "version", "description", "author", "main", "runtime",
        "command", "permissions", "settings", "commands", "themes", "contributes",
    }
    if set(manifest) - fields or manifest.get("id") != plugin:
        reject(f"Invalid official extension manifest ID or fields: {plugin!r}")
    if not isinstance(manifest.get("name"), str) or not manifest["name"].strip():
        reject(f"Missing official extension name: {plugin!r}")
    plug_version = version(manifest.get("version"))
    permissions = manifest.get("permissions", [])
    if (
        not isinstance(permissions, list)
        or any(not isinstance(p, str) or p not in RUNTIME_PERMISSIONS for p in permissions)
        or len(set(permissions)) != len(permissions)
    ):
        reject("Invalid official extension permission list")
    runtime = manifest.get("runtime", "rhai")
    command = manifest.get("command", [])
    if runtime == "process":
        if (
            "main" in manifest
            or "process" not in permissions
            or not isinstance(command, list)
            or len(command) != 2
            or not all(isinstance(arg, str) for arg in command)
            or command[0] not in {"python", "python3", "node"}
        ):
            reject("Official process plugins require process permission and one fixed Python/Node script")
        script = command[1]
        if script.startswith("-"):
            reject("Process entry script must not resemble an interpreter option")
        portable_path(script, file=True)
        suffix = script.rpartition(".")[2]
        permitted = {"py"} if command[0] in {"python", "python3"} else {"js", "mjs", "cjs"}
        if suffix not in permitted or not files.get(script):
            reject("Missing or invalid official process entry script")
    elif runtime == "rhai":
        if command != []:
            reject("Rhai extension must not specify a process command")
        script = manifest.get("main", "main.rhai")
        if not isinstance(script, str):
            reject("Invalid Rhai entry point")
        portable_path(script, file=True)
        if not script.endswith(".rhai"):
            reject("Rhai entry point must have a lowercase .rhai extension")
        if script not in files:
            contributes = manifest.get("contributes", {})
            if not isinstance(contributes, dict):
                reject("Invalid official extension contributions")
            declarative = bool(manifest.get("themes")) or any(
                contributes.get(field) for field in ("themes", "snippets", "languages", "translations")
            )
            if (
                "main" in manifest or manifest.get("commands") or contributes.get("commands")
                or not declarative
            ):
                reject("Missing Rhai script")
        elif not files[script] or len(files[script]) > 512 * 1024:
            reject("Empty or oversized Rhai entry script")
    else:
        reject("Unsupported official extension runtime")
    return plug_version


def compact_json(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")


def runtime_assets(core: str, tag: str, plugin: str, folder: Path) -> dict[str, bytes]:
    version(core)
    if not tag.startswith("v"):
        reject("Missing canonical release tag")
    version(tag[1:])
    runtime_id(plugin)
    files = runtime_files(folder)
    plug_version = runtime_manifest(plugin, files)
    receipt = compact_json({
        "schema": 1, "id": plugin, "version": plug_version, "core_version": core,
        "release_tag": tag,
        "files": [
            {"path": path, "size": len(raw), "sha256": hash_hex(raw)}
            for path, raw in files.items()
        ],
    })
    payload = compact_json({
        "schema": 1,
        "files": [
            {"path": path, "data": base64.b64encode(raw).decode("ascii")}
            for path, raw in files.items()
        ],
    })
    if len(receipt) > MAX_RECEIPT_BYTES or len(payload) > MAX_PAYLOAD_BYTES:
        reject("Official extension receipt or payload exceeds wire limit")
    # Deterministic, non-executable manual installation ZIP. The receipt bytes
    # must be identical to the release receipt, not a regenerated equivalent.
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        for relative, raw in sorted({**files, "rustcode-official.json": receipt}.items()):
            entry = zipfile.ZipInfo(f"{plugin}/{relative}", date_time=(1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | 0o644) << 16
            entry.compress_type = zipfile.ZIP_STORED
            archive.writestr(entry, raw)
    prefix = f"RustCode-v{core}-{plugin}"
    return {
        f"{prefix}.receipt.json": receipt,
        f"{prefix}.plugin.json": payload,
        f"{prefix}.zip": buffer.getvalue(),
    }


def collect_runtime(root: Path, core: str, tag: str) -> dict[str, bytes]:
    folder = root / "official-runtime"
    if not folder.exists() and not folder.is_symlink():
        return {}
    ordinary(folder, directory=True)
    entries = sorted(folder.iterdir(), key=lambda p: p.name)
    if len(entries) > MAX_RUNTIME_PLUGINS:
        reject("Too many official extensions in this release")
    assets: dict[str, bytes] = {}
    total = 0
    for entry in entries:
        for name, raw in runtime_assets(core, tag, entry.name, entry).items():
            if name in assets:
                reject("Duplicate official extension asset")
            total += len(raw)
            if total > MAX_RELEASE_BYTES:
                reject("Combined official extension assets exceed release build limit")
            assets[name] = raw
            assets[f"{name}.sha256"] = f"{hash_hex(raw)}  {name}\n".encode("ascii")
    return assets



def language_assets(root: Path, core: str, manifest_version: str) -> dict[str, bytes]:
    """Validate every language against the exact corresponding core catalog."""
    keys, locked = catalog(root, core)
    exact_dir(root / "plugins", set(PACKS))
    assets = {}
    for plugin, locale in PACKS.items():
        folder = root / "plugins" / plugin
        exact_dir(folder, {"README.md", "plugin.toml", "i18n"})
        exact_dir(folder / "i18n", {f"{locale}.json"})
        read(folder / "README.md")
        validate_manifest(read(folder / "plugin.toml", 8192), plugin, locale, manifest_version)
        raw = read(folder / "i18n" / f"{locale}.json")
        validate_translation(raw, keys, locked)
        asset = asset_name(core, plugin)
        assets[asset] = raw
        assets[f"{asset}.sha256"] = f"{hash_hex(raw)}  {asset}\n".encode("ascii")
    return assets


def retained_language_assets(root: Path, core: str, pack_version: str) -> dict[str, bytes]:
    # Retained language sources are immutable historical snapshots, not updates
    # to an older core. Their assets must match published GitHub metadata.
    exact_dir(root, {"catalog", "plugins", "release.json", "published-assets.json"})
    old_core, old_pack, manifest, older = release_config(root)
    if old_core != core or older or version_key(old_pack) >= version_key(pack_version):
        reject("Invalid historical language snapshot")
    assets = language_assets(root, core, manifest)
    metadata = parse_json(read(root / "published-assets.json", 8192))
    if (
        not isinstance(metadata, dict)
        or set(metadata) != {"repository", "tag", "assets"}
        or metadata["repository"] != REPOSITORY
        or metadata["tag"] != f"v{old_pack}"
        or not isinstance(metadata["assets"], dict)
        or set(metadata["assets"]) != set(assets)
    ):
        reject("Historical asset provenance must cover the exact published release")
    for name, raw in assets.items():
        item = metadata["assets"][name]
        if (
            not isinstance(item, dict)
            or set(item) != {"size", "sha256"}
            or type(item["size"]) is not int
            or item["size"] != len(raw)
            or item["sha256"] != hash_hex(raw)
        ):
            reject(f"Historical asset size or SHA-256 mismatch: {name}")
    return assets


def collect(root: Path, tag: str | None = None) -> dict[str, bytes]:
    """Validate the complete current and retained matrix before emitting bytes."""
    core, pack_version, manifest, retained = release_config(root, tag)
    assets = language_assets(root, core, manifest)
    historical = root / "retained"
    if retained or historical.exists() or historical.is_symlink():
        if single_core_release(pack_version):
            # Keep old source snapshots without traversing or distributing
            # their contents. They may correspond to an older, equal, or
            # newer core than the target of this particular correction.
            ordinary(historical, directory=True)
            for snapshot in historical.iterdir():
                version(snapshot.name)
                ordinary(snapshot, directory=True)
        else:
            exact_dir(historical, set(retained))
    for old_core in retained:
        for name, raw in retained_language_assets(historical / old_core, old_core, pack_version).items():
            if name in assets:
                reject("Duplicate retained language asset")
            assets[name] = raw
    for name, raw in collect_runtime(root, core, f"v{pack_version}").items():
        if name in assets:
            reject("Duplicate official asset")
        assets[name] = raw
    return assets


def build(root: Path, output: Path, tag: str | None = None) -> None:
    expected = collect(root, tag)
    # Do not clobber an existing directory or file. A failed write leaves
    # a disposable, incomplete directory for inspection, never a published release.
    ordinary(output.parent, directory=True)
    output.mkdir(exist_ok=False)
    for name, content in expected.items():
        with (output / name).open("xb") as f:
            f.write(content)
    verify(root, output, tag)


def verify(root: Path, output: Path, tag: str | None = None) -> dict[str, bytes]:
    expected = collect(root, tag)
    exact_dir(output, set(expected))
    for name, content in expected.items():
        if read(output / name, len(content)) != content:
            reject(f"Asset does not match validated source: {name}")
    return expected


def verify_api(root: Path, output: Path, tag: str, metadata: Path) -> None:
    expected = verify(root, output, tag)
    data = parse_json(read(metadata))
    if (
        not isinstance(data, dict)
        or data.get("tag_name") != tag
        or data.get("draft") is not True
        or data.get("prerelease") is not False
        or not isinstance(data.get("assets"), list)
    ):
        reject("Expected the exact stable draft release")
    seen = set()
    for asset in data["assets"]:
        if not isinstance(asset, dict):
            reject("Invalid API asset")
        name = asset.get("name")
        if not isinstance(name, str) or name not in expected or name in seen:
            reject("Unexpected/duplicate draft asset")
        seen.add(name)
        raw = expected[name]
        if (
            type(asset.get("size")) is not int or asset["size"] != len(raw)
            or asset.get("state") != "uploaded"
            or asset.get("digest") != f"sha256:{hash_hex(raw)}"
        ):
            reject(f"Draft asset size, state or SHA-256 mismatch: {name}")
    if seen != set(expected):
        reject("Missing draft release assets")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("validate", "build", "verify", "verify-api"))
    parser.add_argument("--tag", help="Exact pack release tag, e.g. v1.0.0")
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument("--metadata", type=Path, help="GitHub release API response (verify-api only)")
    args = parser.parse_args()
    try:
        if args.command == "validate":
            collect(ROOT, args.tag)
        elif args.command == "build":
            build(ROOT, args.output, args.tag)
        elif args.command == "verify":
            verify(ROOT, args.output, args.tag)
        else:
            if args.metadata is None or args.tag is None:
                reject("verify-api requires --metadata and --tag")
            verify_api(ROOT, args.output, args.tag, args.metadata)
        core, pack_version, _, retained = release_config(ROOT, args.tag)
        print(f"OK: RustCode cores {', '.join([core, *retained])}, pack release v{pack_version}; "
              f"{len(PACKS) * (1 + len(retained))} language packs; "
              f"optional official runtime assets validated ({args.command})")
    except (Invalid, ValueError, TypeError, OSError) as error:
        print(f"ERROR: {ascii(str(error))}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
