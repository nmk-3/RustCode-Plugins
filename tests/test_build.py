"""Offline tests; all mutations happen in disposable fixtures."""
import base64
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import build


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.keys = {"Open {name}", "Protected", "Plain"}
        self.locked = {"Protected"}
        self.good = {"Open {name}": "Ouvrir {name}", "Plain": "Texte"}

    def encode(self, value):
        return json.dumps(value, ensure_ascii=False).encode("utf-8")

    def test_good_and_escaped_placeholders(self):
        build.validate_translation(self.encode(self.good), self.keys, self.locked)
        self.assertEqual(build.placeholders("{{ignored}} {name} {name}"), {"name"})
        self.assertEqual(build.placeholders("{bad-name} }} {count_1}"), {"count_1"})

    def test_duplicate_json_key(self):
        with self.assertRaises(build.Invalid):
            build.validate_translation(
                b'{"Open {name}":"x {name}","Plain":"one","Plain":"two"}',
                self.keys, self.locked,
            )

    def test_reject_locked_missing_and_unknown(self):
        for changed in (
            {"Plain": "Texte"},
            {**self.good, "Protected": "Bad"},
            {**self.good, "unknown": "Bad"},
        ):
            with self.subTest(changed=changed), self.assertRaises(build.Invalid):
                build.validate_translation(self.encode(changed), self.keys, self.locked)

    def test_reject_placeholder_changes(self):
        for text in ("Ouvrir", "Ouvrir {wrong}", "Ouvrir {{name}}"):
            with self.subTest(text=text), self.assertRaises(build.Invalid):
                build.validate_translation(
                    self.encode({**self.good, "Open {name}": text}), self.keys, self.locked
                )

    def test_reject_structure_and_hidden_characters(self):
        for text in ([], {}, 2, None, True, "", "\u202eTexte", "\u200b", "x\nx"):
            with self.subTest(text=text), self.assertRaises(build.Invalid):
                build.validate_translation(
                    self.encode({**self.good, "Plain": text}), self.keys, self.locked
                )
        with self.assertRaises(build.Invalid):
            build.validate_translation(b" " * (build.MAX_PACK_BYTES + 1), self.keys, self.locked)

    def test_reject_wrong_versions_and_ids(self):
        for text in ("01.2.3", "v1.2.3", "1.2.3-beta", "1.2", "1.2.3+abc", "1.2.4294967296", ""):
            with self.subTest(text=text), self.assertRaises(build.Invalid):
                build.version(text)
        with self.assertRaises(build.Invalid):
            build.asset_name("0.3.1", "../foreign")
        with self.assertRaises(build.Invalid):
            build.asset_name("0.3.01", "japanese-language-pack")

    def test_reject_non_data_manifest(self):
        plugin, locale = "japanese-language-pack", "ja"
        raw = (ROOT / "plugins" / plugin / "plugin.toml").read_bytes()
        _, _, manifest_version, _ = build.release_config(ROOT)
        build.validate_manifest(raw, plugin, locale, manifest_version)
        for altered in (
            raw.replace(b'id = "japanese-language-pack"', b'id = "other"'),
            raw.replace(b'file = "i18n/ja.json"', b'file = "../secret.json"'),
            raw.replace(b'language = "ja"', b'language = "en"'),
            raw.replace(f'version = "{manifest_version}"'.encode(), b'version = "999.0.0"'),
            b'main = "run.py"\n' + raw,
            b'permissions = ["network"]\n' + raw,
        ):
            with self.subTest(altered=altered[:60]), self.assertRaises(build.Invalid):
                build.validate_manifest(altered, plugin, locale, manifest_version)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.root = self.path / "snapshot"
        self.root.mkdir()
        for folder in ("catalog", "plugins", "retained"):
            if (ROOT / folder).exists():
                shutil.copytree(ROOT / folder, self.root / folder)
        shutil.copy2(ROOT / "release.json", self.root / "release.json")
        self.core, self.pack_version, self.manifest_version, self.retained = build.release_config(self.root)
        self.tag = f"v{self.pack_version}"
        self.output = self.path / "dist"

    def test_all_packs_build_exact_raw_assets_and_sidecars(self):
        build.build(self.root, self.output, self.tag)
        expected = build.verify(self.root, self.output, self.tag)
        self.assertEqual(len(expected), 18 * (1 + len(self.retained)))
        for plugin, locale in build.PACKS.items():
            name = build.asset_name(self.core, plugin)
            raw = (self.root / "plugins" / plugin / "i18n" / f"{locale}.json").read_bytes()
            self.assertEqual((self.output / name).read_bytes(), raw)
            self.assertEqual(
                (self.output / f"{name}.sha256").read_bytes(),
                f"{build.hash_hex(raw)}  {name}\n".encode("ascii"),
            )
        for old_core in self.retained:
            folder = self.root / "retained" / old_core
            provenance = json.loads((folder / "published-assets.json").read_bytes())
            for name, digest in provenance["assets"].items():
                raw = (self.output / name).read_bytes()
                self.assertEqual(len(raw), digest["size"])
                self.assertEqual(build.hash_hex(raw), digest["sha256"])
        # No existing output is overwritten, even if the contents are valid.
        with self.assertRaises(FileExistsError):
            build.build(self.root, self.output, self.tag)

    def test_retained_sources_and_published_digests_are_required(self):
        if self.retained:
            folder = self.root / "retained" / self.retained[0]

            def check():
                return build.collect(self.root)
        else:
            # Future target-only releases still keep the old provenance verifier.
            historical = self.root / "retained"
            if not historical.exists() or not any(historical.iterdir()):
                self.skipTest("No historical snapshots in this fixture")
            folder = sorted(historical.iterdir())[0]

            def check():
                return build.retained_language_assets(folder, folder.name, self.pack_version)
        path = folder / "plugins" / "japanese-language-pack" / "i18n" / "ja.json"
        original = path.read_bytes()
        # Still valid JSON, but no longer the original published bytes.
        path.write_bytes(original + b"\n")
        with self.assertRaisesRegex(build.Invalid, "Historical asset"):
            check()
        path.write_bytes(original)
        provenance = folder / "published-assets.json"
        original_meta = provenance.read_bytes()
        data = json.loads(original_meta)
        data["assets"].pop(next(iter(data["assets"])))
        provenance.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(build.Invalid, "Historical asset"):
            check()
        provenance.write_bytes(original_meta)
        check()

    def test_retained_core_list_is_exact_and_canonical(self):
        path = self.root / "release.json"
        old = path.read_bytes()
        data = json.loads(old)
        invalid = [[self.core], ["../foreign"], ["00.3.1"]]
        invalid += [[], self.retained * 2] if self.retained else [["0.0.0"]]
        for versions in invalid:
            with self.subTest(versions=versions), self.assertRaises(build.Invalid):
                path.write_text(json.dumps({**data, "retained_cores": versions}), encoding="utf-8")
                build.collect(self.root)
        path.write_bytes(old)
        build.collect(self.root)

    def future_config(self, core, manifest):
        return {
            "core_version": core,
            "pack_version": "1.0.3",
            "manifest_version": manifest,
            "retained_cores": [],
        }

    def test_future_release_requires_explicit_single_core(self):
        path = self.root / "release.json"
        data = self.future_config(self.core, self.manifest_version)
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(build.release_config(self.root), (
            self.core, "1.0.3", self.manifest_version, [],
        ))
        for wrong in (
            {"core_version": self.core, "pack_version": "1.0.3"},
            {**data, "retained_cores": ["0.3.1"]},
        ):
            with self.subTest(config=wrong), self.assertRaises(build.Invalid):
                path.write_text(json.dumps(wrong), encoding="utf-8")
                build.release_config(self.root)

    def test_future_older_core_correction_emits_only_target_assets(self):
        # In this repository both older and newer historical snapshots may
        # exist relative to the requested target. None is emitted implicitly.
        historic = self.root / "retained"
        if not historic.exists() or not any(historic.iterdir()):
            self.skipTest("No old-core snapshot available for correction fixture")
        oldest = sorted(historic.iterdir())[0]
        target, _, manifest, _ = build.release_config(oldest)
        for folder in ("catalog", "plugins"):
            shutil.copytree(oldest / folder, self.root / folder, dirs_exist_ok=True)
        data = self.future_config(target, manifest)
        (self.root / "release.json").write_text(json.dumps(data), encoding="utf-8")
        # Ensure there is an archived newer core even if the fixture evolves.
        newer = historic / "65535.65535.65535"
        newer.mkdir(exist_ok=True)
        marker = newer / "archive-only.txt"
        marker.write_bytes(b"archived; not a distributable asset")
        before = {p.relative_to(historic): p.read_bytes() for p in historic.rglob("*") if p.is_file()}
        with mock.patch.object(build, "retained_language_assets", side_effect=AssertionError("Archive must not be collected")):
            build.build(self.root, self.output, "v1.0.3")
            expected = build.verify(self.root, self.output, "v1.0.3")
            names = {build.asset_name(target, plugin) for plugin in build.PACKS}
            self.assertEqual(set(expected), names | {f"{name}.sha256" for name in names})
            self.assertEqual(len(expected), 18)
            for plugin, locale in build.PACKS.items():
                name = build.asset_name(target, plugin)
                self.assertEqual(expected[name], (
                    self.root / "plugins" / plugin / "i18n" / f"{locale}.json"
                ).read_bytes())
            meta = {
                "tag_name": "v1.0.3", "draft": True, "prerelease": False,
                "assets": [
                    {"name": name, "size": len(raw), "state": "uploaded",
                     "digest": f"sha256:{build.hash_hex(raw)}"}
                    for name, raw in expected.items()
                ],
            }
            metadata = self.path / "future-metadata.json"
            metadata.write_text(json.dumps(meta), encoding="utf-8")
            build.verify_api(self.root, self.output, "v1.0.3", metadata)
            meta["assets"].append({
                "name": build.asset_name(newer.name, "japanese-language-pack"),
                "size": 1, "state": "uploaded", "digest": f"sha256:{build.hash_hex(b'x')}",
            })
            metadata.write_text(json.dumps(meta), encoding="utf-8")
            with self.assertRaises(build.Invalid):
                build.verify_api(self.root, self.output, "v1.0.3", metadata)
        self.assertEqual(before, {
            p.relative_to(historic): p.read_bytes() for p in historic.rglob("*") if p.is_file()
        })

    def test_future_archive_rejects_unexpected_top_level_paths(self):
        path = self.root / "release.json"
        path.write_text(json.dumps(self.future_config(self.core, self.manifest_version)), encoding="utf-8")
        historic = self.root / "retained"
        historic.mkdir(exist_ok=True)
        invalid = historic / "not-a-core"
        invalid.mkdir()
        with self.assertRaises(build.Invalid):
            build.collect(self.root, "v1.0.3")
        invalid.rmdir()
        invalid = historic / "65535.65535.65535"
        invalid.write_text("not an ordinary directory", encoding="utf-8")
        with self.assertRaises(build.Invalid):
            build.collect(self.root, "v1.0.3")

    def test_wrong_tag_no_output(self):
        with self.assertRaises(build.Invalid):
            build.build(self.root, self.output, "v00.0.0")
        self.assertFalse(self.output.exists())

    def test_catalog_wrong_core_or_modified_bytes(self):
        path = self.root / "release.json"
        path.write_text(json.dumps({"core_version": "999.0.0", "pack_version": self.pack_version}), encoding="utf-8")
        with self.assertRaises(build.Invalid):
            build.collect(self.root)
        shutil.copy2(ROOT / "release.json", path)
        keys = self.root / "catalog" / "i18n-keys.json"
        keys.write_bytes(keys.read_bytes() + b"\n")
        with self.assertRaises(build.Invalid):
            build.collect(self.root)

    def test_unexpected_script_or_wrong_pack_directory(self):
        folder = self.root / "plugins" / "japanese-language-pack"
        script = folder / "main.py"
        script.write_text("do not execute", encoding="utf-8")
        with self.assertRaises(build.Invalid):
            build.collect(self.root)
        script.unlink()
        folder.rename(self.root / "plugins" / "wrong-language-pack")
        with self.assertRaises(build.Invalid):
            build.collect(self.root)

    def test_changed_sidecar_and_extra_asset_rejected(self):
        build.build(self.root, self.output, self.tag)
        name = build.asset_name(self.core, "japanese-language-pack")
        sidecar = self.output / f"{name}.sha256"
        original = sidecar.read_bytes()
        sidecar.write_bytes(b"0" * 64 + b"  " + name.encode() + b"\n")
        with self.assertRaises(build.Invalid):
            build.verify(self.root, self.output, self.tag)
        sidecar.write_bytes(original)
        (self.output / "extra.bin").write_bytes(b"extra")
        with self.assertRaises(build.Invalid):
            build.verify(self.root, self.output, self.tag)

    def test_draft_api_digest_and_release_identity(self):
        build.build(self.root, self.output, self.tag)
        expected = build.verify(self.root, self.output, self.tag)
        response = {
            "tag_name": self.tag, "draft": True, "prerelease": False,
            "assets": [
                {"name": name, "size": len(raw), "state": "uploaded",
                 "digest": f"sha256:{build.hash_hex(raw)}"}
                for name, raw in expected.items()
            ],
        }
        metadata = self.path / "metadata.json"
        metadata.write_text(json.dumps(response), encoding="utf-8")
        build.verify_api(self.root, self.output, self.tag, metadata)
        response["assets"][0]["digest"] = None
        metadata.write_text(json.dumps(response), encoding="utf-8")
        with self.assertRaises(build.Invalid):
            build.verify_api(self.root, self.output, self.tag, metadata)
        response["assets"][0]["digest"] = f"sha256:{build.hash_hex(next(iter(expected.values())))}"
        response["prerelease"] = True
        metadata.write_text(json.dumps(response), encoding="utf-8")
        with self.assertRaises(build.Invalid):
            build.verify_api(self.root, self.output, self.tag, metadata)



