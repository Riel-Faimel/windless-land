import tempfile
import unittest
from pathlib import Path

from adventure.world import World
from adventure.world_store import WorldCatalog, WorldSummary


class WorldCatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.saves_dir = Path(self.temp.name) / "saves"
        self.catalog = WorldCatalog(self.saves_dir)

    def test_empty_catalog_and_creating_directory_backed_worlds(self) -> None:
        self.assertEqual(self.catalog.list_worlds(), [])

        first = self.catalog.create_world("  北境营地  ", "seed-one")
        second = self.catalog.create_world("南边小径", None)
        self.assertEqual(first.name, "北境营地")
        self.assertEqual(first.seed, "seed-one")
        self.assertTrue(first.world_id)
        self.assertTrue(first.valid)
        self.assertEqual(first.path, self.saves_dir / "worlds" / first.id / "world.json")
        self.assertTrue(first.path.is_file())
        self.assertTrue(second.seed)
        self.assertNotEqual(first.id, second.id)

        entries = self.catalog.list_worlds()
        self.assertEqual({entry.id for entry in entries}, {first.id, second.id})
        self.assertTrue(all(entry.valid for entry in entries))
        loaded = World.load(first.path)
        self.assertEqual(loaded.name, "北境营地")
        self.assertEqual(loaded.world_id, first.world_id)

    def test_legacy_single_save_is_listed_and_can_be_removed(self) -> None:
        legacy = World.create("legacy-seed", self.saves_dir / "adventure.json", name="旧存档")
        self.assertTrue(legacy.save_path.is_file())

        entries = self.catalog.list_worlds()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].id, "adventure")
        self.assertEqual(entries[0].name, "旧存档")
        self.assertEqual(entries[0].path, self.saves_dir / "adventure.json")

        self.catalog.delete_world(entries[0])
        self.assertFalse((self.saves_dir / "adventure.json").exists())
        self.assertEqual(self.catalog.list_worlds(), [])

    def test_corrupt_world_is_visible_without_breaking_the_list(self) -> None:
        valid = self.catalog.create_world("正常世界", "ok-seed")
        broken_dir = self.saves_dir / "worlds" / "broken"
        broken_dir.mkdir(parents=True)
        (broken_dir / "world.json").write_text("{not json", encoding="utf-8")

        entries = self.catalog.list_worlds()
        self.assertEqual(len(entries), 2)
        broken = next(entry for entry in entries if entry.id == "broken")
        self.assertFalse(broken.valid)
        self.assertIn("无法读取", broken.name)
        self.assertIsNone(broken.world_id)
        self.assertTrue(broken.error)
        self.assertIn(valid.id, {entry.id for entry in entries})
        self.assertTrue(entries[0].valid)

    def test_delete_removes_the_whole_world_directory_but_rejects_foreign_paths(self) -> None:
        created = self.catalog.create_world("要删除的世界", "delete-seed")
        world_dir = created.path.parent
        self.catalog.delete_world(created)
        self.assertFalse(world_dir.exists())
        self.assertEqual(self.catalog.list_worlds(), [])

        other_catalog = WorldCatalog(Path(self.temp.name) / "other-saves")
        foreign = other_catalog.create_world("外面的世界", "foreign-seed")
        with self.assertRaises(ValueError):
            self.catalog.delete_world(foreign)
        self.assertTrue(foreign.path.is_file())

        fake = WorldSummary(
            id="fake",
            world_id="fake",
            name="fake",
            seed="fake",
            path=self.saves_dir / "not-a-world.json",
            x=0,
            y=0,
            steps=0,
            chunks=0,
            companion_name=None,
            created_at=None,
            updated_at=None,
            modified_at=0.0,
            size_bytes=0,
        )
        with self.assertRaises(ValueError):
            self.catalog.delete_world(fake)

    def test_name_validation_and_blank_seed_becoming_random(self) -> None:
        with self.assertRaises(ValueError):
            self.catalog.create_world("", "seed")
        self.assertEqual(self.catalog.list_worlds(), [])
        worlds_dir = self.saves_dir / "worlds"
        self.assertFalse(worlds_dir.exists() and any(worlds_dir.iterdir()))

        created = self.catalog.create_world("空白种子", "   ")
        self.assertTrue(created.seed)
        self.assertEqual(len(self.catalog.list_worlds()), 1)


if __name__ == "__main__":
    unittest.main()
