"""Focused regression tests for profile backup and restore.

Run from the repository root with::

    PYTHONPATH=src python3 -m Utils.profiles._selftest -v
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from Utils.profiles.backup import create_backup, restore_backup
from Utils.profiles.groups import effective_profile_settings
from Utils.profiles.state import write_profile_settings


class ProfileBackupTests(unittest.TestCase):
    def test_restore_includes_plugins_and_loadorder(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            profile_dir = Path(temporary) / "profile"
            profile_dir.mkdir()
            plugins = profile_dir / "plugins.txt"
            loadorder = profile_dir / "loadorder.txt"
            plugins.write_text("*Original.esp\n", encoding="utf-8")
            loadorder.write_text("Original.esp\n", encoding="utf-8")

            create_backup(profile_dir)
            backup_dir = next((profile_dir / "backups").iterdir())
            plugins.write_text("*Changed.esp\n", encoding="utf-8")
            loadorder.write_text("Changed.esp\n", encoding="utf-8")

            restore_backup(profile_dir, backup_dir)

            self.assertEqual(
                plugins.read_text(encoding="utf-8"), "*Original.esp\n")
            self.assertEqual(
                loadorder.read_text(encoding="utf-8"), "Original.esp\n")

    def test_restore_old_backup_leaves_current_loadorder_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            profile_dir = Path(temporary) / "profile"
            backup_dir = Path(temporary) / "old-backup"
            profile_dir.mkdir()
            backup_dir.mkdir()
            (profile_dir / "plugins.txt").write_text(
                "*Current.esp\n", encoding="utf-8")
            (profile_dir / "loadorder.txt").write_text(
                "Current.esp\n", encoding="utf-8")
            (backup_dir / "plugins.txt").write_text(
                "*Original.esp\n", encoding="utf-8")

            restore_backup(profile_dir, backup_dir)

            self.assertEqual(
                (profile_dir / "plugins.txt").read_text(encoding="utf-8"),
                "*Original.esp\n",
            )
            self.assertEqual(
                (profile_dir / "loadorder.txt").read_text(encoding="utf-8"),
                "Current.esp\n",
            )


class _FakeLibrary:
    def __init__(self, fingerprints, ready=True):
        self.fingerprints = fingerprints
        self.ready = ready

    def status(self):
        return type("Status", (), {"ready": self.ready})()

    def ensure_ready(self, _profile_dir):
        self.ready = True

    def manifest_fingerprints(self):
        return self.fingerprints


class GroupStaleEntryTests(unittest.TestCase):
    def _stale(self, group, member, *, group_ready=True, synced=None):
        from unittest import mock

        from Utils.filegraph.service import FileGraphService
        from Utils.profiles import groups

        with tempfile.TemporaryDirectory() as temporary:
            group_dir = Path(temporary) / "Group"
            member_dir = Path(temporary) / "Member"
            group_dir.mkdir()
            member_dir.mkdir()
            if synced is not None:
                import json
                (group_dir / "group_synced_fingerprints.json").write_text(
                    json.dumps(synced))
            libraries = {
                str(group_dir.resolve()): _FakeLibrary(group, group_ready),
                str(member_dir.resolve()): _FakeLibrary(member),
            }

            def open_library(_game, profile_dir, log_fn=None):
                return libraries[str(Path(profile_dir).resolve())]

            with mock.patch.object(
                    FileGraphService, "open_library", staticmethod(open_library)):
                return groups._stale_group_entries(
                    None, group_dir, {"Mod": ("Member", "Mod")}, print)

    def test_matching_fingerprints_are_clean(self) -> None:
        stale, member = self._stale({"Mod": b"a"}, {"Mod": b"a"})
        self.assertEqual(stale, [])
        self.assertEqual(member, {"Mod": b"a"})

    def test_changed_member_fingerprint_is_stale(self) -> None:
        stale, _ = self._stale({"Mod": b"a"}, {"Mod": b"b"})
        self.assertEqual(stale, ["Mod"])

    def test_recorded_pair_hides_installer_fingerprint_mismatch(self) -> None:
        pair = [b"b".hex(), b"a".hex()]
        stale, _ = self._stale({"Mod": b"a"}, {"Mod": b"b"}, synced={"mod": pair})
        self.assertEqual(stale, [])
        stale, _ = self._stale({"Mod": b"a"}, {"Mod": b"c"}, synced={"mod": pair})
        self.assertEqual(stale, ["Mod"])

    def test_freshly_built_group_catalog_is_not_refreshed_again(self) -> None:
        stale, member = self._stale(
            {"Mod": b"a"}, {"Mod": b"b"}, group_ready=False)
        self.assertEqual(stale, [])
        self.assertEqual(member, {"Mod": b"b"})

    def test_member_without_manifest_stays_stale(self) -> None:
        stale, member = self._stale({"Mod": b"a"}, {}, group_ready=False)
        self.assertEqual(stale, ["Mod"])
        self.assertEqual(member, {})


class GroupStateAdoptionTests(unittest.TestCase):
    def test_new_arrivals_adopt_member_notes_once_per_member_read(self) -> None:
        from unittest import mock

        from Utils.profiles import groups
        from Utils.profiles import state

        with tempfile.TemporaryDirectory() as temporary:
            profiles = Path(temporary)
            group = profiles / "Group"
            member = profiles / "Member"
            group.mkdir()
            member.mkdir()
            reads: list[Path] = []
            real_reader = state.read_mod_notes

            def counting_reader(directory, *args, **kwargs):
                reads.append(Path(directory))
                return real_reader(directory, *args, **kwargs)

            notes = {"A": "note a", "B": "note b"}
            state.write_mod_notes(member, notes)
            adds = [{"member": "Member", "folder": name} for name in notes]
            with mock.patch.object(groups, "read_mod_notes", counting_reader):
                groups._reconcile_mod_state(group, profiles, [], [], adds)
            self.assertEqual(state.read_mod_notes(group, None), notes)
            self.assertEqual(reads.count(member), 1)


class GroupMemberInheritanceTests(unittest.TestCase):
    def _profiles(self, root: Path, **by_name: dict) -> None:
        for name, settings in by_name.items():
            (root / name).mkdir()
            write_profile_settings(root / name, settings)

    def test_group_inherits_highest_priority_member_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._profiles(
                root,
                mine={"profile_specific_mods": True},
                a={"game_path": "/a/stock", "wabbajack_install_id": "A"},
                b={"game_path": "/b/stock", "wabbajack_install_id": "B",
                   "wabbajack_directory": "/b", "wabbajack_adjustments": ["dll:x"]},
                grp={"is_group": True, "group_members": ["mine", "a", "b"]},
            )
            got = effective_profile_settings(root / "grp")
            self.assertEqual(got["game_path"], "/a/stock")
            self.assertEqual(got["wabbajack_install_id"], "A")
            self.assertNotIn("wabbajack_directory", got)
            self.assertNotIn("game_path", effective_profile_settings(root / "mine"))

    def test_explicit_group_game_path_wins(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._profiles(
                root,
                a={"game_path": "/a/stock", "wabbajack_install_id": "A"},
                grp={"is_group": True, "group_members": ["a"], "game_path": "/own"},
            )
            got = effective_profile_settings(root / "grp")
            self.assertEqual(got["game_path"], "/own")
            self.assertNotIn("wabbajack_install_id", got)

    def test_membership_change_is_picked_up_without_rewrite(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._profiles(
                root,
                a={"game_path": "/a/stock"},
                grp={"is_group": True, "group_members": []},
            )
            self.assertNotIn("game_path", effective_profile_settings(root / "grp"))
            write_profile_settings(root / "grp", {"is_group": True, "group_members": ["a"]})
            self.assertEqual(effective_profile_settings(root / "grp")["game_path"], "/a/stock")

    def test_uses_stock_game_for_group(self) -> None:
        from Utils.wabbajack.runtime import uses_stock_game
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            stock = root / "wj" / "root" / "Stock"
            stock.mkdir(parents=True)
            self._profiles(
                root,
                a={"game_path": str(stock), "wabbajack_install_id": "A",
                   "wabbajack_directory": str(root / "wj")},
                grp={"is_group": True, "group_members": ["a"]},
            )

            class Game:
                _active_profile_dir = root / "grp"

                @staticmethod
                def get_game_path():
                    return stock

            self.assertTrue(uses_stock_game(Game))


class GroupMemberExecutableTests(unittest.TestCase):
    def _setup(self, root: Path):
        from Utils.profiles.state import write_custom_exes
        tools = root / "tools"
        tools.mkdir()
        for name in ("a.exe", "b.exe", "own.exe"):
            (tools / name).write_text("", encoding="utf-8")
        workdir = root / "work"
        workdir.mkdir()
        for name, settings in {"mem": {"game_path": "/stock"},
                               "grp": {"is_group": True, "group_members": ["mem"]}}.items():
            (root / name).mkdir()
            write_profile_settings(root / name, settings)
        write_custom_exes(root / "mem", [str(tools / "a.exe"), str(tools / "b.exe")])
        from Utils.profiles.state import _update_key
        _update_key(root / "mem", "wabbajack_working_directories", {str(tools / "a.exe"): str(workdir)})
        (root / "mem" / "exe_args.json").write_text(
            json.dumps({"a.exe": "-member", "b.exe": "-b"}), encoding="utf-8")

        class Game:
            name = "G"
            _active_profile_dir = root / "grp"

        return Game, tools, workdir

    def _patched(self, root: Path):
        return patch("Utils.executables.launch.get_exe_args_path",
                     return_value=root / "global_args.json")

    def test_group_lists_member_exes_args_and_workdirs(self) -> None:
        from Utils.executables.launch import load_custom_exes, load_exe_args
        from Utils.wabbajack.runtime import working_directory
        with tempfile.TemporaryDirectory() as temporary, self._patched(Path(temporary)):
            root = Path(temporary)
            game, tools, workdir = self._setup(root)
            self.assertEqual(load_custom_exes(game), [tools / "a.exe", tools / "b.exe"])
            self.assertEqual(load_exe_args(game, "a.exe"), "-member")
            self.assertEqual(working_directory(game, tools / "a.exe"), workdir)
            self.assertEqual(working_directory(game, tools / "b.exe"), tools)

    def test_group_entries_win_and_writes_stay_in_group(self) -> None:
        from Utils.executables.launch import (
            add_custom_exe, load_custom_exes, load_exe_args, save_exe_args)
        from Utils.profiles.state import _update_key, read_custom_exes
        with tempfile.TemporaryDirectory() as temporary, self._patched(Path(temporary)):
            root = Path(temporary)
            game, tools, workdir = self._setup(root)
            member_before = (root / "mem" / "profile_state.json").read_text(encoding="utf-8")
            member_args = (root / "mem" / "exe_args.json").read_text(encoding="utf-8")
            add_custom_exe(game, tools / "own.exe")
            add_custom_exe(game, tools / "a.exe")
            save_exe_args(game, "a.exe", "-group")
            self.assertEqual(load_exe_args(game, "a.exe"), "-group")
            self.assertEqual(load_exe_args(game, "b.exe"), "-b")
            self.assertEqual(load_custom_exes(game),
                             [tools / "own.exe", tools / "a.exe", tools / "b.exe"])
            self.assertEqual(read_custom_exes(root / "grp"),
                             [str(tools / "own.exe"), str(tools / "a.exe")])
            other = root / "other"
            other.mkdir()
            _update_key(root / "grp", "wabbajack_working_directories", {str(tools / "a.exe"): str(other)})
            from Utils.wabbajack.runtime import working_directory
            self.assertEqual(working_directory(game, tools / "a.exe"), other)
            self.assertEqual((root / "mem" / "profile_state.json").read_text(encoding="utf-8"),
                             member_before)
            self.assertEqual((root / "mem" / "exe_args.json").read_text(encoding="utf-8"), member_args)

    def test_removing_inherited_exe_hides_it_in_group_only(self) -> None:
        from Utils.executables.launch import add_custom_exe, load_custom_exes, remove_custom_exe
        from Utils.profiles.state import read_custom_exes
        with tempfile.TemporaryDirectory() as temporary, self._patched(Path(temporary)):
            root = Path(temporary)
            game, tools, _ = self._setup(root)
            remove_custom_exe(game, tools / "b.exe")
            self.assertEqual(load_custom_exes(game), [tools / "a.exe"])
            self.assertEqual(read_custom_exes(root / "mem"), [str(tools / "a.exe"), str(tools / "b.exe")])
            self.assertEqual(read_custom_exes(root / "grp"), [])
            add_custom_exe(game, tools / "b.exe")
            self.assertEqual(load_custom_exes(game), [tools / "b.exe", tools / "a.exe"])

    def test_membership_change_and_own_game_path_are_picked_up(self) -> None:
        from Utils.executables.launch import load_custom_exes
        with tempfile.TemporaryDirectory() as temporary, self._patched(Path(temporary)):
            root = Path(temporary)
            game, tools, _ = self._setup(root)
            write_profile_settings(root / "grp", {"is_group": True, "group_members": []})
            self.assertEqual(load_custom_exes(game), [])
            write_profile_settings(root / "grp", {"is_group": True, "group_members": ["mem"]})
            self.assertEqual(len(load_custom_exes(game)), 2)
            write_profile_settings(root / "grp", {"is_group": True, "group_members": ["mem"],
                                                  "game_path": "/own"})
            self.assertEqual(load_custom_exes(game), [])


if __name__ == "__main__":
    unittest.main()
