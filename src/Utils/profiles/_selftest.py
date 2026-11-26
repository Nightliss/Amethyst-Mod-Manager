"""Focused regression tests for profile backup and restore.

Run from the repository root with::

    PYTHONPATH=src python3 -m Utils.profiles._selftest -v
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