class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.plugin = "sample-runtime"
        self.folder = self.root / "official-runtime" / self.plugin
        self.folder.mkdir(parents=True)
        self.core, self.tag = "0.3.1", "v1.0.0"
        self.manifest = (
            f'id="{self.plugin}"\nname="Sample"\nversion="2.3.4"\n'
            'main="main.rhai"\n'
        )
        self.write("plugin.toml", self.manifest.encode())
        self.write("main.rhai", b"fn sample() { 1 }")
        self.write("docs/README", b"fixture")
        self.write("data/empty.txt", b"")

    def write(self, name, data):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def collect(self):
        return build.collect_runtime(self.root, self.core, self.tag)

    def test_receipt_payload_zip_exact_and_deterministic(self):
        assets = self.collect()
        self.assertEqual(len(assets), 6)
        prefix = f"RustCode-v{self.core}-{self.plugin}"
        receipt_raw = assets[prefix + ".receipt.json"]
        receipt = json.loads(receipt_raw)
        payload = json.loads(assets[prefix + ".plugin.json"])
        self.assertEqual(set(receipt), {"schema", "id", "version", "core_version", "release_tag", "files"})
        self.assertEqual(
            (receipt["schema"], receipt["id"], receipt["version"], receipt["core_version"], receipt["release_tag"]),
            (1, self.plugin, "2.3.4", self.core, self.tag),
        )
        self.assertEqual(set(payload), {"schema", "files"})
        self.assertEqual(payload["schema"], 1)
        raw_files = build.runtime_files(self.folder)
        expected_paths = sorted(raw_files)
        self.assertEqual([entry["path"] for entry in receipt["files"]], expected_paths)
        self.assertEqual([entry["path"] for entry in payload["files"]], expected_paths)
        for record, data in zip(receipt["files"], payload["files"]):
            raw = raw_files[record["path"]]
            self.assertEqual(record, {"path": record["path"], "size": len(raw), "sha256": build.hash_hex(raw)})
            self.assertEqual(data["data"], base64.b64encode(raw).decode("ascii"))
            self.assertEqual(base64.b64decode(data["data"], validate=True), raw)
        with zipfile.ZipFile(io.BytesIO(assets[prefix + ".zip"])) as archive:
            self.assertEqual(
                set(archive.namelist()),
                {f"{self.plugin}/{p}" for p in expected_paths + ["rustcode-official.json"]},
            )
            self.assertEqual(archive.read(f"{self.plugin}/rustcode-official.json"), receipt_raw)
            for path, raw in raw_files.items():
                self.assertEqual(archive.read(f"{self.plugin}/{path}"), raw)
        for name, raw in assets.items():
            if not name.endswith(".sha256"):
                self.assertEqual(assets[name + ".sha256"], f"{build.hash_hex(raw)}  {name}\n".encode())
        self.assertEqual(assets, self.collect())

    def test_process_fixed_interpreters_and_permissions(self):
        for interpreter, script in (
            ("python", "tool.py"), ("python3", "tool.py"), ("node", "tool.js"),
            ("node", "tool.mjs"), ("node", "tool.cjs"),
        ):
            with self.subTest(interpreter=interpreter, script=script):
                self.write(script, b"// fixture" if script.endswith((".js", ".mjs", ".cjs")) else b"# fixture")
                manifest = (
                    f'id="{self.plugin}"\nname="Sample"\nversion="2.3.4"\nruntime="process"\n'
                    f'command=["{interpreter}","{script}"]\npermissions=["process"]\n'
                )
                self.write("plugin.toml", manifest.encode())
                self.assertEqual(len(self.collect()), 6)
        self.write("-option.py", b"# fixture")
        for command, permissions, extra in (
            ('["python","../outside.py"]', '["process"]', ""),
            ('["python","-option.py"]', '["process"]', ""),
            ('["python","tool.py","extra"]', '["process"]', ""),
            ('["node","tool.py"]', '["process"]', ""),
            ('["bash","tool.js"]', '["process"]', ""),
            ('["python","tool.py"]', '[]', ""),
            ('["python","tool.py"]', '["process"]', 'main="main.rhai"\n'),
        ):
            with self.subTest(command=command, permissions=permissions, extra=extra):
                manifest = (
                    f'id="{self.plugin}"\nname="Sample"\nversion="2.3.4"\nruntime="process"\n'
                    f'command={command}\npermissions={permissions}\n{extra}'
                )
                self.write("plugin.toml", manifest.encode())
                with self.assertRaises(build.Invalid):
                    self.collect()

    def test_invalid_paths_versions_and_reserved_ids(self):
        for path in (
            "../outside.py", "C:/secret.py", "x\\y.py", "CON.txt", "COM0.py", "sub/LPT9.txt",
            "sub/rustcode-official.json", "sub/__PyCache__/cached.py", "sub/../x.py", "sub//x.py", ".git/config",
            "foo./test.txt", "a/é.py", "bad.exe", "bad.dll", "bad.PY", "no-extension",
            "/absolute.py", "a/" * 8 + "main.py", "x" * 97 + ".py",
        ):
            with self.subTest(path=path), self.assertRaises(build.Invalid):
                build.portable_path(path, file=True)
        for plugin in ("CON", "con", "com0", "japanese-language-pack", "../bad", "Upper"):
            with self.subTest(plugin=plugin), self.assertRaises(build.Invalid):
                build.runtime_id(plugin)
        self.assertEqual(build.version("65535.0.65535"), "65535.0.65535")
        with self.assertRaises(build.Invalid):
            build.version("65536.0.0")
        with self.assertRaises(build.Invalid):
            build.runtime_assets(self.core, "v01.0.0", self.plugin, self.folder)
        self.write("plugin.toml", self.manifest.replace(self.plugin, "different-id").encode())
        with self.assertRaises(build.Invalid):
            self.collect()

    def test_bounds_empty_script_reserved_receipt_and_file_type(self):
        for name, maximum in (("MAX_RUNTIME_FILES", 1), ("MAX_RUNTIME_BYTES", 8),
                              ("MAX_RECEIPT_BYTES", 32), ("MAX_PAYLOAD_BYTES", 32)):
            with self.subTest(bound=name), mock.patch.object(build, name, maximum):
                with self.assertRaises(build.Invalid):
                    self.collect()
        self.write("main.rhai", b"")
        with self.assertRaises(build.Invalid):
            self.collect()
        self.write("main.rhai", b"fn sample() { 1 }")
        self.write("rustcode-official.json", b"{}")
        with self.assertRaises(build.Invalid):
            self.collect()
        (self.folder / "rustcode-official.json").unlink()
        self.write("malicious.dll", b"test fixture")
        with self.assertRaises(build.Invalid):
            self.collect()

    def test_declarative_theme_has_no_entry_script(self):
        (self.folder / "main.rhai").unlink()
        manifest = (f'id="{self.plugin}"\nname="Sample"\nversion="2.3.4"\n'
                    '[[themes]]\nname="Sample Theme"\ndark=true\n')
        self.write("plugin.toml", manifest.encode())
        self.assertEqual(len(self.collect()), 6)

    def test_manual_install_tree_entry_limit_and_cache_rejection(self):
        self.write("__PYCACHE__/cached.py", b"# fixture")
        with self.assertRaises(build.Invalid):
            self.collect()
        (self.folder / "__PYCACHE__" / "cached.py").unlink()
        (self.folder / "__PYCACHE__").rmdir()
        # 4 existing files + 2 directory prefixes, 246 pairs of a directory
        # and its contained file, plus one regular file = 499 total entries.
        # This is still below the separate 256-file cap.
        for index in range(246):
            self.write(f"folder-{index}/file.txt", b"")
        self.write("last.txt", b"")
        files = build.runtime_files(self.folder)
        self.assertEqual(len(files), 251)
        self.write("one-too-many.txt", b"")
        with self.assertRaises(build.Invalid):
            build.runtime_files(self.folder)

    def test_hardlink_rejected(self):
        linked = self.folder / "linked.txt"
        try:
            os.link(self.folder / "main.rhai", linked)
        except OSError:
            self.skipTest("Hard links unavailable")
        with self.assertRaises(build.Invalid):
            self.collect()

    def test_case_collision_rejected_when_supported(self):
        self.write("Data/First.txt", b"one")
        self.write("data/first.TXT", b"two")
        if len([p for p in self.folder.iterdir() if p.name.lower() == "data"]) != 2:
            self.skipTest("Filesystem is case insensitive")
        with self.assertRaises(build.Invalid):
            self.collect()

    def test_runtime_assets_coexist_with_language_assets(self):
        for folder in ("catalog", "plugins", "retained"):
            if (ROOT / folder).exists():
                shutil.copytree(ROOT / folder, self.root / folder)
        shutil.copy2(ROOT / "release.json", self.root / "release.json")
        core, version, _, retained = build.release_config(self.root)
        output = self.root / "dist"
        build.build(self.root, output, f"v{version}")
        all_assets = build.verify(self.root, output, f"v{version}")
        self.assertEqual(len(all_assets), 18 * (1 + len(retained)) + 6)
        self.assertIn(f"RustCode-v{core}-{self.plugin}.receipt.json", all_assets)

if __name__ == "__main__":
    unittest.main(verbosity=2)
