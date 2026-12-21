"""Tests for the one-time terrain-v1 world migration."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from adventure.terrain.tools.migrate_worlds import (
    BACKUP_SUFFIX,
    TARGET_GENERATOR,
    migrate_world_file,
)
from adventure.world import World


def _legacy_payload(seed: str) -> dict:
    return {
        "format": 5,
        "worldId": "legacy-world-id",
        "worldName": "旧世界",
        "generator": "terrain-v1",
        "seed": seed,
        "chunkSize": 16,
        "actors": [
            {
                "actorId": "legacy-human",
                "kind": "human",
                "name": "Human",
                "x": 0,
                "y": 0,
                "steps": 7,
            },
            {
                "actorId": "legacy-ai",
                "kind": "ai",
                "name": "DeepSeek",
                "x": 1,
                "y": 0,
                "steps": 2,
            },
        ],
        "chunks": {},
        "createdAt": "2026-01-01T00:00:00+00:00",
        "updatedAt": "2026-01-01T00:00:00+00:00",
    }


class MigrationTests(unittest.TestCase):
    def test_migrates_generator_clears_chunks_and_relocates_actors(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "world.json"
            payload = _legacy_payload("ui-test-seed")
            original = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
            path.write_text(original, encoding="utf-8")

            message = migrate_world_file(path)

            self.assertTrue(path.with_name(path.name + BACKUP_SUFFIX).exists())
            backup_text = path.with_name(path.name + BACKUP_SUFFIX).read_text(
                encoding="utf-8"
            )
            self.assertEqual(backup_text, original)
            self.assertIn("migrated", message)

            migrated = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(migrated["generator"], TARGET_GENERATOR)
            self.assertEqual(migrated["chunks"], {})
            self.assertEqual(migrated["worldId"], "legacy-world-id")
            self.assertEqual(migrated["worldName"], "旧世界")
            self.assertEqual(migrated["seed"], "ui-test-seed")
            self.assertEqual(
                [(actor["actorId"], actor["kind"], actor["name"], actor["steps"]) for actor in migrated["actors"]],
                [
                    ("legacy-human", "human", "Human", 7),
                    ("legacy-ai", "ai", "DeepSeek", 2),
                ],
            )

            world = World.load(path)
            self.assertEqual(world.generator_id, TARGET_GENERATOR)
            self.assertEqual(world.chunk_count, 0)
            positions = set()
            for actor in world.actors:
                position = (actor.x, actor.y)
                positions.add(position)
                self.assertTrue(
                    world.chunk_manager.is_walkable(world.tile_code(actor.x, actor.y))
                )
            self.assertEqual(len(positions), 2)
            # The legacy origin is ocean for this seed; at least one actor was
            # relocated away from it.
            self.assertNotIn((0, 0), positions)

    def test_already_migrated_world_is_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "world.json"
            payload = _legacy_payload("some-seed")
            payload["generator"] = TARGET_GENERATOR
            path.write_text(json.dumps(payload), encoding="utf-8")
            before = path.read_text(encoding="utf-8")

            message = migrate_world_file(path)

            self.assertIn("skip", message)
            self.assertEqual(path.read_text(encoding="utf-8"), before)
            self.assertFalse(path.with_name(path.name + BACKUP_SUFFIX).exists())


if __name__ == "__main__":
    unittest.main()
