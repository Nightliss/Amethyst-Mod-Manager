"""Regression tests for the performance paths around the file catalog.

Run from the repository root with::

    PYTHONPATH=src python3 -m Utils.filegraph._selftest -v
"""

from __future__ import annotations

import fnmatch
import os
import random
import tempfile
import unittest
from pathlib import Path

from Utils.filegraph.native import require_native


class NativeGlobTests(unittest.TestCase):
    def test_matches_python_fnmatch(self) -> None:
        native = require_native()
        rng = random.Random(7)
        pattern_alphabet = "ab-]![^\\*?&~|z.x "
        text_alphabet = "ab-]![^\\&~|z.x "
        for _ in range(20000):
            pattern = "".join(rng.choice(pattern_alphabet)
                              for _ in range(rng.randint(0, 8)))
            text = "".join(rng.choice(text_alphabet)
                           for _ in range(rng.randint(0, 7)))
            try:
                expected = fnmatch.fnmatchcase(text, pattern)
            except Exception:
                continue
            self.assertEqual(
                native.fnmatch_case(pattern, text), expected, (pattern, text))


class VortexDiscoveryTests(unittest.TestCase):
    def test_native_walk_matches_python_walk(self) -> None:
        from Utils.deployment.vortex import metadata_paths, native_metadata_paths

        name = "vortex_override_instructions.json"
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            (base / "plain").mkdir()
            (base / "plain" / "a.txt").write_text("x")
            (base / "nested" / "deep" / "dir").mkdir(parents=True)
            (base / "nested" / "deep" / "dir" / name.upper()).write_text("[]")
            (base / "rooted" / "sub").mkdir(parents=True)
            (base / "rooted" / name).write_text("[]")
            (base / "rooted" / "sub" / name).write_text("[]")
            (base / "hidden" / ".git").mkdir(parents=True)
            (base / "hidden" / ".git" / name).write_text("[]")
            (base / "linked").mkdir()
            os.symlink(base / "nested", base / "linked" / "loop")
            roots = [base / child for child in
                     ("plain", "nested", "rooted", "hidden", "linked", "missing")]
            native = native_metadata_paths(roots)
            for root in roots:
                self.assertEqual(native[root], metadata_paths(root), root.name)


class MetaCacheTests(unittest.TestCase):
    def test_persisted_entries_survive_a_new_process_state(self) -> None:
        from Nexus import nexus_meta

        with tempfile.TemporaryDirectory() as temporary:
            os.environ["XDG_CONFIG_HOME"] = str(Path(temporary) / "config")
            mods = Path(temporary) / "mods"
            meta_path = mods / "Mod A" / "meta.ini"
            meta_path.parent.mkdir(parents=True)
            meta_path.write_text("[General]\nmodid=42\nversion=1.0\n")
            try:
                first = nexus_meta.read_meta(meta_path)
                nexus_meta.flush_meta_cache()
                nexus_meta._META_CACHE.clear()
                nexus_meta._persist_loaded.clear()
                second = nexus_meta.read_meta(meta_path)
                self.assertEqual((first.mod_id, first.version), (42, "1.0"))
                self.assertEqual(first, second)
                self.assertIn(str(meta_path), nexus_meta._META_CACHE)

                meta_path.write_text("[General]\nmodid=43\nversion=2.0\n")
                nexus_meta._META_CACHE.clear()
                nexus_meta._persist_loaded.clear()
                changed = nexus_meta.read_meta(meta_path)
                self.assertEqual((changed.mod_id, changed.version), (43, "2.0"))
            finally:
                os.environ.pop("XDG_CONFIG_HOME", None)
                nexus_meta._META_CACHE.clear()
                nexus_meta._persist_loaded.clear()

    def test_prefetch_matches_serial_reads(self) -> None:
        from Nexus import nexus_meta

        with tempfile.TemporaryDirectory() as temporary:
            os.environ["XDG_CONFIG_HOME"] = str(Path(temporary) / "config")
            mods = Path(temporary) / "mods"
            paths = []
            for index in range(400):
                path = mods / f"Mod {index}" / "meta.ini"
                path.parent.mkdir(parents=True)
                path.write_text(f"[General]\nmodid={index}\nversion=1.{index}\n")
                paths.append(path)
            try:
                nexus_meta.prefetch_meta(paths)
                warmed = {str(path): nexus_meta._META_CACHE.get(str(path)) for path in paths}
                nexus_meta._META_CACHE.clear()
                for path in paths:
                    serial = nexus_meta.read_meta(path)
                    self.assertEqual(warmed[str(path)][1], serial)
            finally:
                os.environ.pop("XDG_CONFIG_HOME", None)
                nexus_meta._META_CACHE.clear()
                nexus_meta._persist_loaded.clear()


if __name__ == "__main__":
    unittest.main()
