import os
import tempfile
import threading
import time
import unittest
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

# Keep UI tests headless while still using the installed Windows fonts.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and "QT_QPA_FONTDIR" not in os.environ:
    os.environ["QT_QPA_FONTDIR"] = r"C:\Windows\Fonts"

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QImage, QKeyEvent, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from adventure.api import GameApiServer
from adventure.client import (
    MAX_CHAT_MESSAGES,
    ChatMessage,
    RemoteWorld,
    _parse_chat_messages,
)
from adventure.client_session import ClientSession
from adventure.ecology import ECOLOGY_VERSION
from adventure.errors import WorldError
from adventure.inventory import HAND_SIZE, empty_inventory
from adventure.remote_worker import RemoteConnection, RemoteWorker
from adventure.solar import (
    CELLS_PER_SOLAR_HOUR,
    SOLAR_DAY_SECONDS,
    SOLAR_YEAR_SECONDS,
    SolarSnapshot,
)
from adventure.sprites import SpriteAssetError, get_sprite_bank
from adventure.structures.palette import (
    FLOOR_VARIANTS,
    PILLAR_VARIANTS,
    RUBBLE_VARIANTS,
    WALL_VARIANTS,
)
from adventure.terrain import VARIANTS_PER_TERRAIN, get_generator_appearance
from adventure.tests._wire_http import write_session_file
from adventure.ui import (
    CELL_SIZE,
    GameCanvas,
    MainWindow,
    MapCanvas,
    MapWindow,
    SOLAR_NIGHT_TINT_MAX_ALPHA,
    SOLAR_REFRESH_MS,
    SOLAR_TINT_STOPS,
    _ActorMotion,
    _MAP_LEGEND_MARKERS,
    _paint_map_marker,
    _path_cells,
    _sleep_quality_label,
    apply_dark_theme,
    solar_tint_alpha,
    solar_tint_gradient,
    solar_tint_stops,
)
from adventure.world import World

# The terrain field model is being implemented separately; real World
# generation tests stay marked blocked until it exists, while canvas tests
# below use a minimal fake RemoteWorld and always run.
_WORLD_GENERATION_READY = find_spec("adventure.terrain.fields.model") is not None


@unittest.skipUnless(
    _WORLD_GENERATION_READY,
    "blocked: adventure.terrain.fields.model is still being implemented",
)
class WorldUiTests(unittest.TestCase):
    """Exercise the production path: UI -> RemoteWorld -> HTTP -> World."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        apply_dark_theme(cls.app)

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.json"
        self.session_file = Path(self.temp.name) / "session.json"
        # A seed with a wide walkable plain around the origin, so the UI
        # motion tests are about interpolation/input rather than pathfinding.
        self.world = World.create("performance", self.save_path, name="UI 测试世界")
        self.server = GameApiServer(self.world, self.session_file)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.remote = RemoteWorld(self.session_file)
        self.remote.join_as_human()
        self.remote.refresh_view(33, 20)
        self.window = MainWindow(self.remote)
        self.window.show()
        self.app.processEvents()
        self.canvas = self.window.canvas
        self.canvas.setFocus()
        self.app.processEvents()

    def tearDown(self) -> None:
        self.window.close()
        self.remote.release_controller()
        self.app.processEvents()

    def _actor(self):
        return self.world.require_actor(self.remote.actor_id)

    def test_arrow_keys_move_and_the_server_persists(self) -> None:
        QTest.keyClick(self.canvas, Qt.Key.Key_Right)
        QTest.keyClick(self.canvas, Qt.Key.Key_Right)
        QTest.keyClick(self.canvas, Qt.Key.Key_Up)
        self.app.processEvents()

        actor = self._actor()
        self.assertEqual((actor.x, actor.y), (2, -1))
        self.assertEqual(actor.steps, 3)
        self.assertIn("位置  (2, -1)", self.window.stats_label.text())
        self.assertIn("角色 1", self.window.stats_label.text())
        self.assertIn("performance", self.window.seed_label.text())
        self.assertIn("UI 测试世界", self.window.windowTitle())

        loaded = World.load(self.save_path)
        loaded_actor = loaded.require_actor(self.remote.actor_id)
        self.assertEqual((loaded_actor.x, loaded_actor.y, loaded_actor.steps), (2, -1, 3))

    def test_wasd_keys_move_and_the_server_persists(self) -> None:
        QTest.keyClick(self.canvas, Qt.Key.Key_D)
        QTest.keyClick(self.canvas, Qt.Key.Key_A)
        QTest.keyClick(self.canvas, Qt.Key.Key_W)
        QTest.keyClick(self.canvas, Qt.Key.Key_S)
        self.app.processEvents()

        actor = self._actor()
        self.assertEqual((actor.x, actor.y, actor.steps), (0, 0, 4))
        loaded = World.load(self.save_path)
        loaded_actor = loaded.require_actor(self.remote.actor_id)
        self.assertEqual(
            (loaded_actor.x, loaded_actor.y, loaded_actor.steps),
            (0, 0, 4),
        )

    def test_holding_a_direction_key_repeats_at_walk_cadence(self) -> None:
        QTest.keyPress(self.canvas, Qt.Key.Key_Right)
        self.app.processEvents()
        self.assertEqual(self._actor().x, 1)
        self.assertGreaterEqual(self.canvas._move_repeat_timer.interval(), 100)
        QTest.qWait(240)
        moved_while_held = self._actor().x
        # The old OS key-repeat path produced dozens of moves in this window.
        self.assertGreaterEqual(moved_while_held, 2)
        self.assertLessEqual(moved_while_held, 5)
        QTest.keyRelease(self.canvas, Qt.Key.Key_Right)
        self.app.processEvents()
        released_x = self._actor().x
        QTest.qWait(280)
        self.assertEqual(self._actor().x, released_x)
        self.assertFalse(self.canvas._move_repeat_timer.isActive())

    def test_walking_generates_new_chunks_and_persists_them(self) -> None:
        initial_chunks = self.world.chunk_count
        for _ in range(60):
            QTest.keyClick(self.canvas, Qt.Key.Key_Right)
        self.app.processEvents()
        self.assertEqual(self._actor().x, 60)
        self.assertGreater(self.world.chunk_count, initial_chunks)
        loaded = World.load(self.save_path)
        self.assertEqual((loaded.require_actor(self.remote.actor_id).x, loaded.require_actor(self.remote.actor_id).y), (60, 0))
        self.assertEqual(set(loaded.chunks), set(self.world.chunks))

    def test_all_terrain_v2_variants_are_rendered(self) -> None:
        self.assertEqual(self.remote.generator, "terrain-v2")
        appearances = get_generator_appearance("terrain-v2")
        expected_codes = {
            terrain_id * VARIANTS_PER_TERRAIN + variant
            for terrain_id, appearance in appearances.items()
            for variant in range(len(appearance.palette))
        }
        self.assertEqual(
            len(expected_codes),
            sum(len(appearance.palette) for appearance in appearances.values()),
        )
        self.assertEqual(set(self.canvas._tile_pixmaps), expected_codes)
        self.assertTrue(all(not pixmap.isNull() for pixmap in self.canvas._tile_pixmaps.values()))

    def test_c_key_toggles_overlay_without_topbar_buttons(self) -> None:
        self.assertFalse(hasattr(self.window, "chunk_button"))
        self.assertFalse(hasattr(self.window, "map_button"))
        self.assertFalse(self.canvas.show_chunk_borders)
        QTest.keyClick(self.canvas, Qt.Key.Key_C)
        self.assertTrue(self.canvas.show_chunk_borders)
        QTest.keyClick(self.canvas, Qt.Key.Key_C)
        self.assertFalse(self.canvas.show_chunk_borders)

    def test_multiple_actors_and_speech_render(self) -> None:
        ai = self.world.add_actor("ai", "DeepSeek").actor
        human = self.world.add_actor("human", "Alice").actor
        self.world.apply_command(ai.actor_id, {"action": "say", "text": "我来了。", "duration": 5})
        self.window._poll_world()
        self.app.processEvents()
        self.assertEqual(self.window._known_revision, self.world.revision)
        self.assertEqual(self.window.world.actor_count, 3)
        self.assertFalse(self.canvas.grab().isNull())
        self.assertEqual(self.window.world.speech_for(ai.actor_id), "我来了。")
        self.assertIsNotNone(self.canvas._motions.get(human.actor_id))

    def test_other_actor_blocks_movement_and_shows_name(self) -> None:
        self.world.add_actor("ai", "DeepSeek")
        QTest.keyClick(self.canvas, Qt.Key.Key_Right)
        self.app.processEvents()
        actor = self._actor()
        self.assertEqual((actor.x, actor.y), (0, 0))
        self.assertIn("DeepSeek", self.window.hint_label.text())
        self.window._restore_hint()
        self.assertIn("方向键 / WASD 移动", self.window.hint_label.text())

    def test_actor_motion_interpolates_and_finishes(self) -> None:
        motion = _ActorMotion(0, 0, 100.0)
        motion.retarget(1, 0, 100.0)
        self.assertEqual(motion.position(100.0), (0.0, 0.0))
        mid_x = motion.position(100.05)[0]
        self.assertGreater(mid_x, 0.0)
        self.assertLess(mid_x, 1.0)
        self.assertGreater(motion.walk_amount(100.05), 0.0)
        self.assertTrue(motion.is_animating(100.05))
        self.assertEqual(motion.position(101.0), (1.0, 0.0))
        self.assertFalse(motion.is_animating(101.0))

    def test_walking_animation_renders_and_settles(self) -> None:
        QTest.keyClick(self.canvas, Qt.Key.Key_Left)
        self.app.processEvents()
        self.canvas.grab()
        self.assertEqual(self._actor().x, -1)
        motion = self.canvas._motions[self.remote.actor_id]
        self.assertGreater(motion.duration, 0.0)
        self.assertEqual(motion.target_x, -1.0)
        QTest.qWait(450)
        self.assertEqual(motion.position(time.monotonic()), (-1.0, 0.0))
        self.assertFalse(self.canvas._motion_timer.isActive())

    def test_ai_walk_animation_starts_when_it_moves(self) -> None:
        ai = self.world.add_actor("ai", "DeepSeek").actor
        self.window._poll_world()
        self.app.processEvents()
        self.canvas.grab()
        result = self.world.apply_command(ai.actor_id, {"action": "move", "dx": 0, "dy": 1})
        self.assertEqual(result["result"]["moved"], 1)
        self.window._poll_world()
        self.canvas.grab()
        motion = self.canvas._motions.get(ai.actor_id)
        self.assertIsNotNone(motion)
        self.assertGreater(motion.duration, 0.0)
        self.assertEqual((motion.target_x, motion.target_y), (float(ai.x), float(ai.y + 1)))
        QTest.qWait(350)
        self.assertFalse(self.canvas._motion_timer.isActive())

    def test_server_side_actor_changes_arrive_through_polling(self) -> None:
        ai = self.world.add_actor("ai", "RemoteAI").actor
        self.world.apply_command(ai.actor_id, {"action": "move", "dx": 0, "dy": 1})
        self.world.apply_command(ai.actor_id, {"action": "say", "text": "收到。", "duration": 5})
        QTest.qWait(320)
        remote_ai = next((actor for actor in self.remote.actors if actor.actor_id == ai.actor_id), None)
        self.assertIsNotNone(remote_ai)
        self.assertEqual(remote_ai.name, "RemoteAI")
        self.assertEqual((remote_ai.x, remote_ai.y), (1, 1))
        self.assertEqual(self.remote.speech_for(ai.actor_id), "收到。")
        self.assertEqual(self.remote.actor_count, 2)


class _FakeWorld:
    """Minimal RemoteWorld stand-in for canvas tests that need no server."""

    def __init__(self, actors, *, tiles=None) -> None:
        self.generator = "terrain-v2"
        self.actor_id = actors[0].actor_id
        self.actors = tuple(actors)
        self._tiles = dict(tiles or {})
        self.tile_reads: list[tuple[int, int]] = []
        self.commands: list[dict] = []
        self.name = "地图测试世界"
        self.seed = "map-test-seed"
        self.revision = 1
        self.chunk_count = 1
        self.last_view_generated = 0
        self.actor_count = len(self.actors)
        self.save_path = Path("world.json")
        self.chat = ()
        self.chat_count = 0
        self.inventory = empty_inventory()
        self.body = None
        self.campfires = ()
        self.campfire_count = 0
        self.resting = False
        self.x = 0
        self.y = 0
        self.steps = 0
        self._view = None

    @property
    def self_actor(self):
        return next(
            (actor for actor in self.actors if actor.actor_id == self.actor_id),
            None,
        )

    def tile_code(self, x: int, y: int) -> int:
        self.tile_reads.append((int(x), int(y)))
        return self._tiles.get((int(x), int(y)), 0)

    def speech_for(self, actor_id: str) -> str | None:
        return None

    def refresh_view(self, cols: int, rows: int) -> int:
        return 0

    def command(self, command: dict) -> dict:
        self.commands.append(dict(command))
        actor = self.self_actor
        if actor is None or command.get("action") != "move":
            return {
                "actorId": self.actor_id,
                "result": {"moved": 0, "blockedBy": None, "generated": 0},
            }
        dx = int(command.get("dx", 0))
        dy = int(command.get("dy", 0))
        steps = int(command.get("steps", 1))
        moved = 0
        for _ in range(steps):
            actor.x += dx
            actor.y += dy
            actor.steps += 1
            moved += 1
        return {
            "actorId": actor.actor_id,
            "result": {"moved": moved, "blockedBy": None, "generated": 0},
        }


def _actor(
    actor_id: str,
    *,
    kind: str = "human",
    name: str | None = None,
    x: int = 0,
    y: int = 0,
):
    return SimpleNamespace(
        actor_id=actor_id,
        kind=kind,
        name=name or actor_id,
        x=x,
        y=y,
        steps=0,
    )


def _tile(terrain_id: int, variant: int = 0) -> int:
    return terrain_id * VARIANTS_PER_TERRAIN + variant


def _mean_rgb(image: QImage) -> tuple[float, float, float]:
    """Average RGB of a rendered widget without depending on exact pixels."""
    image = image.convertToFormat(QImage.Format.Format_RGB888)
    width, height = image.width(), image.height()
    data = bytes(image.constBits())
    stride = image.bytesPerLine()
    totals = [0, 0, 0]
    samples = 0
    for y in range(0, height, 3):
        row = y * stride
        for x in range(0, width, 3):
            offset = row + x * 3
            totals[0] += data[offset]
            totals[1] += data[offset + 1]
            totals[2] += data[offset + 2]
            samples += 1
    return (
        totals[0] / samples,
        totals[1] / samples,
        totals[2] / samples,
    )


def _mean_luma(image: QImage) -> float:
    red, green, blue = _mean_rgb(image)
    return (red + green + blue) / 3.0


def _warm_pixel_count(image: QImage) -> int:
    """Count orange/yellow pixels (used to detect the code-drawn campfire)."""
    count = 0
    for y in range(image.height()):
        for x in range(image.width()):
            color = image.pixelColor(x, y)
            red, green, blue = color.red(), color.green(), color.blue()
            if red > 170 and red > green + 25 and red > blue + 50:
                count += 1
    return count


def _rgb_bytes(image: QImage) -> bytes:
    converted = image.convertToFormat(QImage.Format.Format_RGB888)
    return bytes(converted.constBits())


class _QtTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        apply_dark_theme(cls.app)


class TilePaintingTests(_QtTestCase):
    def setUp(self) -> None:
        self.appearances = get_generator_appearance("terrain-v2")
        self.canvas = GameCanvas(_FakeWorld([_actor("self")]))

    def test_all_variants_render_for_every_style(self) -> None:
        expected = {
            terrain_id * VARIANTS_PER_TERRAIN + variant
            for terrain_id, appearance in self.appearances.items()
            for variant in range(len(appearance.palette))
        }
        self.assertEqual(len(expected), 36)
        self.assertEqual(set(self.canvas._tile_pixmaps), expected)
        self.assertTrue(
            all(not pixmap.isNull() for pixmap in self.canvas._tile_pixmaps.values())
        )

    def test_styles_and_variants_are_visually_distinct(self) -> None:
        images_by_style: dict[str, tuple[bytes, ...]] = {}
        for terrain_id, appearance in self.appearances.items():
            images = []
            for variant in range(len(appearance.palette)):
                code = terrain_id * VARIANTS_PER_TERRAIN + variant
                image = self.canvas._tile_pixmaps[code].toImage().convertToFormat(
                    QImage.Format.Format_RGBA8888
                )
                images.append(bytes(image.constBits()))
            with self.subTest(style=appearance.style):
                self.assertEqual(len(images), 4)
                self.assertEqual(
                    len(set(images)),
                    4,
                    f"{appearance.style} variants are not distinct",
                )
            images_by_style[appearance.style] = tuple(images)
        self.assertEqual(
            set(images_by_style),
            {
                "grass",
                "river",
                "wetland",
                "stream",
                "great_river",
                "ocean",
                "tundra",
                "snow",
                "riverbank",
            },
        )
        self.assertEqual(
            len(set(images_by_style.values())),
            9,
            "terrain styles are not visually distinct",
        )

    def test_unknown_style_still_raises(self) -> None:
        with self.assertRaises(SpriteAssetError) as caught:
            get_sprite_bank(cell_pixels=CELL_SIZE).terrain_image("lava", 0)
        self.assertIn("lava", str(caught.exception))

    def test_canvas_paints_with_new_styles(self) -> None:
        self.assertFalse(self.canvas.grab().isNull())


class SolarUiTests(_QtTestCase):
    """Longitude-local daylight tint, top-bar clock and missing-solar fallback."""

    def test_solar_tint_mapping_day_night_and_twilight_gradient(self) -> None:
        day = SolarSnapshot.sample(SOLAR_DAY_SECONDS * 0.5, 0)
        night = SolarSnapshot.sample(0.0, 0)
        self.assertEqual(solar_tint_alpha(1.0), 0)
        self.assertEqual(solar_tint_alpha(0.0), SOLAR_NIGHT_TINT_MAX_ALPHA)
        self.assertEqual(
            solar_tint_alpha(0.5), round(SOLAR_NIGHT_TINT_MAX_ALPHA * 0.5)
        )
        values = [solar_tint_alpha(index / 20.0) for index in range(21)]
        self.assertEqual(values, sorted(values, reverse=True))
        self.assertEqual(solar_tint_alpha(-1.0), SOLAR_NIGHT_TINT_MAX_ALPHA)
        self.assertEqual(solar_tint_alpha(2.0), 0)
        self.assertEqual(solar_tint_stops(None, -10, 10), [])
        self.assertIsNone(solar_tint_gradient(None, -10, 10, 0, 100))

        day_stops = solar_tint_stops(day, -2048, 2048)
        self.assertEqual(len(day_stops), SOLAR_TINT_STOPS)
        self.assertTrue(all(alpha == 0 for _, alpha in day_stops))
        self.assertIsNone(solar_tint_gradient(day, -2048, 2048, 0, 100))

        night_stops = solar_tint_stops(night, -2048, 2048)
        self.assertTrue(
            all(alpha == SOLAR_NIGHT_TINT_MAX_ALPHA for _, alpha in night_stops)
        )
        night_gradient = solar_tint_gradient(night, -2048, 2048, 0, 100)
        self.assertIsNotNone(night_gradient)
        assert night_gradient is not None
        gradient_stops = night_gradient.stops()
        self.assertEqual(len(gradient_stops), SOLAR_TINT_STOPS)
        self.assertEqual(gradient_stops[0][1].alpha(), SOLAR_NIGHT_TINT_MAX_ALPHA)

        # At local sunset (x=0) the west edge is noon and the east edge is
        # midnight: one horizontal gradient spans both without any global flag.
        dusk = SolarSnapshot.sample(SOLAR_DAY_SECONDS * 0.75, 0)
        dusk_stops = solar_tint_stops(
            dusk, -6 * CELLS_PER_SOLAR_HOUR, 6 * CELLS_PER_SOLAR_HOUR
        )
        alphas = [alpha for _, alpha in dusk_stops]
        self.assertEqual(alphas[0], 0)
        self.assertEqual(alphas[-1], SOLAR_NIGHT_TINT_MAX_ALPHA)
        self.assertEqual(alphas, sorted(alphas))
        self.assertTrue(
            any(0 < alpha < SOLAR_NIGHT_TINT_MAX_ALPHA for alpha in alphas)
        )
        self.assertEqual(dusk_stops[0][0], 0.0)
        self.assertEqual(dusk_stops[-1][0], 1.0)

    def test_canvas_day_night_tint_changes_brightness_without_exact_colors(self) -> None:
        brightness: dict[str, float] = {}
        for label, epoch in (
            ("day", SOLAR_DAY_SECONDS * 0.5),
            ("twilight", SOLAR_DAY_SECONDS * 0.75),
            ("night", 0.0),
        ):
            world = _FakeWorld([_actor("self", x=0)])
            world.solar = SolarSnapshot.sample(epoch, 0)
            canvas = GameCanvas(world)
            canvas.resize(330, 210)
            try:
                brightness[label] = _mean_luma(canvas.grab().toImage())
            finally:
                canvas.close()
                canvas.deleteLater()
        self.app.processEvents()
        self.assertLess(brightness["night"], brightness["twilight"])
        self.assertLess(brightness["twilight"], brightness["day"])
        self.assertLess(brightness["night"], brightness["day"] * 0.9)

    def test_topbar_solar_chip_matches_snapshot_and_clears_on_missing(self) -> None:
        world = _FakeWorld([_actor("self", x=0)])
        world.solar = SolarSnapshot.sample(SOLAR_DAY_SECONDS * 0.5, 0)
        window = MainWindow(world)
        window.show()
        self.app.processEvents()
        try:
            self.assertIn("太阳时 12:00", window.solar_label.text())
            self.assertIn("昼", window.solar_label.text())
            self.assertFalse(window.solar_label.isHidden())
            tooltip = window.solar_label.toolTip()
            self.assertIn("经度", tooltip)
            self.assertIn("1024", tooltip)
            self.assertIn("24 分钟", tooltip)
            self.assertIn("纬度 0.0°", tooltip)
            self.assertIn("昼长 12.0 小时", tooltip)
            self.assertIn("赤纬", tooltip)
            self.assertEqual(window._solar_timer.interval(), SOLAR_REFRESH_MS)
            self.assertTrue(window._solar_timer.isActive())

            revision = world.revision
            world.solar = SolarSnapshot.sample(0.0, 0)
            window._refresh_solar()
            self.assertIn("太阳时 00:00", window.solar_label.text())
            self.assertIn("夜", window.solar_label.text())
            self.assertEqual(world.revision, revision)

            world.solar = None
            window._refresh_solar()
            self.assertEqual(window.solar_label.text(), "")
            self.assertTrue(window.solar_label.isHidden())
            self.assertFalse(window.canvas.grab().isNull())
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()
        self.assertFalse(window._solar_timer.isActive())

    def test_high_latitude_polar_day_uses_snapshot_values_in_chip_and_tooltip(
        self,
    ) -> None:
        world = _FakeWorld([_actor("self", x=0, y=0)])
        polar_day = SolarSnapshot.sample(SOLAR_YEAR_SECONDS / 4.0, 0.0, 80.0)
        self.assertAlmostEqual(polar_day.day_length_hours, 24.0)
        self.assertIsNone(polar_day.sunrise_local_hour)
        world.solar = polar_day
        # Every column has polar-day daylight, so the gradient stays untinted.
        stops = solar_tint_stops(polar_day, -2048, 2048)
        self.assertTrue(all(alpha == 0 for _, alpha in stops))
        self.assertIsNone(solar_tint_gradient(polar_day, -2048, 2048, 0, 100))

        window = MainWindow(world)
        window.show()
        self.app.processEvents()
        try:
            self.assertIn("昼", window.solar_label.text())
            tooltip = window.solar_label.toolTip()
            self.assertIn("纬度 80.0°", tooltip)
            self.assertIn("昼长 24.0 小时", tooltip)
            self.assertIn("昼长 24.0 小时", window.solar_label.accessibleName())
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_dedicated_timer_advances_label_without_network_or_revision(self) -> None:
        world = _FakeWorld([_actor("self", x=0)])
        # Local 12:00:30 at x=0; half a real second is 30 local seconds.
        world.solar = SolarSnapshot.sample(720.5, 0)
        window = MainWindow(world)
        window.show()
        self.app.processEvents()
        try:
            initial = window.solar_label.text()
            self.assertIn("太阳时 12:00", initial)
            self.assertEqual(world.revision, 1)
            deadline = time.monotonic() + 3.0
            while (
                time.monotonic() < deadline
                and window.solar_label.text() == initial
            ):
                QTest.qWait(25)
            self.assertRegex(window.solar_label.text(), r"太阳时 12:0[1-9] · 昼")
            # The fake world's refresh_view returned 0 throughout: the chip
            # moved only because its own timer/clocks advanced.
            self.assertEqual(world.revision, 1)
            self.assertEqual(world.commands, [])
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_missing_solar_has_no_chip_tint_or_errors(self) -> None:
        world = _FakeWorld([_actor("self")])
        self.assertFalse(hasattr(world, "solar"))
        window = MainWindow(world)
        window.show()
        self.app.processEvents()
        try:
            self.assertEqual(window.solar_label.text(), "")
            self.assertTrue(window.solar_label.isHidden())
            QTest.qWait(SOLAR_REFRESH_MS + 80)
            self.app.processEvents()
            self.assertEqual(window.solar_label.text(), "")
            self.assertTrue(window._solar_timer.isActive())
            self.assertFalse(window.canvas.grab().isNull())
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()
        self.assertFalse(window._solar_timer.isActive())


class WadingMotionTests(_QtTestCase):
    def test_path_cells_include_start_traversed_and_end(self) -> None:
        self.assertEqual(_path_cells((2, 3), (2, 3)), ((2, 3),))
        self.assertEqual(
            _path_cells((0, 0), (3, 0)),
            ((0, 0), (1, 0), (2, 0), (3, 0)),
        )
        self.assertEqual(
            _path_cells((0, 0), (0, -2)),
            ((0, 0), (0, -1), (0, -2)),
        )
        self.assertEqual(
            _path_cells((2, 2), (0, 0)),
            ((2, 2), (1, 1), (0, 0)),
        )
        path = _path_cells((0, 0), (2, 1))
        self.assertEqual(path[0], (0, 0))
        self.assertEqual(path[-1], (2, 1))
        self.assertEqual(len(path), 3)
        self.assertTrue(
            all(
                max(abs(a[0] - b[0]), abs(a[1] - b[1])) == 1
                for a, b in zip(path, path[1:])
            )
        )

    def test_wading_scale_slows_duration_and_phase(self) -> None:
        normal = _ActorMotion(0, 0, 100.0)
        waded = _ActorMotion(0, 0, 100.0)
        normal.retarget(1, 0, 100.0)
        waded.retarget(1, 0, 100.0, walk_scale=1.8)
        self.assertEqual(normal.walk_scale, 1.0)
        self.assertEqual(waded.walk_scale, 1.8)
        self.assertGreater(waded.duration, normal.duration)
        self.assertAlmostEqual(waded.duration, normal.duration * 1.8)
        self.assertGreater(
            normal.walk_phase(100.01),
            waded.walk_phase(100.01),
        )
        self.assertEqual(
            waded.position(100.0 + waded.duration + 0.001),
            (1.0, 0.0),
        )

    def test_retarget_defaults_and_invalid_scales_fall_back_to_normal(self) -> None:
        motion = _ActorMotion(0, 0, 100.0)
        motion.retarget(1, 0, 100.0)
        self.assertEqual(motion.walk_scale, 1.0)
        for bad_scale in (float("nan"), 0.25, "wade", True):
            with self.subTest(scale=bad_scale):
                other = _ActorMotion(0, 0, 100.0)
                other.retarget(1, 0, 100.0, walk_scale=bad_scale)
                self.assertEqual(other.walk_scale, 1.0)


class WadingCanvasTests(_QtTestCase):
    def test_walk_scale_uses_max_of_start_traversed_and_end(self) -> None:
        tiles = {
            (5, 5): _tile(2),  # wetland at the start cell
            (6, 5): _tile(0),
            (1, 0): _tile(3),  # stream traversed en route
            (0, 0): _tile(0),
            (4, 0): _tile(2),  # wetland at the destination
        }
        world = _FakeWorld([_actor("self")], tiles=tiles)
        canvas = GameCanvas(world)
        self.assertEqual(canvas._walk_scale_for_path((5, 5), (6, 5)), 1.8)
        self.assertEqual(canvas._walk_scale_for_path((0, 0), (2, 0)), 1.8)
        self.assertEqual(canvas._walk_scale_for_path((3, 0), (4, 0)), 1.8)
        self.assertEqual(canvas._walk_scale_for_path((6, 5), (6, 5)), 1.0)

    def test_sync_targets_uses_max_scale_for_unseen_multi_cell_move(self) -> None:
        tiles = {
            (0, 0): _tile(0),
            (1, 0): _tile(3),
            (2, 0): _tile(0),
            (3, 0): _tile(2),
        }
        human = _actor("self", x=0, y=0)
        world = _FakeWorld([human], tiles=tiles)
        canvas = GameCanvas(world)
        now = time.monotonic() + 1.0
        human.x, human.y = 3, 0
        canvas._sync_motion_targets(now)
        motion = canvas._motions["self"]
        self.assertEqual((motion.target_x, motion.target_y), (3.0, 0.0))
        self.assertEqual(motion.walk_scale, 1.8)
        normal = _ActorMotion(0, 0, now)
        normal.retarget(3, 0, now)
        self.assertGreater(motion.duration, normal.duration)
        self.assertAlmostEqual(motion.duration, normal.duration * 1.8)
        self.assertEqual(world.tile_reads, [(0, 0), (1, 0), (2, 0), (3, 0)])

    def test_sync_handles_idle_new_and_removed_actors(self) -> None:
        self_actor = _actor("self", x=0, y=0)
        world = _FakeWorld([self_actor])
        canvas = GameCanvas(world)
        now = time.monotonic()
        canvas._sync_motion_targets(now)
        self.assertEqual(canvas._motions["self"].duration, 0.0)
        self.assertEqual(canvas._motions["self"].walk_scale, 1.0)
        newcomer = _actor("new-ai", kind="ai", name="新角色", x=2, y=0)
        world.actors = (self_actor, newcomer)
        canvas._sync_motion_targets(now)
        new_motion = canvas._motions["new-ai"]
        self.assertEqual((new_motion.target_x, new_motion.target_y), (2.0, 0.0))
        self.assertEqual(new_motion.duration, 0.0)
        world.actors = (self_actor,)
        canvas._sync_motion_targets(now)
        self.assertNotIn("new-ai", canvas._motions)

    def test_human_and_ai_paths_use_their_own_motion_phases(self) -> None:
        self_actor = _actor("self", kind="human", x=0, y=0)
        other_human = _actor("human-2", kind="human", name="Alice", x=2, y=3)
        ai_actor = _actor("ai-1", kind="ai", name="DeepSeek", x=-2, y=3)
        world = _FakeWorld([self_actor, other_human, ai_actor])
        canvas = GameCanvas(world)
        canvas.resize(330, 210)
        fixed_now = 1000.0
        canvas._motions["self"].retarget(1, 0, fixed_now, walk_scale=1.8)
        canvas._motions["human-2"].retarget(2, 2, fixed_now - 0.2)
        canvas._motions["ai-1"].retarget(-2, 2, fixed_now - 0.1)
        self_actor.x, self_actor.y = 1, 0
        other_human.x, other_human.y = 2, 2
        ai_actor.x, ai_actor.y = -2, 2
        player_phases: list[float] = []
        ai_phases: list[float] = []

        def record_player(
            painter,
            cx,
            cy,
            *,
            walk_phase=0.0,
            walk_amount=0.0,
            walk_direction=(0.0, 0.0),
        ) -> None:
            player_phases.append(walk_phase)

        def record_ai(
            painter,
            cx,
            cy,
            *,
            walk_phase=0.0,
            walk_amount=0.0,
        ) -> None:
            ai_phases.append(walk_phase)

        canvas._draw_player = record_player
        canvas._draw_ai_token = record_ai
        with patch("adventure.ui.time.monotonic", return_value=fixed_now):
            snapshot = canvas.grab()
        canvas._motion_timer.stop()
        self.assertFalse(snapshot.isNull())
        expected = {
            actor_id: canvas._motions[actor_id].walk_phase(fixed_now)
            for actor_id in ("self", "human-2", "ai-1")
        }
        self.assertEqual(len(player_phases), 2)
        self.assertEqual(len(ai_phases), 1)
        self.assertAlmostEqual(player_phases[0], expected["human-2"])
        self.assertAlmostEqual(ai_phases[0], expected["ai-1"])
        self.assertAlmostEqual(player_phases[-1], expected["self"])
        self.assertNotAlmostEqual(expected["self"], expected["human-2"])
        self.assertNotAlmostEqual(expected["self"], expected["ai-1"])
        self.assertNotAlmostEqual(expected["human-2"], expected["ai-1"])


class _GatedConnection:
    """Wrap a real connection and hold move responses until the test releases them."""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.move_started = threading.Event()
        self.release_moves = threading.Event()
        self.move_calls = 0
        self.view_calls = 0

    def view(self, cols: int, rows: int):
        self.view_calls += 1
        return self.inner.view(cols, rows)

    def move(self, request_id: int, dx: int, dy: int, steps: int):
        self.move_calls += 1
        self.move_started.set()
        if not self.release_moves.wait(10.0):
            raise TimeoutError("test connection gate timed out")
        return self.inner.move(request_id, dx, dy, steps)


class AsyncSessionUiTests(unittest.TestCase):
    """Exercise the production background-worker/prediction path."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        apply_dark_theme(cls.app)

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.json"
        self.session_file = Path(self.temp.name) / "session.json"
        self.world = World.create("performance", self.save_path, name="异步 UI 测试世界")
        self.server = GameApiServer(self.world, self.session_file)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.remote = RemoteWorld(self.session_file)
        self.remote.join_as_human()
        self.remote.refresh_view(33, 20)
        self.connection = _GatedConnection(
            RemoteConnection(self.remote.connection_info())
        )
        self.worker = RemoteWorker(self.connection)
        self.session = ClientSession(
            self.remote,
            self.worker,
            max_predicted_steps=3,
        )
        self.window = MainWindow(self.remote, session=self.session)
        self.window.show()
        self.app.processEvents()
        self.canvas = self.window.canvas
        self.canvas.setFocus()
        self.app.processEvents()

    def tearDown(self) -> None:
        self.connection.release_moves.set()
        self.window.close()
        self.app.processEvents()
        self.remote.release_controller()

    def _server_actor(self):
        return self.world.require_actor(self.remote.actor_id)

    def _wait_until(self, predicate, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            QTest.qWait(20)
        return predicate()

    def test_prediction_is_nonblocking_bounded_and_corrected(self) -> None:
        QTest.keyPress(self.canvas, Qt.Key.Key_Right)
        self.assertTrue(
            self._wait_until(self.connection.move_started.is_set),
            "the worker never started the first move",
        )
        self.assertTrue(
            self._wait_until(lambda: self.session.pending_count == 3),
            "the client did not reach its prediction window",
        )
        # The server response is still gated, but the UI already walked three
        # predicted cells and kept processing timers/paint events.
        self.assertEqual(self._server_actor().x, 0)
        self.assertEqual((self.remote.self_actor.x, self.session.pending_count), (3, 3))
        self.assertEqual(self.connection.move_calls, 1)
        QTest.qWait(300)
        self.assertEqual((self.remote.self_actor.x, self.session.pending_count), (3, 3))
        self.assertEqual(self._server_actor().x, 0)
        self.assertEqual(self.connection.move_calls, 1)

        # Release the key first; the three queued steps must still reach the
        # server, and no extra commands may be created by the hold timer.
        QTest.keyRelease(self.canvas, Qt.Key.Key_Right)
        self.connection.release_moves.set()
        self.assertTrue(
            self._wait_until(lambda: self._server_actor().x == 3),
            "queued predicted moves did not reach the server",
        )
        self.assertTrue(
            self._wait_until(lambda: self.session.pending_count == 0),
            "server acknowledgements did not reconcile the prediction queue",
        )
        QTest.qWait(100)
        self.assertEqual(self.connection.move_calls, 3)
        self.assertEqual(self.remote.self_actor.x, 3)
        self.assertEqual(self.session.status, None)
        self.assertIsNone(self.window._last_session_status)


class InputHandlingTests(_QtTestCase):
    """Keyboard control behavior for arrow keys and WASD."""

    def setUp(self) -> None:
        self.actor = _actor("self", x=0, y=0)
        self.world = _FakeWorld([self.actor])
        self.canvas = GameCanvas(self.world)
        self.canvas.resize(330, 210)

    def tearDown(self) -> None:
        self.canvas._move_repeat_timer.stop()
        self.canvas._motion_timer.stop()
        self.canvas.close()

    def _send(
        self,
        event_type: QEvent.Type,
        key: Qt.Key,
        *,
        autorepeat: bool = False,
    ) -> None:
        QApplication.sendEvent(
            self.canvas,
            QKeyEvent(
                event_type,
                key,
                Qt.KeyboardModifier.NoModifier,
                "",
                autorepeat,
                1,
            ),
        )

    def test_autorepeat_does_not_flood_commands(self) -> None:
        self._send(QEvent.Type.KeyPress, Qt.Key.Key_Right)
        self.assertEqual(len(self.world.commands), 1)
        self.assertEqual(self.actor.x, 1)
        for _ in range(10):
            self._send(
                QEvent.Type.KeyPress,
                Qt.Key.Key_Right,
                autorepeat=True,
            )
        self.assertEqual(len(self.world.commands), 1)
        self.assertEqual(self.actor.x, 1)
        self.assertTrue(self.canvas._move_repeat_timer.isActive())

        self._send(QEvent.Type.KeyRelease, Qt.Key.Key_Right)
        self.assertFalse(self.canvas._move_repeat_timer.isActive())
        self.assertFalse(self.canvas._held_move_keys)

    def test_arrow_and_wasd_keys_combine_into_diagonal(self) -> None:
        self._send(QEvent.Type.KeyPress, Qt.Key.Key_Left)
        self._send(QEvent.Type.KeyPress, Qt.Key.Key_W)
        self.assertEqual(self.canvas._held_direction(), (-1, -1))
        directions = [
            (command.get("dx"), command.get("dy"))
            for command in self.world.commands
        ]
        self.assertIn((-1, -1), directions)
        self.assertEqual((self.actor.x, self.actor.y), (-2, -1))
        self._send(QEvent.Type.KeyRelease, Qt.Key.Key_Left)
        self._send(QEvent.Type.KeyRelease, Qt.Key.Key_W)
        self.assertFalse(self.canvas._move_repeat_timer.isActive())

    def test_held_key_repeats_after_the_visual_step(self) -> None:
        self._send(QEvent.Type.KeyPress, Qt.Key.Key_Right)
        motion = self.canvas._motions["self"]
        self.assertGreater(motion.duration, 0.0)
        self.assertTrue(self.canvas._move_repeat_timer.isActive())
        interval = self.canvas._move_repeat_timer.interval()
        self.assertGreaterEqual(interval, int(motion.duration * 500))
        self.assertLessEqual(interval, int(motion.duration * 1000) + 1)

        QTest.qWait(240)
        self.assertGreaterEqual(len(self.world.commands), 2)
        self._send(QEvent.Type.KeyRelease, Qt.Key.Key_Right)
        count = len(self.world.commands)
        QTest.qWait(280)
        self.assertEqual(len(self.world.commands), count)
        self.assertFalse(self.canvas._move_repeat_timer.isActive())


def _survival_body(
    *,
    hydration: float = 72.0,
    nutrition: float = 48.5,
    temperature: float = 36.5,
    energy: float = 83.0,
    morale: float = 61.0,
    conditions=(),
    symptoms=(),
):
    return SimpleNamespace(
        needs={
            "hydration": hydration,
            "nutrition": nutrition,
            "bodyTemperatureC": temperature,
            "energy": energy,
            "morale": morale,
        },
        conditions=tuple(conditions),
        symptoms=tuple(symptoms),
    )


class _SurvivalWorld(_FakeWorld):
    """Fake world with public body/campfire/rest state and scripted commands."""

    def __init__(
        self,
        actors,
        *,
        body=None,
        campfires=(),
        resting: bool = False,
        allow_rest: bool = True,
        sleeping: bool = False,
        sleep_quality: float | None = None,
        sleep_elapsed: float = 0.0,
        sleep_can_wake: bool = False,
        allow_sleep: bool = True,
        inventory=None,
        use_result=None,
    ) -> None:
        super().__init__(actors)
        self.body = body
        self.campfires = tuple(campfires)
        self.campfire_count = len(self.campfires)
        self.resting = resting
        self.allow_rest = allow_rest
        self.sleeping = sleeping
        self.sleep_quality = sleep_quality
        self.sleep_elapsed = sleep_elapsed
        self.sleep_can_wake = sleep_can_wake
        self.allow_sleep = allow_sleep
        self.inventory = inventory if inventory is not None else empty_inventory()
        self.use_result = use_result

    def command(self, command: dict) -> dict:
        action = command.get("action")
        if action == "sleep":
            self.commands.append(dict(command))
            requested = command.get("sleeping") is True
            if requested and not self.allow_sleep:
                # Same shape a future server rejection could use; the UI must
                # still show a readable refusal and stay awake.
                return {
                    "actorId": self.actor_id,
                    "action": "sleep",
                    "result": {"sleeping": False, "reason": "downed"},
                }
            if requested:
                self.sleeping = True
                self.resting = False
                self.sleep_quality = (
                    0.8 if self.sleep_quality is None else self.sleep_quality
                )
                self.sleep_elapsed = 0.0
                self.sleep_can_wake = False
                result: dict = {
                    "sleeping": True,
                    "sleepElapsed": 0.0,
                    "sleepCanWake": False,
                    "sleepQuality": self.sleep_quality,
                }
            else:
                if self.sleeping and not self.sleep_can_wake:
                    # The real server rejects an early wake with WorldError and
                    # leaves the actor asleep.
                    raise WorldError(
                        "睡眠至少需要 4.0 游戏小时，还差 2.0 游戏小时"
                    )
                self.sleeping = False
                self.sleep_quality = None
                self.sleep_elapsed = 0.0
                self.sleep_can_wake = False
                result = {
                    "sleeping": False,
                    "sleepElapsed": 0.0,
                    "sleepCanWake": False,
                }
            return {"actorId": self.actor_id, "action": "sleep", "result": result}
        if action == "use_item":
            self.commands.append(dict(command))
            result = (
                dict(self.use_result)
                if isinstance(self.use_result, dict)
                else {"used": True, "item": "flower_cluster"}
            )
            return {
                "actorId": self.actor_id,
                "action": "use_item",
                "result": result,
            }
        if action == "rest":
            self.commands.append(dict(command))
            requested = command.get("resting") is True
            if requested and not self.allow_rest:
                return {
                    "actorId": self.actor_id,
                    "action": "rest",
                    "result": {
                        "resting": False,
                        "reason": "campfire_required",
                    },
                }
            self.resting = requested
            return {
                "actorId": self.actor_id,
                "action": "rest",
                "result": {"resting": requested},
            }
        return super().command(command)


class SurvivalUiTests(_QtTestCase):
    """Wave-3 client UI: hands, F/R/H, body strip and campfire drawing."""

    def setUp(self) -> None:
        self.actor = _actor("self", kind="human", name="我", x=0, y=0)
        self.body = _survival_body(
            conditions=(
                SimpleNamespace(key="flu", name="流感", phase="symptomatic"),
            ),
            symptoms=("发热", "咳嗽"),
        )
        self.world = _SurvivalWorld(
            [self.actor], body=self.body, allow_rest=False
        )
        self.world.fetch_map = lambda: _map_state()
        self.window = MainWindow(self.world)
        self.window.show()
        self.app.processEvents()
        self.canvas = self.window.canvas
        self.canvas.setFocus()
        self.app.processEvents()

    def tearDown(self) -> None:
        if self.window.map_window is not None:
            self.window.map_window.close()
        self.window.close()
        self.app.processEvents()

    def _send_key(
        self,
        key: Qt.Key,
        modifiers=Qt.KeyboardModifier.NoModifier,
        *,
        autorepeat: bool = False,
    ) -> None:
        QApplication.sendEvent(
            self.canvas,
            QKeyEvent(
                QEvent.Type.KeyPress,
                key,
                modifiers,
                "",
                autorepeat,
                1,
            ),
        )

    def _commands(self, action: str) -> list[dict]:
        return [
            command
            for command in self.world.commands
            if command.get("action") == action
        ]

    def test_topbar_buttons_removed_while_m_and_c_shortcuts_work(self) -> None:
        texts = {button.text() for button in self.window.findChildren(QPushButton)}
        self.assertNotIn("地图 M", texts)
        self.assertNotIn("区块边界", texts)
        self.assertFalse(hasattr(self.window, "map_button"))
        self.assertFalse(hasattr(self.window, "chunk_button"))

        self.assertIsNone(self.window.map_window)
        QTest.keyClick(self.canvas, Qt.Key.Key_M)
        self.app.processEvents()
        map_window = self.window.map_window
        self.assertIsNotNone(map_window)
        assert map_window is not None
        self.assertTrue(map_window.isVisible())
        map_window.close()
        self.app.processEvents()
        self.assertIsNone(self.window.map_window)

        self.assertFalse(self.canvas.show_chunk_borders)
        QTest.keyClick(self.canvas, Qt.Key.Key_C)
        self.app.processEvents()
        self.assertTrue(self.canvas.show_chunk_borders)
        QTest.keyClick(self.canvas, Qt.Key.Key_C)
        self.app.processEvents()
        self.assertFalse(self.canvas.show_chunk_borders)
        self.assertEqual(self.world.commands, [])

    def test_number_and_ctrl_number_select_hand_slots_locally(self) -> None:
        revision = self.world.revision
        self.assertEqual(self.window.selected_hand_slots, {"right": 0, "left": 0})
        self.assertEqual(self.window.right_hand.selected_index, 0)
        self.assertEqual(self.window.left_hand.selected_index, 0)

        QTest.keyClick(self.canvas, Qt.Key.Key_2)
        self.app.processEvents()
        self.assertEqual(self.window.selected_hand_slots, {"right": 1, "left": 0})
        self.assertEqual(self.window.right_hand.selected_index, 1)
        self.assertEqual(self.window.left_hand.selected_index, 0)
        self.assertIn("右手第 2 格", self.window.hint_label.text())

        QTest.keyClick(self.canvas, Qt.Key.Key_3, Qt.KeyboardModifier.ControlModifier)
        self.app.processEvents()
        self.assertEqual(self.window.selected_hand_slots, {"right": 1, "left": 2})
        self.assertEqual(self.window.left_hand.selected_index, 2)
        self.assertEqual(self.window.right_hand.selected_index, 1)
        self.assertIn("左手第 3 格", self.window.hint_label.text())
        self.assertIn("Ctrl+3", self.window.hint_label.text())

        # Keys beyond the three-slot hands and wrong modifier chords are inert.
        QTest.keyClick(self.canvas, Qt.Key.Key_4)
        QTest.keyClick(self.canvas, Qt.Key.Key_1, Qt.KeyboardModifier.ShiftModifier)
        QTest.keyClick(self.canvas, Qt.Key.Key_2, Qt.KeyboardModifier.AltModifier)
        self.app.processEvents()
        self.assertEqual(self.window.selected_hand_slots, {"right": 1, "left": 2})
        self.assertEqual(self.world.revision, revision)
        self.assertEqual(self.world.commands, [])

    def test_f_and_ctrl_f_use_the_selected_hand_slot(self) -> None:
        QTest.keyClick(self.canvas, Qt.Key.Key_3)
        QTest.keyClick(self.canvas, Qt.Key.Key_F)
        self.app.processEvents()
        self.assertEqual(
            self._commands("use_item")[-1],
            {"action": "use_item", "hand": "right", "slot": 2},
        )
        self.assertIn("使用了", self.window.hint_label.text())

        QTest.keyClick(self.canvas, Qt.Key.Key_2, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClick(self.canvas, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        self.app.processEvents()
        self.assertEqual(
            self._commands("use_item")[-1],
            {"action": "use_item", "hand": "left", "slot": 1},
        )
        self.assertEqual(len(self._commands("use_item")), 2)

        # Wrong modifier chords and OS auto-repeat must not use anything.
        QTest.keyClick(self.canvas, Qt.Key.Key_F, Qt.KeyboardModifier.ShiftModifier)
        QTest.keyClick(
            self.canvas,
            Qt.Key.Key_F,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
        )
        self._send_key(Qt.Key.Key_F, autorepeat=True)
        self._send_key(
            Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier, autorepeat=True
        )
        self.assertEqual(len(self._commands("use_item")), 2)

    def test_r_toggles_rest_with_clear_rejection_feedback(self) -> None:
        self.assertFalse(self.world.resting)
        QTest.keyClick(self.canvas, Qt.Key.Key_R)
        self.app.processEvents()
        self.assertEqual(
            self._commands("rest")[-1], {"action": "rest", "resting": True}
        )
        self.assertIn("无法休息", self.window.hint_label.text())
        self.assertIn("篝火", self.window.hint_label.text())
        self.assertFalse(self.world.resting)
        self.assertTrue(self.window.body_panel.rest_label.isHidden())

        self.world.allow_rest = True
        QTest.keyClick(self.canvas, Qt.Key.Key_R)
        self.app.processEvents()
        self.assertEqual(
            self._commands("rest")[-1], {"action": "rest", "resting": True}
        )
        self.assertTrue(self.world.resting)
        self.assertIn("开始", self.window.hint_label.text())
        self.assertFalse(self.window.body_panel.rest_label.isHidden())
        self.assertEqual(self.window.body_panel.rest_label.text(), "休息中")

        QTest.keyClick(self.canvas, Qt.Key.Key_R)
        self.app.processEvents()
        self.assertEqual(
            self._commands("rest")[-1], {"action": "rest", "resting": False}
        )
        self.assertFalse(self.world.resting)
        self.assertIn("已停止休息", self.window.hint_label.text())
        self.assertTrue(self.window.body_panel.rest_label.isHidden())

        count = len(self._commands("rest"))
        QTest.keyClick(self.canvas, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier)
        self._send_key(Qt.Key.Key_R, autorepeat=True)
        self.assertEqual(len(self._commands("rest")), count)

    def test_ctrl_r_toggles_sleep_and_reports_quality(self) -> None:
        self.world.sleep_quality = 0.8
        self.assertFalse(self.world.sleeping)
        QTest.keyClick(
            self.canvas, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier
        )
        self.app.processEvents()
        self.assertEqual(
            self._commands("sleep")[-1], {"action": "sleep", "sleeping": True}
        )
        self.assertTrue(self.world.sleeping)
        self.assertFalse(self.world.resting)
        self.assertIn("开始睡眠", self.window.hint_label.text())
        self.assertIn("至少 4.0 游戏小时", self.window.hint_label.text())
        self.assertIn("质量 好", self.window.hint_label.text())
        self.assertEqual(
            self.window.body_panel.symptom_label.text(),
            "睡眠中 · 质量 好 · 已睡 0.0/4.0 游戏小时 · 症状：发热、咳嗽",
        )
        self.assertTrue(self.window.body_panel.rest_label.isHidden())

        # An early Ctrl+R still sends sleep:false, but the server refuses and
        # keeps the actor asleep.  The UI must not optimistically wake or show
        # the misleading "无法睡眠" message.
        QTest.keyClick(
            self.canvas, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier
        )
        self.app.processEvents()
        self.assertEqual(
            self._commands("sleep")[-1], {"action": "sleep", "sleeping": False}
        )
        self.assertTrue(self.world.sleeping)
        self.assertAlmostEqual(self.world.sleep_quality, 0.8)
        self.assertIn("还不能醒来：", self.window.hint_label.text())
        self.assertIn("睡眠至少需要 4.0 游戏小时", self.window.hint_label.text())
        self.assertNotIn("无法睡眠", self.window.hint_label.text())
        self.assertEqual(
            self.window.body_panel.symptom_label.text(),
            "睡眠中 · 质量 好 · 已睡 0.0/4.0 游戏小时 · 症状：发热、咳嗽",
        )

        # Progress refreshes from the world snapshot without another command.
        self.world.sleep_elapsed = 1.2
        self.window._refresh_body_panel()
        self.assertEqual(
            self.window.body_panel.symptom_label.text(),
            "睡眠中 · 质量 好 · 已睡 1.2/4.0 游戏小时 · 症状：发热、咳嗽",
        )
        self.world.sleep_elapsed = 4.0
        self.world.sleep_can_wake = True
        self.window._refresh_body_panel()
        self.assertEqual(
            self.window.body_panel.symptom_label.text(),
            "睡眠中 · 质量 好 · 已睡满，可按 Ctrl+R 醒来 · 症状：发热、咳嗽",
        )

        # After the minimum the same Ctrl+R wakes successfully.
        QTest.keyClick(
            self.canvas, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier
        )
        self.app.processEvents()
        self.assertEqual(
            self._commands("sleep")[-1], {"action": "sleep", "sleeping": False}
        )
        self.assertFalse(self.world.sleeping)
        self.assertIsNone(self.world.sleep_quality)
        self.assertEqual(self.world.sleep_elapsed, 0.0)
        self.assertFalse(self.world.sleep_can_wake)
        self.assertIn("已醒来", self.window.hint_label.text())
        self.assertEqual(
            self.window.body_panel.symptom_label.text(), "症状：发热、咳嗽"
        )

        # Auto-repeat and non-exact modifier chords must not toggle sleep.
        count = len(self._commands("sleep"))
        self._send_key(
            Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier, autorepeat=True
        )
        self._send_key(
            Qt.Key.Key_R,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
        )
        self._send_key(
            Qt.Key.Key_R,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier,
        )
        self._send_key(Qt.Key.Key_R, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(len(self._commands("sleep")), count)

    def test_sleep_refusal_is_readable_and_keeps_awake_state(self) -> None:
        self.world.allow_sleep = False
        QTest.keyClick(
            self.canvas, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier
        )
        self.app.processEvents()
        self.assertEqual(
            self._commands("sleep")[-1], {"action": "sleep", "sleeping": True}
        )
        self.assertFalse(self.world.sleeping)
        self.assertIn("无法睡眠", self.window.hint_label.text())
        self.assertNotIn("睡眠中", self.window.body_panel.symptom_label.text())
        self.assertEqual(
            self.window.body_panel.symptom_label.text(), "症状：发热、咳嗽"
        )

    def test_sleep_quality_label_bands(self) -> None:
        for quality, label in (
            (1.0, "好"),
            (0.75, "好"),
            (0.7499, "一般"),
            (0.45, "一般"),
            (0.4499, "差"),
            (0.0, "差"),
        ):
            self.assertEqual(_sleep_quality_label(quality), label)
            self.window.body_panel.set_body(
                self.body,
                False,
                True,
                quality,
                sleep_elapsed=1.2,
                sleep_can_wake=False,
            )
            self.assertTrue(
                self.window.body_panel.symptom_label.text().startswith(
                    f"睡眠中 · 质量 {label}"
                )
            )
            self.assertIn(
                "已睡 1.2/4.0 游戏小时",
                self.window.body_panel.symptom_label.text(),
            )
        for invalid in (None, "good", True, float("nan"), float("inf")):
            self.assertIsNone(_sleep_quality_label(invalid))
        panel = self.window.body_panel
        panel.set_body(
            self.body,
            False,
            True,
            None,
            sleep_elapsed=1.2,
            sleep_can_wake=False,
        )
        self.assertEqual(
            panel.symptom_label.text(),
            "睡眠中 · 已睡 1.2/4.0 游戏小时 · 症状：发热、咳嗽",
        )
        self.assertEqual(len(panel._need_value_labels), 5)
        self.assertEqual(
            list(panel._need_value_labels),
            ["hydration", "nutrition", "bodyTemperatureC", "energy", "morale"],
        )

    def test_closed_symptom_line_mentions_sleep_and_rest_is_distinct(self) -> None:
        panel = self.window.body_panel
        self.assertFalse(panel.is_expanded())
        self.world.body = _survival_body()
        self.world.sleeping = True
        self.world.sleep_quality = 0.9
        self.world.sleep_elapsed = 1.2
        self.world.sleep_can_wake = False
        self.window._refresh_hud()
        self.app.processEvents()
        self.assertTrue(panel.details_widget.isHidden())
        self.assertTrue(panel.title_label.isHidden())
        self.assertEqual(
            panel.symptom_label.text(),
            "睡眠中 · 质量 好 · 已睡 1.2/4.0 游戏小时",
        )
        self.assertTrue(panel.rest_label.isHidden())

        QTest.keyClick(self.canvas, Qt.Key.Key_H)
        self.app.processEvents()
        self.assertTrue(panel.is_expanded())
        self.assertEqual(
            panel.symptom_label.text(),
            "睡眠中 · 质量 好 · 已睡 1.2/4.0 游戏小时",
        )
        self.assertEqual(
            list(panel._need_value_labels),
            ["hydration", "nutrition", "bodyTemperatureC", "energy", "morale"],
        )
        # The sleep state is shown on the compact strip; it is not a new need.
        for label in panel._need_name_labels.values():
            self.assertNotIn("睡眠", label.text())

        self.world.sleep_quality = 0.5
        self.window._refresh_body_panel()
        self.assertEqual(
            panel.symptom_label.text(),
            "睡眠中 · 质量 一般 · 已睡 1.2/4.0 游戏小时",
        )
        self.world.sleep_quality = 0.1
        self.window._refresh_body_panel()
        self.assertEqual(
            panel.symptom_label.text(),
            "睡眠中 · 质量 差 · 已睡 1.2/4.0 游戏小时",
        )

        # Server sleepCanWake is authoritative when present: elapsed alone
        # does not override an explicit False.
        self.world.sleep_elapsed = 4.0
        self.world.sleep_can_wake = True
        self.window._refresh_body_panel()
        self.assertEqual(
            panel.symptom_label.text(),
            "睡眠中 · 质量 差 · 已睡满，可按 Ctrl+R 醒来",
        )
        self.world.sleep_can_wake = False
        self.window._refresh_body_panel()
        self.assertEqual(
            panel.symptom_label.text(),
            "睡眠中 · 质量 差 · 已睡 4.0/4.0 游戏小时",
        )
        # Legacy/watcher states without a boolean fall back to elapsed >= 4h.
        self.world.sleep_can_wake = None
        self.window._refresh_body_panel()
        self.assertEqual(
            panel.symptom_label.text(),
            "睡眠中 · 质量 差 · 已睡满，可按 Ctrl+R 醒来",
        )
        self.world.sleep_elapsed = 2.0
        self.window._refresh_body_panel()
        self.assertEqual(
            panel.symptom_label.text(),
            "睡眠中 · 质量 差 · 已睡 2.0/4.0 游戏小时",
        )

        # Waking and resting again uses the pre-existing resting chip only.
        self.world.sleeping = False
        self.world.sleep_quality = None
        self.world.sleep_elapsed = 0.0
        self.world.sleep_can_wake = False
        self.world.resting = True
        self.window._refresh_hud()
        self.app.processEvents()
        self.assertEqual(panel.symptom_label.text(), "状态尚可")
        self.assertFalse(panel.rest_label.isHidden())
        self.assertEqual(panel.rest_label.text(), "休息中")

    def test_h_toggles_details_and_symptom_strip_never_shows_hidden_health(
        self,
    ) -> None:
        panel = self.window.body_panel
        self.assertIs(panel.parentWidget(), self.canvas)
        self.assertFalse(panel.is_expanded())
        self.assertTrue(panel.details_widget.isHidden())
        self.assertTrue(panel.title_label.isHidden())
        self.assertEqual(panel.symptom_label.text(), "症状：发热、咳嗽")
        self.assertTrue(panel.rest_label.isHidden())
        self.assertEqual(
            [
                panel._need_name_labels[key].text()
                for key in (
                    "hydration",
                    "nutrition",
                    "bodyTemperatureC",
                    "energy",
                    "morale",
                )
            ],
            ["水分", "饱食", "体温 °C", "精力", "精神"],
        )
        # Values exist but are hidden while the panel is collapsed.
        self.assertEqual(panel._need_value_labels["hydration"].text(), "72.0")
        self.assertFalse(panel._need_value_labels["hydration"].isVisible())

        QTest.keyClick(self.canvas, Qt.Key.Key_H)
        self.app.processEvents()
        self.assertTrue(panel.is_expanded())
        self.assertTrue(panel.details_widget.isVisible())
        self.assertTrue(panel.title_label.isVisible())
        self.assertEqual(panel._need_value_labels["hydration"].text(), "72.0")
        self.assertEqual(panel._need_value_labels["nutrition"].text(), "48.5")
        self.assertEqual(panel._need_value_labels["bodyTemperatureC"].text(), "36.5")
        self.assertEqual(panel._need_value_labels["energy"].text(), "83.0")
        self.assertEqual(panel._need_value_labels["morale"].text(), "61.0")
        self.assertEqual(panel.condition_label.text(), "疾病：流感 · 症状期")
        self.assertEqual(panel.symptom_label.text(), "症状：发热、咳嗽")
        all_text = " ".join(label.text() for label in panel.findChildren(QLabel))
        self.assertNotIn("健康", all_text)
        self.assertNotIn("health", all_text.lower())
        self.assertNotIn("生命", all_text)

        # Esc keeps its existing meaning (chat/map) and does not close the body
        # panel; H auto-repeat must not toggle it either.
        QTest.keyClick(self.canvas, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertTrue(panel.is_expanded())
        self._send_key(Qt.Key.Key_H, autorepeat=True)
        self.assertTrue(panel.is_expanded())
        QTest.keyClick(self.canvas, Qt.Key.Key_H)
        self.app.processEvents()
        self.assertFalse(panel.is_expanded())
        self.assertTrue(panel.details_widget.isHidden())

    def test_closed_panel_neutral_strip_and_missing_body_are_safe(self) -> None:
        self.world.body = _survival_body(conditions=(), symptoms=())
        self.window._refresh_hud()
        self.app.processEvents()
        self.assertEqual(self.window.body_panel.symptom_label.text(), "状态尚可")
        self.assertTrue(self.window.body_panel.details_widget.isHidden())
        self.assertTrue(self.window.body_panel.title_label.isHidden())

        self.world.body = None
        self.window._refresh_hud()
        self.app.processEvents()
        self.assertEqual(self.window.body_panel.symptom_label.text(), "状态尚可")
        self.assertEqual(
            self.window.body_panel._need_value_labels["hydration"].text(), "—"
        )

    def test_world_without_survival_attributes_defaults_safely(self) -> None:
        actor = _actor("self", x=0, y=0)
        world = _FakeWorld([actor])
        del world.body
        del world.campfires
        del world.resting
        window = MainWindow(world)
        window.show()
        self.app.processEvents()
        self.assertEqual(window.body_panel.symptom_label.text(), "状态尚可")
        self.assertFalse(window.body_panel.is_expanded())
        QTest.keyClick(window.canvas, Qt.Key.Key_R)
        self.app.processEvents()
        self.assertEqual(
            world.commands[-1], {"action": "rest", "resting": True}
        )
        # Worlds that never exposed sleeping state still default to awake and
        # handle Ctrl+R without AttributeError.
        QTest.keyClick(
            window.canvas, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier
        )
        self.app.processEvents()
        self.assertEqual(
            world.commands[-1], {"action": "sleep", "sleeping": True}
        )
        self.assertFalse(window.canvas.grab().isNull())
        window.close()
        self.app.processEvents()

    def test_chat_focus_is_never_hijacked_by_survival_keys(self) -> None:
        QTest.keyClick(self.canvas, Qt.Key.Key_Return)
        self.app.processEvents()
        self.assertTrue(self.window._chat_active)
        chat = self.window.chat_input
        self.assertIs(self.app.focusWidget(), chat)

        QTest.keyClicks(chat, "frh123")
        self.assertEqual(chat.text(), "frh123")
        QTest.keyClick(chat, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClick(chat, Qt.Key.Key_1, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClick(chat, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier)
        self.app.processEvents()
        self.assertEqual(self._commands("use_item"), [])
        self.assertEqual(self._commands("rest"), [])
        self.assertEqual(self._commands("sleep"), [])
        self.assertEqual(chat.text(), "frh123")
        self.assertEqual(self.window.selected_hand_slots, {"right": 0, "left": 0})
        self.assertFalse(self.window.body_panel.is_expanded())
        self.assertFalse(self.world.sleeping)
        self.assertTrue(self.window._chat_active)

        QTest.keyClick(chat, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertFalse(self.window._chat_active)
        QTest.keyClick(self.canvas, Qt.Key.Key_H)
        self.app.processEvents()
        self.assertTrue(self.window.body_panel.is_expanded())

        # Once chat releases the keyboard, Ctrl+R works again on the canvas.
        QTest.keyClick(self.canvas, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier)
        self.app.processEvents()
        self.assertEqual(
            self._commands("sleep")[-1], {"action": "sleep", "sleeping": True}
        )
        self.assertTrue(self.world.sleeping)

    def test_map_dialog_blocks_new_survival_handlers(self) -> None:
        QTest.keyClick(self.canvas, Qt.Key.Key_M)
        self.app.processEvents()
        map_window = self.window.map_window
        self.assertIsNotNone(map_window)
        assert map_window is not None

        self.window._use_hand("right")
        self.window._toggle_rest()
        self.window._toggle_sleep()
        self.window._toggle_body_panel()
        QTest.keyClick(map_window, Qt.Key.Key_F)
        QTest.keyClick(map_window, Qt.Key.Key_R)
        QTest.keyClick(map_window, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClick(map_window, Qt.Key.Key_H)
        self.app.processEvents()
        self.assertEqual(self.world.commands, [])
        self.assertFalse(self.window._body_panel_open)
        self.assertFalse(self.window.body_panel.is_expanded())
        self.assertEqual(self._commands("sleep"), [])
        map_window.close()
        self.app.processEvents()

    def test_campfires_draw_above_terrain_and_below_actors(self) -> None:
        self.world.campfires = (
            SimpleNamespace(
                campfire_id="campfire:1",
                x=1,
                y=0,
                expires_at=time.time() + 600.0,
            ),
        )
        self.world.campfire_count = 1
        self.canvas.update()
        with_fire = self.canvas.grab().toImage()
        calls: list[str] = []
        for name in (
            "_draw_structures",
            "_draw_ground_creatures",
            "_draw_campfires",
            "_draw_player",
        ):
            original = getattr(self.canvas, name)

            def wrapper(*args, _name=name, _original=original, **kwargs):
                calls.append(_name)
                return _original(*args, **kwargs)

            setattr(self.canvas, name, wrapper)
        self.canvas.grab()
        self.assertEqual(calls.count("_draw_campfires"), 1)
        self.assertLess(
            calls.index("_draw_structures"), calls.index("_draw_campfires")
        )
        self.assertLess(
            calls.index("_draw_ground_creatures"),
            calls.index("_draw_campfires"),
        )
        self.assertLess(
            calls.index("_draw_campfires"), calls.index("_draw_player")
        )
        self.assertGreater(_warm_pixel_count(with_fire), 20)
        fire_cell = _cell_crop(with_fire, self.canvas, 1, 0)

        self.world.campfires = ()
        self.world.campfire_count = 0
        without_fire = self.canvas.grab().toImage()
        self.assertNotEqual(fire_cell, _cell_crop(without_fire, self.canvas, 1, 0))
        self.assertGreater(
            _warm_pixel_count(with_fire), _warm_pixel_count(without_fire) + 20
        )


def _map_actor(
    actor_id: str,
    *,
    kind: str = "human",
    name: str | None = None,
    x: int = 0,
    y: int = 0,
) -> dict:
    return {
        "actorId": actor_id,
        "kind": kind,
        "name": name or actor_id,
        "x": x,
        "y": y,
        "steps": 0,
    }


def _map_state(
    *,
    x: int = 5,
    y: int = 4,
    width: int = 161,
    height: int = 101,
    revision: int = 42,
    actors=None,
    entities=(),
    creatures=(),
    structures=(),
    chat=(),
    solar=None,
) -> dict:
    x0 = x - width // 2
    y0 = y - height // 2
    tiles = [[0] * width for _ in range(height)]

    def put(dx: int, dy: int, code: int) -> None:
        col = x + dx - x0
        row = y + dy - y0
        if 0 <= col < width and 0 <= row < height:
            tiles[row][col] = code

    put(-2, 0, _tile(1, 0))
    put(-1, 0, _tile(2, 0))
    put(0, -1, _tile(3, 0))
    put(1, 0, _tile(4, 0))
    put(2, 0, _tile(5, 0))
    put(0, 1, _tile(0, 3))
    if actors is None:
        actors = [_map_actor("self", name="地图玩家", x=x, y=y)]
    self_actor = next(actor for actor in actors if actor["actorId"] == "self")
    state = {
        "worldId": "map-world",
        "worldName": "地图测试世界",
        "generator": "terrain-v2",
        "seed": "map-test-seed",
        "revision": revision,
        "generatedChunks": 9,
        "lastViewGenerated": 2,
        "selfActorId": "self",
        "self": self_actor,
        "actors": list(actors),
        "entities": list(entities),
        "creatures": list(creatures),
        "structures": list(structures),
        "chat": list(chat),
        "view": {
            "x0": x0,
            "y0": y0,
            "width": width,
            "height": height,
            "tiles": tiles,
        },
        "savePath": "world.json",
        "updatedAt": "2026-12-22T00:00:00+00:00",
    }
    if solar is not None:
        state["solar"] = solar
    return state


def _chat_payload(
    message_id=1,
    *,
    at: float = 1700000000.0,
    actor_id: str = "ai-1",
    name: str = "DeepSeek",
    kind: str = "ai",
    text: str = "你好",
    x: int = 1,
    y: int = 2,
) -> dict:
    return {
        "id": message_id,
        "at": at,
        "actorId": actor_id,
        "name": name,
        "kind": kind,
        "text": text,
        "x": x,
        "y": y,
    }


def _ecology_summary(**overrides) -> dict:
    summary = {
        "version": ECOLOGY_VERSION,
        "knownLocalRegions": 7,
        "macroRegions": 2,
        "activeLocalRegions": 3,
        "inactiveLocalRegions": 4,
        "offlinePendingRegions": 2,
        "interestRecords": 5,
        "interestSequence": 8,
        "interestEvictions": 2,
        "offlineCatchups": 1,
        "offlineAgentSteps": 4,
        "offlineBirths": 2,
        "offlineDeaths": 3,
        "offlinePredationKills": 1,
        "predatorMigrations": 1,
        "migrationCooldowns": 1,
    }
    summary.update(overrides)
    return summary


class _ChatFakeWorld(_FakeWorld):
    """Fake direct RemoteWorld that records and publishes ``say`` messages."""

    def __init__(self, actors, *, tiles=None, chat=()) -> None:
        super().__init__(actors, tiles=tiles)
        self.chat = tuple(chat)
        self.chat_count = len(self.chat)
        self.next_chat_id = 1000
        self.chat_error: BaseException | None = None
        self.speech_text: str | None = None

    def speech_for(self, actor_id: str) -> str | None:
        if actor_id == self.actor_id:
            return self.speech_text
        return None

    def command(self, command: dict) -> dict:
        if command.get("action") != "say":
            return super().command(command)
        self.commands.append(dict(command))
        if self.chat_error is not None:
            raise self.chat_error
        text = str(command.get("text", ""))
        actor = self.self_actor
        self.speech_text = text
        self.next_chat_id += 1
        self.chat = self.chat + (
            ChatMessage(
                id=self.next_chat_id,
                at=time.time(),
                actor_id=self.actor_id,
                name=actor.name,
                kind=actor.kind,
                text=text,
                x=actor.x,
                y=actor.y,
            ),
        )
        self.chat_count = len(self.chat)
        self.revision += 1
        return {"actorId": self.actor_id, "action": "say", "text": text, "revision": self.revision}


class _FakeSession:
    """Minimal ClientSession stand-in for MainWindow's session path."""

    def __init__(self) -> None:
        self.on_blocked = None
        self.on_command_result = None
        self.status: str | None = None
        self.view_size_calls: list[tuple[int, int]] = []
        self.request_view_calls = 0
        self.pump_calls = 0
        self.pump_changed = False
        self.commands: list[dict] = []
        self.started = False
        self.stopped = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def set_view_size(self, cols: int, rows: int) -> None:
        self.view_size_calls.append((int(cols), int(rows)))

    def request_view(self, *args, **kwargs) -> bool:
        self.request_view_calls += 1
        return True

    def queue_command(self, command: dict) -> int:
        self.commands.append(dict(command))
        return len(self.commands)

    def pump(self) -> bool:
        self.pump_calls += 1
        changed = self.pump_changed
        self.pump_changed = False
        return changed


class LocalMapUiTests(_QtTestCase):
    """M-key map window: content, symbols, refresh, errors and isolation."""

    def setUp(self) -> None:
        self.self_actor = _actor("self", kind="human", name="地图玩家", x=0, y=0)
        self.world = _FakeWorld([self.self_actor])
        self.map_state = _map_state()
        self.fetch_calls = 0

        def fetch() -> dict:
            self.fetch_calls += 1
            return self.map_state

        self.world.fetch_map = fetch
        self.window = MainWindow(self.world)
        self.window.show()
        self.app.processEvents()
        self.canvas = self.window.canvas

    def tearDown(self) -> None:
        if self.window.map_window is not None:
            self.window.map_window.close()
        self.window.close()
        self.app.processEvents()

    def _wait_until(self, predicate, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            QTest.qWait(15)
        return predicate()

    def _open_map(self) -> MapWindow:
        QTest.keyClick(self.canvas, Qt.Key.Key_M)
        self.app.processEvents()
        map_window = self.window.map_window
        self.assertIsNotNone(map_window)
        assert map_window is not None
        self.assertTrue(
            self._wait_until(lambda: map_window._state is not None),
            "map fetch result was never applied",
        )
        return map_window

    def test_m_opens_and_esc_or_m_closes_the_graphical_map(self) -> None:
        self.assertIn("M 地图", self.window.hint_label.text())
        self.assertFalse(hasattr(self.window, "map_button"))
        self.assertFalse(hasattr(self.window, "chunk_button"))
        map_window = self._open_map()
        self.assertTrue(map_window.isVisible())
        self.assertEqual(map_window.title_label.text(), "本地地图")
        self.assertIn("M", map_window.close_hint_label.text())
        self.assertIn("Esc", map_window.close_hint_label.text())
        self.assertIn("地图测试世界", map_window.windowTitle())
        self.assertIn("161×101", map_window.info_label.text())
        self.assertIn("(5, 4)", map_window.info_label.text())
        self.assertFalse(map_window.map_canvas.grab().isNull())
        self.assertFalse(map_window.legend.grab().isNull())
        self.assertEqual(self.world.commands, [])

        QTest.keyClick(map_window, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertIsNone(self.window.map_window)
        self.assertFalse(map_window.isVisible())

        QTest.keyClick(self.canvas, Qt.Key.Key_M)
        self.app.processEvents()
        reopened = self.window.map_window
        self.assertIsNotNone(reopened)
        assert reopened is not None
        self.assertTrue(self._wait_until(lambda: reopened._state is not None))
        QTest.keyClick(reopened, Qt.Key.Key_M)
        self.app.processEvents()
        self.assertIsNone(self.window.map_window)

        reopened_again = self._open_map()
        self.assertTrue(reopened_again.isVisible())
        QTest.keyClick(self.window, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertIsNone(self.window.map_window)
        self.assertFalse(reopened_again.isVisible())

    def test_map_content_legend_and_all_marker_kinds(self) -> None:
        actors = [
            _map_actor("self", name="地图玩家", x=5, y=4),
            _map_actor("human-2", name="Alice", x=4, y=4),
            _map_actor("ai-1", kind="ai", name="DeepSeek", x=6, y=4),
            _map_actor("odd-1", kind="robot", name="Odd", x=7, y=4),
        ]
        entities = [
            {"id": "tree:1", "kind": "tree", "x": 6, "y": 5, "variant": 0},
            {
                "id": "bush:mature",
                "kind": "raspberry_bush",
                "x": 7,
                "y": 5,
                "variant": 0,
                "mature": True,
                "regrowAt": None,
            },
            {
                "id": "bush:immature",
                "kind": "raspberry_bush",
                "x": 8,
                "y": 5,
                "variant": 1,
                "mature": False,
                "regrowAt": 123.0,
            },
            {"id": "boulder:1", "kind": "boulder", "x": 9, "y": 5, "variant": 0},
            {"id": "rock:1", "kind": "rock", "x": 10, "y": 5, "variant": 3},
            {"id": "stump:1", "kind": "stump", "x": 11, "y": 5, "variant": 2},
        ]
        creatures = [
            {
                "id": "rabbit:1",
                "kind": "rabbit",
                "x": 5,
                "y": 6,
                "variant": 0,
                "facing": "east",
                "nextMoveAt": 0.0,
                "sequence": 0,
            },
            {
                "id": "bird:1",
                "kind": "bird",
                "x": 6,
                "y": 6,
                "variant": 0,
                "facing": "east",
                "nextMoveAt": 0.0,
                "sequence": 0,
            },
            {
                "id": "fox:1",
                "kind": "fox",
                "x": 7,
                "y": 6,
                "variant": 0,
                "facing": "east",
                "nextMoveAt": 0.0,
                "sequence": 0,
            },
            {
                "id": "dragon:1",
                "kind": "dragon",
                "x": 8,
                "y": 6,
                "variant": 0,
                "facing": "east",
                "nextMoveAt": 0.0,
                "sequence": 0,
            },
        ]
        state = _map_state(
            x=5,
            y=4,
            actors=actors,
            entities=entities,
            creatures=creatures,
        )
        self.world.fetch_map = lambda: state
        map_window = self._open_map()

        info = map_window.info_label.text()
        for text in (
            "地图测试世界",
            "(5, 4)",
            "161×101",
            "x -75…85",
            "y -46…54",
            "角色 4",
            "实体 6",
            "生物 4",
            "版本 42",
        ):
            with self.subTest(info=text):
                self.assertIn(text, info)

        self.assertEqual(
            map_window.legend.entries,
            [
                "草地",
                "河流",
                "湿地",
                "小溪",
                "江",
                "海洋",
                "苔原",
                "雪地",
                "河滩",
                "玩家（你）",
                "其他玩家",
                "AI 角色",
                "树",
                "树莓丛（成熟）",
                "树莓丛（未成熟）",
                "岩石",
                "树桩",
                "兔",
                "鸟",
                "狐",
                "残墙",
                "石柱",
                "石板",
                "碎石",
                "未知目标",
            ],
        )
        self.assertFalse(map_window.legend.grab().isNull())

        recorded: list[str] = []

        def record(painter, cx, cy, marker, size, **kwargs) -> None:
            recorded.append(marker)

        with patch("adventure.ui._paint_map_marker", side_effect=record):
            self.assertFalse(map_window.map_canvas.grab().isNull())
        for marker in (
            "self",
            "actor_human",
            "actor_ai",
            "tree",
            "bush_mature",
            "bush_immature",
            "rock",
            "stump",
            "rabbit",
            "bird",
            "fox",
            "unknown",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, recorded)
        self.assertGreaterEqual(recorded.count("unknown"), 3)
        self.assertEqual(recorded.count("self"), 1)
        # Map layers: rock/stump < bushes < trees < creatures < actors < self.
        self.assertLess(recorded.index("rock"), recorded.index("bush_mature"))
        self.assertLess(recorded.index("stump"), recorded.index("bush_immature"))
        self.assertLess(recorded.index("bush_mature"), recorded.index("tree"))
        self.assertLess(recorded.index("tree"), recorded.index("rabbit"))
        self.assertLess(recorded.index("rabbit"), recorded.index("actor_human"))
        self.assertLess(recorded.index("actor_ai"), recorded.index("self"))

    def test_every_legend_symbol_paints_pixels(self) -> None:
        for marker, label in _MAP_LEGEND_MARKERS:
            with self.subTest(marker=marker, label=label):
                image = QImage(48, 48, QImage.Format.Format_ARGB32)
                image.fill(0)
                painter = QPainter(image)
                try:
                    _paint_map_marker(painter, 24.0, 24.0, marker, 26.0)
                finally:
                    painter.end()
                self.assertTrue(any(bytes(image.constBits())))

    def test_map_fetch_does_not_touch_world_view_or_predictions(self) -> None:
        before_view = object()
        self.world._view = before_view
        applied: list[dict] = []
        self.world._apply_state = lambda state: applied.append(state)
        before = (
            self.world.revision,
            self.world.x,
            self.world.y,
            self.world.steps,
            self.world.self_actor.x,
            self.world.self_actor.y,
            tuple((a.actor_id, a.x, a.y) for a in self.world.actors),
        )
        map_window = self._open_map()
        self.assertEqual(applied, [])
        self.assertIs(self.world._view, before_view)
        self.assertEqual(
            (
                self.world.revision,
                self.world.x,
                self.world.y,
                self.world.steps,
                self.world.self_actor.x,
                self.world.self_actor.y,
                tuple((a.actor_id, a.x, a.y) for a in self.world.actors),
            ),
            before,
        )
        self.assertEqual(self.world.commands, [])
        self.assertEqual(map_window._state["self"]["x"], 5)
        self.assertEqual(self.world.self_actor.x, 0)

    def test_map_fetch_error_is_friendly_recovers_and_keeps_last_map(self) -> None:
        def failing() -> dict:
            raise OSError("地图服务连接被重置")

        self.world.fetch_map = failing
        QTest.keyClick(self.canvas, Qt.Key.Key_M)
        self.app.processEvents()
        map_window = self.window.map_window
        self.assertIsNotNone(map_window)
        assert map_window is not None
        self.assertTrue(
            self._wait_until(lambda: "地图获取失败" in map_window.status_label.text())
        )
        status = map_window.status_label.text()
        self.assertIn("地图服务连接被重置", status)
        self.assertIn("请稍后重试", status)
        self.assertIsNone(map_window._state)
        self.assertTrue(map_window.isVisible())
        self.assertTrue(map_window._refresh_timer.isActive())

        map_window._fetch = lambda: self.map_state
        map_window._request_refresh()
        self.assertTrue(
            self._wait_until(lambda: map_window._state is self.map_state)
        )
        self.assertIn("已更新", map_window.status_label.text())

        map_window._fetch = failing
        map_window._request_refresh()
        self.assertTrue(
            self._wait_until(lambda: "地图刷新失败" in map_window.status_label.text())
        )
        self.assertIs(map_window._state, self.map_state)
        self.assertIn("仍显示上次成功获取的地图", map_window.status_label.text())

    def test_map_window_refreshes_periodically(self) -> None:
        world = _FakeWorld([_actor("self")])
        canvas = GameCanvas(world)
        states = [self.map_state, _map_state(revision=43)]
        calls: list[int] = []

        def fetch() -> dict:
            calls.append(1)
            return states[min(len(calls) - 1, len(states) - 1)]

        map_window = MapWindow(
            world,
            canvas,
            fetch=fetch,
            refresh_interval_ms=25,
        )
        map_window.show()
        self.app.processEvents()
        try:
            self.assertTrue(self._wait_until(lambda: len(calls) >= 2))
            self.assertTrue(
                self._wait_until(
                    lambda: map_window._state is not None
                    and map_window._state.get("revision") == 43
                )
            )
            self.assertTrue(map_window._refresh_timer.isActive())
            self.assertTrue(map_window._result_timer.isActive())
        finally:
            map_window.close()
            map_window.deleteLater()
            canvas.close()
            self.app.processEvents()

    def test_session_window_map_fetch_does_not_drive_session_view_loop(self) -> None:
        self.window.close()
        self.app.processEvents()
        world = _FakeWorld([_actor("self", x=0, y=0)])
        world.fetch_map = lambda: self.map_state
        session = _FakeSession()
        self.window = MainWindow(world, session=session)
        self.window.show()
        self.app.processEvents()
        self.canvas = self.window.canvas
        assert self.window._session_view_timer is not None
        assert self.window._session_pump_timer is not None
        self.window._session_view_timer.stop()
        self.window._session_pump_timer.stop()
        before_sizes = list(session.view_size_calls)
        before_views = session.request_view_calls
        before_pumps = session.pump_calls

        map_window = self._open_map()
        self.assertIsNotNone(map_window)
        self.assertEqual(session.view_size_calls, before_sizes)
        self.assertEqual(session.request_view_calls, before_views)
        self.assertEqual(session.pump_calls, before_pumps)
        self.assertEqual((world.self_actor.x, world.self_actor.y), (0, 0))
        self.assertEqual(
            (map_window._state["self"]["x"], map_window._state["self"]["y"]),
            (5, 4),
        )
        self.assertTrue(session.started)

    def test_map_solar_info_and_tint_follow_raw_state_day_and_night(self) -> None:
        day_state = _map_state(
            solar=SolarSnapshot.sample(SOLAR_DAY_SECONDS * 0.5, 5).to_payload()
        )
        night_state = _map_state(
            solar=SolarSnapshot.sample(0.0, 5).to_payload()
        )
        self.map_state = day_state
        map_window = self._open_map()
        self.assertIn("太阳时 12:00 · 昼", map_window.info_label.text())
        self.assertIsInstance(map_window._solar_source, SolarSnapshot)
        day_brightness = _mean_luma(map_window.map_canvas.grab().toImage())
        self.assertTrue(map_window._solar_timer.isActive())

        self.map_state = night_state
        map_window._request_refresh()
        self.assertTrue(
            self._wait_until(lambda: map_window._state is night_state)
        )
        self.app.processEvents()
        self.assertIn("太阳时 00:00 · 夜", map_window.info_label.text())
        night_brightness = _mean_luma(map_window.map_canvas.grab().toImage())
        self.assertLess(night_brightness, day_brightness)

        QTest.keyClick(map_window, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertFalse(map_window._solar_timer.isActive())

    def test_map_without_solar_has_no_solar_info_or_tint_errors(self) -> None:
        map_window = self._open_map()
        self.assertNotIn("太阳时", map_window.info_label.text())
        self.assertIsNone(map_window._solar_source)
        map_window._refresh_solar()
        self.app.processEvents()
        self.assertNotIn("太阳时", map_window.info_label.text())
        self.assertFalse(map_window.map_canvas.grab().isNull())

    def test_hint_button_and_help_mention_map_key(self) -> None:
        self.assertIn("M 地图", self.window.hint_label.text())
        self.assertIn("C 区块边界", self.window.hint_label.text())
        self.assertIn("H 身体", self.window.hint_label.text())
        self.assertIn("R 休息", self.window.hint_label.text())
        self.assertIn("Ctrl+R 睡眠", self.window.hint_label.text())
        self.assertIn("至少 4 游戏小时", self.window.hint_label.text())
        self.assertIn("4 分钟", self.window.hint_label.text())
        self.assertIn("睡满后按 Ctrl+R 醒来", self.window.hint_label.text())
        self.assertIn("精力恢复强", self.window.hint_label.text())
        self.assertFalse(hasattr(self.window, "map_button"))
        self.assertFalse(hasattr(self.window, "chunk_button"))
        with patch("adventure.ui.QMessageBox.information") as information:
            self.window._show_help()
        self.assertTrue(information.called)
        text = information.call_args.args[2]
        self.assertIn("M：", text)
        self.assertIn("本地地图", text)
        self.assertIn("161×101", text)
        self.assertIn("Esc", text)
        self.assertIn("Ctrl+1", text)
        self.assertIn("Ctrl+F", text)
        self.assertIn("Ctrl+R 睡眠", text)
        self.assertIn("休息不是睡眠", text)
        self.assertIn("至少睡满 4 游戏小时", text)
        self.assertIn("4 分钟", text)
        self.assertIn("后可按 Ctrl+R 醒来", text)
        self.assertIn("精力", text)
        self.assertIn("很强", text)
        self.assertIn("流感", text)
        self.assertNotIn("感冒", text)
        self.assertIn("H：", text)


def _structure(kind: str, x: int, y: int, variant: int = 0):
    return SimpleNamespace(kind=kind, x=x, y=y, variant=variant)


def _cell_crop(image: QImage, canvas: GameCanvas, world_x: int, world_y: int) -> bytes:
    """Crop one world cell of a canvas whose self actor sits at (0, 0)."""
    cols, rows, offset_x, offset_y = canvas.grid_metrics()
    col = world_x + cols // 2
    row = world_y + rows // 2
    cell = image.copy(
        offset_x + col * CELL_SIZE,
        offset_y + row * CELL_SIZE,
        CELL_SIZE,
        CELL_SIZE,
    )
    return bytes(cell.constBits())


class StructureUiTests(_QtTestCase):
    """Field ruin blocks: parsed view state, terrain-layer art and map markers."""

    def setUp(self) -> None:
        self.world = _FakeWorld([_actor("self", x=0, y=0)])
        self.canvas = GameCanvas(self.world)
        self.canvas.resize(CELL_SIZE * 20, CELL_SIZE * 12)
        self.addCleanup(self._dispose, self.canvas)

    def _dispose(self, widget) -> None:
        widget.close()
        widget.deleteLater()
        self.app.processEvents()

    def _image(self, canvas: GameCanvas | None = None) -> QImage:
        widget = canvas or self.canvas
        self.app.processEvents()
        return widget.grab().toImage().convertToFormat(QImage.Format.Format_RGB888)

    def test_remote_world_structures_parse_and_render_in_the_right_cells(self) -> None:
        blocks = [
            {"kind": "wall", "x": 2, "y": 0, "variant": 2},
            {"kind": "pillar", "x": 4, "y": 0, "variant": 1},
            {"kind": "floor", "x": 2, "y": -1, "variant": 3},
            {"kind": "rubble", "x": 4, "y": -1, "variant": 0},
        ]
        remote = RemoteWorld.for_address("127.0.0.1:9")
        remote._apply_state(
            _map_state(x=0, y=0, width=20, height=12, structures=blocks)
        )
        self.assertIsInstance(remote.structures, tuple)
        self.assertEqual(remote.structure_count, 4)
        self.assertEqual(
            [(block.kind, block.x, block.y, block.variant) for block in remote.structures],
            [
                ("wall", 2, 0, 2),
                ("pillar", 4, 0, 1),
                ("floor", 2, -1, 3),
                ("rubble", 4, -1, 0),
            ],
        )
        canvas = GameCanvas(remote)
        canvas.resize(CELL_SIZE * 20, CELL_SIZE * 12)
        self.addCleanup(self._dispose, canvas)
        with_structures = self._image(canvas)
        remote._apply_state(_map_state(x=0, y=0, width=20, height=12))
        self.assertEqual(remote.structures, ())
        self.assertEqual(remote.structure_count, 0)
        without_structures = self._image(canvas)
        for block in blocks:
            kind, x, y = block["kind"], block["x"], block["y"]
            with self.subTest(kind=kind):
                self.assertNotEqual(
                    _cell_crop(with_structures, canvas, x, y),
                    _cell_crop(without_structures, canvas, x, y),
                )
        # A far cell is untouched: offsets follow the camera, not screen cells.
        self.assertEqual(
            _cell_crop(with_structures, canvas, -4, -3),
            _cell_crop(without_structures, canvas, -4, -3),
        )

    def test_every_kind_and_variant_is_visible_and_distinct(self) -> None:
        baseline = _cell_crop(self._image(), self.canvas, 2, 0)
        for kind, count in (
            ("wall", WALL_VARIANTS),
            ("pillar", PILLAR_VARIANTS),
            ("floor", FLOOR_VARIANTS),
            ("rubble", RUBBLE_VARIANTS),
        ):
            crops: set[bytes] = set()
            for variant in range(count):
                self.world.structures = (_structure(kind, 2, 0, variant),)
                crop = _cell_crop(self._image(), self.canvas, 2, 0)
                changed = sum(
                    1
                    for offset in range(0, len(crop), 3)
                    if crop[offset:offset + 3] != baseline[offset:offset + 3]
                )
                with self.subTest(kind=kind, variant=variant):
                    self.assertGreater(changed, 20)
                crops.add(crop)
            with self.subTest(kind=kind):
                self.assertEqual(len(crops), count)
        self.world.structures = ()

    def test_structures_draw_in_terrain_layer_before_scenery_actors_and_tint(self) -> None:
        self.world.structures = (
            _structure("wall", 2, 0, 0),
            _structure("floor", 1, 0, 1),
        )
        self.world.entities = (
            SimpleNamespace(
                entity_id="tree:1", kind="tree", x=3, y=0, variant=0, mature=True
            ),
        )
        self.world.solar = SolarSnapshot.sample(0.0, 0)
        order: list[str] = []
        original_structures = GameCanvas._draw_structures
        original_scenery = GameCanvas._draw_scenery
        original_tree = GameCanvas._draw_tree
        original_player = GameCanvas._draw_player
        original_gradient = solar_tint_gradient

        def spy_structures(self, painter, *args, **kwargs):
            order.append("structures")
            return original_structures(self, painter, *args, **kwargs)

        def spy_scenery(self, painter, *args, **kwargs):
            order.append("scenery")
            return original_scenery(self, painter, *args, **kwargs)

        def spy_tree(self, painter, *args, **kwargs):
            order.append("tree")
            return original_tree(self, painter, *args, **kwargs)

        def spy_player(self, painter, *args, **kwargs):
            order.append("player")
            return original_player(self, painter, *args, **kwargs)

        def spy_gradient(*args, **kwargs):
            order.append("tint")
            return original_gradient(*args, **kwargs)

        with (
            patch.object(GameCanvas, "_draw_structures", spy_structures),
            patch.object(GameCanvas, "_draw_scenery", spy_scenery),
            patch.object(GameCanvas, "_draw_tree", spy_tree),
            patch.object(GameCanvas, "_draw_player", spy_player),
            patch("adventure.ui.solar_tint_gradient", side_effect=spy_gradient),
        ):
            self.assertFalse(self.canvas.grab().isNull())
        self.assertTrue(self.world.tile_reads)
        self.assertLess(order.index("structures"), order.index("scenery"))
        self.assertLess(order.index("scenery"), order.index("tree"))
        self.assertLess(order.index("tree"), order.index("player"))
        self.assertLess(order.index("player"), order.index("tint"))

    def test_missing_or_malformed_structures_are_a_safe_noop(self) -> None:
        self.assertFalse(hasattr(self.world, "structures"))
        image = QImage(
            CELL_SIZE * 20, CELL_SIZE * 12, QImage.Format.Format_ARGB32_Premultiplied
        )
        image.fill(0)
        painter = QPainter(image)
        try:
            self.canvas._draw_structures(painter, 0.0, 0.0, 0, 0, 20, 12)
        finally:
            painter.end()
        self.assertFalse(any(bytes(image.constBits())))
        self.assertFalse(self.canvas.grab().isNull())
        for value in (None, "not-a-list", (), []):
            with self.subTest(value=value):
                self.world.structures = value
                self.assertFalse(self.canvas.grab().isNull())
        self.world.structures = (
            _structure("unknown", 2, 0, 0),
            SimpleNamespace(kind="wall", x="bad", y=0, variant=0),
            SimpleNamespace(kind="pillar"),
            "not-a-block",
            object(),
        )
        self.assertFalse(self.canvas.grab().isNull())

    def test_map_shows_structure_markers_legend_and_info_count(self) -> None:
        structures = [
            {"kind": "floor", "x": 3, "y": 2, "variant": 0},
            {"kind": "rubble", "x": 4, "y": 2, "variant": 1},
            {"kind": "wall", "x": 3, "y": 3, "variant": 2},
            {"kind": "pillar", "x": 4, "y": 3, "variant": 1},
        ]
        actors = [
            _map_actor("self", name="地图玩家", x=0, y=0),
            _map_actor("human-2", name="Alice", x=1, y=0),
        ]
        entities = [
            {"id": "tree:1", "kind": "tree", "x": 5, "y": 2, "variant": 0},
        ]
        state = _map_state(
            x=0,
            y=0,
            width=20,
            height=12,
            actors=actors,
            entities=entities,
            structures=structures,
        )
        plain_state = _map_state(
            x=0,
            y=0,
            width=20,
            height=12,
            actors=actors,
            entities=entities,
        )
        map_canvas = MapCanvas(self.canvas._tile_pixmaps, self.canvas._appearances)
        map_canvas.resize(800, 520)
        self.addCleanup(self._dispose, map_canvas)
        map_canvas.set_state(plain_state)
        plain = _rgb_bytes(map_canvas.grab().toImage())
        map_canvas.set_state(state)
        recorded: list[str] = []

        def record(painter, cx, cy, marker, size, **kwargs) -> None:
            recorded.append(marker)

        with patch("adventure.ui._paint_map_marker", side_effect=record):
            self.assertFalse(map_canvas.grab().isNull())
        for marker in (
            "structure_floor",
            "structure_rubble",
            "structure_wall",
            "structure_pillar",
            "tree",
            "actor_human",
            "self",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, recorded)
        # Structure markers stay below every pre-existing marker layer.
        self.assertLess(
            recorded.index("structure_floor"), recorded.index("structure_wall")
        )
        self.assertLess(recorded.index("structure_wall"), recorded.index("tree"))
        self.assertLess(recorded.index("tree"), recorded.index("actor_human"))
        self.assertLess(recorded.index("actor_human"), recorded.index("self"))
        self.assertEqual(recorded.count("self"), 1)
        self.assertNotEqual(plain, _rgb_bytes(map_canvas.grab().toImage()))

        legend_markers = dict(_MAP_LEGEND_MARKERS)
        for marker in (
            "structure_wall",
            "structure_pillar",
            "structure_floor",
            "structure_rubble",
        ):
            with self.subTest(legend=marker):
                self.assertIn(marker, legend_markers)
                image = QImage(48, 48, QImage.Format.Format_ARGB32)
                image.fill(0)
                painter = QPainter(image)
                try:
                    _paint_map_marker(painter, 24.0, 24.0, marker, 26.0)
                finally:
                    painter.end()
                self.assertTrue(any(bytes(image.constBits())))

        window = MapWindow(self.world, self.canvas, fetch=lambda: state)
        self.addCleanup(self._dispose, window)
        window._apply_state(state)
        info = window.info_label.text()
        self.assertIn("角色 2 / 实体 1 / 生物 0 / 结构 4", info)

    def test_map_without_or_malformed_structures_still_renders(self) -> None:
        map_canvas = MapCanvas(self.canvas._tile_pixmaps, self.canvas._appearances)
        map_canvas.resize(800, 520)
        self.addCleanup(self._dispose, map_canvas)
        for value in (
            None,
            "not-a-list",
            [
                None,
                {"kind": "wall", "x": True, "y": 0},
                {"kind": "wall", "x": "bad", "y": 0},
                {"kind": "dragon", "x": 1, "y": 1},
            ],
        ):
            with self.subTest(value=value):
                state = _map_state(x=0, y=0, width=20, height=12)
                state["structures"] = value
                map_canvas.set_state(state)
                self.assertFalse(map_canvas.grab().isNull())
        state = _map_state(x=0, y=0, width=20, height=12)
        state.pop("structures")
        map_canvas.set_state(state)
        self.assertFalse(map_canvas.grab().isNull())
        window = MapWindow(self.world, self.canvas, fetch=lambda: state)
        self.addCleanup(self._dispose, window)
        window._apply_state(state)
        self.assertIn("结构 0", window.info_label.text())


class ChatParsingTests(unittest.TestCase):
    """RemoteWorld parses optional nearby chat without touching main state."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.session_file = write_session_file(
            Path(self.temp.name) / "session.json",
            save_path=str(Path(self.temp.name) / "world.json"),
            world_id="chat-world",
            world_name="聊天测试世界",
            seed="chat-test-seed",
        )

    def _remote(self) -> RemoteWorld:
        return RemoteWorld(self.session_file)

    def test_remote_world_parses_chat_order_and_fields(self) -> None:
        remote = self._remote()
        self.assertEqual(remote.chat, ())
        self.assertEqual(remote.chat_count, 0)
        chat = [
            _chat_payload(
                1,
                at=1700000000.0,
                actor_id="human-1",
                name="Alice",
                kind="human",
                text="第一条",
                x=2,
                y=3,
            ),
            _chat_payload(
                "m2",
                at=1700000060.5,
                actor_id="ai-1",
                name="DeepSeek",
                kind="ai",
                text="AI 回复",
                x=4,
                y=5,
            ),
        ]
        remote._apply_state(_map_state(x=0, y=0, width=9, height=7, chat=chat))
        self.assertIsInstance(remote.chat, tuple)
        self.assertEqual(remote.chat_count, 2)
        first, second = remote.chat
        self.assertIsInstance(first, ChatMessage)
        self.assertEqual(
            (
                first.id,
                first.at,
                first.actor_id,
                first.name,
                first.kind,
                first.text,
                first.x,
                first.y,
            ),
            (1, 1700000000.0, "human-1", "Alice", "human", "第一条", 2, 3),
        )
        self.assertEqual(first.message_id, 1)
        self.assertEqual(second.id, "m2")
        self.assertEqual(second.actor_id, "ai-1")
        self.assertEqual(second.text, "AI 回复")
        self.assertEqual(second.at, 1700000060.5)
        self.assertEqual(remote.actor_count, 1)

    def test_chat_history_caps_at_50_and_skips_bad_entries(self) -> None:
        ordered = [
            _chat_payload(index, text=f"消息{index}", at=1000.0 + index)
            for index in range(55)
        ]
        messages = _parse_chat_messages(ordered)
        self.assertEqual(len(messages), MAX_CHAT_MESSAGES)
        self.assertEqual([message.id for message in messages], list(range(5, 55)))
        self.assertEqual(messages[0].text, "消息5")
        self.assertEqual(messages[-1].text, "消息54")

        mixed = [
            None,
            "bad",
            42,
            {},
            _chat_payload(True, text="bool id"),
            _chat_payload({"bad": "id"}, text="dict id"),
            _chat_payload(1, text=""),
            _chat_payload(2, at=float("nan")),
            _chat_payload(3, actor_id=""),
            _chat_payload(4, x="not an int"),
            _chat_payload("ok", text="保留"),
            _chat_payload(7, text="无名字", name="", kind=None),
        ]
        messages = _parse_chat_messages(mixed)
        self.assertEqual([message.id for message in messages], ["ok", 7])
        self.assertEqual(messages[0].text, "保留")
        self.assertEqual(messages[1].name, "ai-1")
        self.assertEqual(messages[1].kind, "")
        self.assertEqual(_parse_chat_messages("not a list"), ())
        self.assertEqual(_parse_chat_messages(None), ())

    def test_missing_or_malformed_chat_does_not_invalidate_view(self) -> None:
        remote = self._remote()
        state = _map_state(x=0, y=0, width=9, height=7)
        state.pop("chat")
        remote._apply_state(state)
        self.assertEqual(remote.chat, ())
        self.assertEqual(remote.chat_count, 0)
        self.assertEqual(remote.actor_count, 1)
        self.assertEqual(remote.actor_id, "self")

        state["chat"] = {"bad": "shape"}
        remote._apply_state(state)
        self.assertEqual(remote.chat, ())
        self.assertEqual(remote.actor_count, 1)

        state["chat"] = [_chat_payload(7, text="仍然显示")]
        remote._apply_state(state)
        self.assertEqual([message.text for message in remote.chat], ["仍然显示"])
        self.assertEqual(remote.chat_count, 1)


class _ChatUiTestMixin:
    def _open_chat(self):
        QTest.keyClick(self.canvas, Qt.Key.Key_Return)
        self.app.processEvents()
        self.assertTrue(self.window._chat_active)
        self.assertTrue(self.window.chat_panel.isVisible())
        self.assertTrue(self.window.chat_log.isVisible())
        self.assertTrue(self.window.chat_input.isVisible())
        return self.window.chat_input


class ChatUiTests(_ChatUiTestMixin, _QtTestCase):
    """Enter-to-chat composer, nearby history, and direct/session send paths."""

    def setUp(self) -> None:
        self.actor = _actor("self", kind="human", name="我", x=0, y=0)
        self.world = _ChatFakeWorld([self.actor])
        self.window = MainWindow(self.world)
        self.window.show()
        self.app.processEvents()
        self.canvas = self.window.canvas
        self.chat_input = self.window.chat_input

    def tearDown(self) -> None:
        if self.window._chat_active:
            self.window._deactivate_chat_input(restore_focus=False)
        self.window.close()
        self.app.processEvents()

    def test_enter_opens_and_escape_cancels_without_game_shortcuts(self) -> None:
        self.assertIn("Enter 聊天", self.window.hint_label.text())
        self.assertFalse(self.window.chat_panel.isVisible())
        self.assertFalse(self.window.chat_log.isVisible())
        self.assertFalse(self.window.chat_input.isVisible())
        self._open_chat()
        self.assertIs(self.app.focusWidget(), self.chat_input)
        QTest.keyClicks(self.chat_input, "wasdE1im")
        self.app.processEvents()
        self.assertEqual(self.chat_input.text(), "wasdE1im")
        self.assertEqual(self.world.commands, [])
        self.assertFalse(self.window._backpack_open)
        self.assertEqual(self.window.selected_hand_slots, {"right": 0, "left": 0})
        self.assertIsNone(self.window.map_window)
        self.assertEqual(self.canvas._held_move_keys, set())
        self.assertTrue(self.window._chat_active)

        QTest.keyClick(self.chat_input, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertFalse(self.window._chat_active)
        self.assertFalse(self.window.chat_panel.isVisible())
        self.assertFalse(self.window.chat_log.isVisible())
        self.assertFalse(self.chat_input.isVisible())
        self.assertEqual(self.chat_input.text(), "")
        self.assertEqual(self.world.commands, [])
        self.assertIs(self.app.focusWidget(), self.canvas)

    def test_focus_loss_closes_dialog_without_sending(self) -> None:
        self._open_chat()
        QTest.keyClicks(self.chat_input, "unsent")
        self.window.canvas.setFocus()
        self.app.processEvents()
        self.assertFalse(self.window._chat_active)
        self.assertFalse(self.window.chat_panel.isVisible())
        self.assertFalse(self.window.chat_log.isVisible())
        self.assertFalse(self.chat_input.isVisible())
        self.assertEqual(self.world.commands, [])
        self.assertIs(self.app.focusWidget(), self.canvas)

    def test_send_clears_input_keeps_dialog_and_shows_own_and_ai_chat(self) -> None:
        self._open_chat()
        QTest.keyClicks(self.chat_input, "hello all")
        QTest.keyClick(self.chat_input, Qt.Key.Key_Return)
        self.app.processEvents()
        self.assertEqual(self.world.commands, [{"action": "say", "text": "hello all"}])
        self.assertEqual(self.chat_input.text(), "")
        self.assertTrue(self.window.chat_panel.isVisible())
        self.assertTrue(self.chat_input.isVisible())
        self.assertTrue(self.window._chat_active)
        self.assertIs(self.app.focusWidget(), self.chat_input)
        plain = self.window.chat_log.toPlainText()
        self.assertIn("hello all", plain)
        self.assertIn("我", plain)
        self.assertIn(("self", "hello all"), self.window._speech_signature())

        ai_message = ChatMessage(
            id="ai-reply",
            at=time.time(),
            actor_id="ai-1",
            name="DeepSeek",
            kind="ai",
            text="收到，hello all",
            x=2,
            y=3,
        )
        self.world.chat = self.world.chat + (ai_message,)
        self.world.chat_count = len(self.world.chat)
        self.window._refresh_hud()
        self.app.processEvents()
        plain = self.window.chat_log.toPlainText()
        self.assertIn("DeepSeek", plain)
        self.assertIn("收到，hello all", plain)
        self.assertIn("hello all", plain)
        self.assertTrue(self.window.chat_panel.isVisible())

        # Escape closes the dialog; Enter can reopen it with the latest history.
        QTest.keyClick(self.chat_input, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertFalse(self.window._chat_active)
        self.assertFalse(self.window.chat_panel.isVisible())
        self._open_chat()
        self.assertIn("收到，hello all", self.window.chat_log.toPlainText())
        QTest.keyClick(self.chat_input, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertFalse(self.window._chat_active)
        self.assertFalse(self.window.chat_panel.isVisible())

    def test_empty_bad_and_long_history_are_safe_and_scroll_to_bottom(self) -> None:
        self.assertFalse(self.window.chat_panel.isVisible())
        self.assertFalse(self.window.chat_log.isVisible())
        self.assertIn("还没有公开聊天", self.window.chat_log.toPlainText())
        del self.world.chat
        self.window._chat_signature_value = None
        self.window._refresh_hud()
        self.assertIn("还没有公开聊天", self.window.chat_log.toPlainText())

        self.world.chat = "not-a-list"
        self.window._refresh_hud()
        self.assertIn("还没有公开聊天", self.window.chat_log.toPlainText())
        self.assertFalse(self.window.chat_panel.isVisible())

        messages = tuple(
            ChatMessage(
                id=index,
                at=1700000000.0 + index,
                actor_id="ai-1",
                name="DeepSeek",
                kind="ai",
                text=f"消息{index}",
                x=0,
                y=0,
            )
            for index in range(60)
        )
        self.world.chat = messages
        self.world.chat_count = len(messages)
        self.window._refresh_hud()
        self.app.processEvents()
        # New history arrives while the dialog is closed: it must stay hidden.
        self.assertFalse(self.window.chat_panel.isVisible())
        plain = self.window.chat_log.toPlainText()
        self.assertIn("消息10", plain)
        self.assertIn("消息59", plain)
        self.assertNotIn("消息0", plain)
        self.assertEqual(len(self.window._chat_signature_value), MAX_CHAT_MESSAGES)

        self._open_chat()
        plain = self.window.chat_log.toPlainText()
        self.assertIn("消息10", plain)
        self.assertIn("消息59", plain)
        self.assertNotIn("消息0", plain)
        scrollbar = self.window.chat_log.verticalScrollBar()
        self.assertGreater(scrollbar.maximum(), 0)
        for _ in range(20):
            self.app.processEvents()
            QTest.qWait(5)
            if scrollbar.value() == scrollbar.maximum():
                break
        self.assertEqual(scrollbar.value(), scrollbar.maximum())
        QTest.keyClick(self.chat_input, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertFalse(self.window.chat_panel.isVisible())

        new_message = ChatMessage(
            id=999,
            at=1700000100.0,
            actor_id="ai-1",
            name="DeepSeek",
            kind="ai",
            text="关闭时的新消息",
            x=0,
            y=0,
        )
        self.world.chat = self.world.chat + (new_message,)
        self.world.chat_count = len(self.world.chat)
        self.window._refresh_hud()
        self.app.processEvents()
        self.assertFalse(self.window.chat_panel.isVisible())
        self.assertFalse(self.window.chat_log.isVisible())
        self.assertIn("关闭时的新消息", self.window.chat_log.toPlainText())

        self._open_chat()
        plain = self.window.chat_log.toPlainText()
        self.assertIn("关闭时的新消息", plain)
        self.assertIn("消息59", plain)
        scrollbar = self.window.chat_log.verticalScrollBar()
        self.assertGreater(scrollbar.maximum(), 0)
        for _ in range(20):
            self.app.processEvents()
            QTest.qWait(5)
            if scrollbar.value() == scrollbar.maximum():
                break
        self.assertEqual(scrollbar.value(), scrollbar.maximum())

    def test_send_failure_is_friendly_and_retry_succeeds(self) -> None:
        self._open_chat()
        self.world.chat_error = OSError("网络断开")
        QTest.keyClicks(self.chat_input, "hello")
        QTest.keyClick(self.chat_input, Qt.Key.Key_Return)
        self.app.processEvents()
        status = self.window.chat_status_label.text()
        self.assertIn("聊天发送失败", status)
        self.assertIn("网络断开", status)
        self.assertTrue(self.window.chat_status_label.isVisible())
        self.assertTrue(self.window.chat_panel.isVisible())
        self.assertTrue(self.window._chat_active)
        self.assertTrue(self.chat_input.isVisible())
        self.assertEqual(self.chat_input.text(), "hello")
        self.assertEqual(self.world.chat, ())

        self.world.chat_error = None
        QTest.keyClick(self.chat_input, Qt.Key.Key_Return)
        self.app.processEvents()
        self.assertTrue(self.window._chat_active)
        self.assertTrue(self.window.chat_panel.isVisible())
        self.assertTrue(self.chat_input.isVisible())
        self.assertEqual(self.chat_input.text(), "")
        self.assertIs(self.app.focusWidget(), self.chat_input)
        self.assertIn("hello", self.window.chat_log.toPlainText())
        self.assertNotIn("聊天发送失败", self.window.chat_status_label.text())

    def test_session_say_path_and_session_error_callback(self) -> None:
        self.window.close()
        self.app.processEvents()
        world = _ChatFakeWorld([_actor("self", kind="human", name="我", x=0, y=0)])
        session = _FakeSession()
        self.window = MainWindow(world, session=session)
        self.window.show()
        self.app.processEvents()
        self.canvas = self.window.canvas
        self.chat_input = self.window.chat_input
        assert self.window._session_view_timer is not None
        assert self.window._session_pump_timer is not None
        self.window._session_view_timer.stop()
        self.window._session_pump_timer.stop()

        self._open_chat()
        QTest.keyClicks(self.chat_input, "session hi")
        QTest.keyClick(self.chat_input, Qt.Key.Key_Return)
        self.app.processEvents()
        self.assertEqual(
            session.commands,
            [{"action": "say", "text": "session hi"}],
        )
        self.assertEqual(world.commands, [])
        self.assertTrue(self.window._chat_active)
        self.assertEqual(self.chat_input.text(), "")
        self.assertTrue(self.chat_input.isVisible())
        self.assertTrue(self.window.chat_panel.isVisible())
        self.assertIs(self.app.focusWidget(), self.chat_input)

        own = ChatMessage(
            id="own-1",
            at=time.time(),
            actor_id="self",
            name="我",
            kind="human",
            text="session hi",
            x=0,
            y=0,
        )
        ai = ChatMessage(
            id="ai-2",
            at=time.time(),
            actor_id="ai-1",
            name="DeepSeek",
            kind="ai",
            text="AI 回复",
            x=1,
            y=0,
        )
        world.chat = (own, ai)
        world.chat_count = 2
        session.pump_changed = True
        self.window._pump_session()
        self.app.processEvents()
        self.assertTrue(self.window.chat_panel.isVisible())
        plain = self.window.chat_log.toPlainText()
        self.assertIn("session hi", plain)
        self.assertIn("AI 回复", plain)
        self.assertIn("我", plain)
        self.assertIn("DeepSeek", plain)

        self.window._on_session_command_result("say", None, OSError("连接中断"))
        self.assertIn("聊天发送失败", self.window.chat_status_label.text())
        self.assertIn("连接中断", self.window.chat_status_label.text())


class EcologyDebugUiTests(_QtTestCase):
    """F3 read-only ecology overlay: hidden by default, refresh only while open."""

    def setUp(self) -> None:
        self.actor = _actor("self", kind="human", name="我", x=0, y=0)
        self.world = _FakeWorld([self.actor])
        self.summary = _ecology_summary()
        self.fetch_calls = 0

        def fetch() -> dict:
            self.fetch_calls += 1
            return dict(self.summary)

        self.fetch = fetch
        self.world.fetch_ecology_debug = fetch
        self.window = MainWindow(self.world)
        self.window.show()
        self.app.processEvents()
        self.canvas = self.window.canvas
        self.panel = self.window.ecology_debug_panel

    def tearDown(self) -> None:
        self.panel.stop()
        self.window.close()
        self.app.processEvents()

    def _wait_until(self, predicate, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            QTest.qWait(15)
        return predicate()

    def test_f3_toggles_hidden_overlay_refreshes_only_when_open(self) -> None:
        self.assertFalse(self.panel.isVisible())
        self.assertFalse(self.panel.body_label.isVisible())
        self.assertIsNone(self.panel.summary)
        QTest.keyClick(self.canvas, Qt.Key.Key_F3)
        self.app.processEvents()
        self.assertTrue(self.panel.isVisible())
        self.assertTrue(self.panel._refresh_timer.isActive())
        self.assertEqual(self.panel._refresh_timer.interval(), 1000)
        self.assertTrue(self._wait_until(lambda: self.panel.summary is not None))
        self.assertIs(self.app.focusWidget(), self.canvas)
        body = self.panel.body_label.text()
        for token in (
            "version 5",
            "knownLocalRegions 7",
            "macroRegions 2",
            "activeLocalRegions 3",
            "inactiveLocalRegions 4",
            "offlinePendingRegions 2",
            "offlineCatchups 1",
            "offlineAgentSteps 4",
            "offlineBirths 2",
            "offlineDeaths 3",
            "offlinePredationKills 1",
            "interestRecords 5",
            "interestSequence 8",
            "interestEvictions 2",
            "predatorMigrations 1",
            "migrationCooldowns 1",
        ):
            with self.subTest(token=token):
                self.assertIn(token, body)
        self.assertIn("已更新", self.panel.status_label.text())
        self.assertEqual(self.fetch_calls, 1)

        self.summary["activeLocalRegions"] = 4
        self.panel._refresh_timer.timeout.emit()
        self.assertTrue(
            self._wait_until(lambda: self.panel.summary["activeLocalRegions"] == 4)
        )
        self.assertIn("activeLocalRegions 4", self.panel.body_label.text())
        self.assertEqual(self.fetch_calls, 2)

        QTest.keyClick(self.canvas, Qt.Key.Key_F3)
        self.app.processEvents()
        self.assertFalse(self.panel.isVisible())
        self.assertFalse(self.panel._refresh_timer.isActive())
        self.assertFalse(self.panel._result_timer.isActive())
        closed_calls = self.fetch_calls
        self.summary["activeLocalRegions"] = 5
        QTest.qWait(120)
        self.assertEqual(self.fetch_calls, closed_calls)

        QTest.keyClick(self.canvas, Qt.Key.Key_F3)
        self.app.processEvents()
        self.assertTrue(self.panel.isVisible())
        self.assertTrue(
            self._wait_until(lambda: self.panel.summary["activeLocalRegions"] == 5)
        )
        self.assertEqual(self.fetch_calls, closed_calls + 1)
        self.assertIn("activeLocalRegions 5", self.panel.body_label.text())
        self.assertIs(self.app.focusWidget(), self.canvas)

    def test_ecology_debug_error_is_readable_and_recovers(self) -> None:
        def failing() -> dict:
            raise OSError("生态调试服务不可用")

        self.panel._fetch = failing
        QTest.keyClick(self.canvas, Qt.Key.Key_F3)
        self.app.processEvents()
        self.assertTrue(
            self._wait_until(
                lambda: "生态调试获取失败" in self.panel.status_label.text()
            )
        )
        status = self.panel.status_label.text()
        self.assertIn("生态调试服务不可用", status)
        self.assertTrue(self.panel.isVisible())
        self.assertIsNone(self.panel.summary)

        self.panel._fetch = self.fetch
        self.panel._refresh_timer.timeout.emit()
        self.assertTrue(self._wait_until(lambda: self.panel.summary is not None))
        self.assertIn("已更新", self.panel.status_label.text())
        self.assertIn("version 5", self.panel.body_label.text())
        QTest.keyClick(self.canvas, Qt.Key.Key_F3)
        self.app.processEvents()
        self.assertFalse(self.panel.isVisible())

    def test_f3_is_ignored_while_chat_composer_has_focus(self) -> None:
        QTest.keyClick(self.canvas, Qt.Key.Key_Return)
        self.app.processEvents()
        self.assertTrue(self.window._chat_active)
        QTest.keyClick(self.canvas, Qt.Key.Key_F3)
        self.app.processEvents()
        self.assertFalse(self.panel.isVisible())
        self.assertEqual(self.fetch_calls, 0)
        QTest.keyClick(self.window.chat_input, Qt.Key.Key_Escape)
        self.app.processEvents()
        QTest.keyClick(self.canvas, Qt.Key.Key_F3)
        self.app.processEvents()
        self.assertTrue(self.panel.isVisible())
        self.assertTrue(self._wait_until(lambda: self.panel.summary is not None))


class _LiveChatUiTestBase(_ChatUiTestMixin, _QtTestCase):
    WORLD_NAME = "聊天 UI 端到端世界"

    def _make_window(self) -> MainWindow:
        return MainWindow(self.remote)

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.json"
        self.session_file = Path(self.temp.name) / "session.json"
        self.world = World.create(
            "performance",
            self.save_path,
            name=self.WORLD_NAME,
        )
        self.server = GameApiServer(self.world, self.session_file)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.remote = RemoteWorld(self.session_file)
        self.remote.join_as_human()
        self.remote.refresh_view(33, 20)
        self.window = self._make_window()
        self.window.show()
        self.app.processEvents()
        self.canvas = self.window.canvas
        self.chat_input = self.window.chat_input
        self.canvas.setFocus()
        self.app.processEvents()

    def tearDown(self) -> None:
        self.window.close()
        self.app.processEvents()
        self.remote.release_controller()

    def _wait_until(self, predicate, timeout: float = 10.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            QTest.qWait(20)
        return predicate()


class ChatWorldEndToEndTests(_LiveChatUiTestBase):
    """Real World/API/RemoteWorld path: say, refresh, speech and AI reply."""

    def test_say_refreshes_chat_speech_and_ai_reply(self) -> None:
        self.assertFalse(self.window.chat_panel.isVisible())
        self._open_chat()
        QTest.keyClicks(self.chat_input, "direct hello")
        QTest.keyClick(self.chat_input, Qt.Key.Key_Return)
        self.app.processEvents()
        self.assertTrue(self.window.chat_panel.isVisible())

        self.assertEqual(self.world.chat[-1].text, "direct hello")
        self.assertEqual(self.world.chat[-1].actor_id, self.remote.actor_id)
        self.assertIn("direct hello", self.window.chat_log.toPlainText())
        self.assertEqual(
            self.remote.speech_for(self.remote.actor_id),
            "direct hello",
        )

        ai = self.world.add_actor("ai", "DeepSeek").actor
        self.world.apply_command(
            ai.actor_id,
            {"action": "say", "text": "AI reply direct"},
        )
        self.assertTrue(
            self._wait_until(
                lambda: "AI reply direct" in self.window.chat_log.toPlainText()
            )
        )
        self.assertTrue(self.window.chat_panel.isVisible())
        plain = self.window.chat_log.toPlainText()
        self.assertIn("DeepSeek", plain)
        self.assertIn("direct hello", plain)

    def test_ecology_debug_panel_reads_real_summary_read_only(self) -> None:
        if self.window._poll_timer is not None:
            self.window._poll_timer.stop()
        before_revision = self.world.revision
        before_chunks = self.world.chunk_count
        before_bytes = self.save_path.read_bytes()
        panel = self.window.ecology_debug_panel
        self.assertFalse(panel.isVisible())
        QTest.keyClick(self.canvas, Qt.Key.Key_F3)
        self.app.processEvents()
        self.assertTrue(panel.isVisible())
        self.assertTrue(self._wait_until(lambda: panel.summary is not None))
        self.assertEqual(panel.summary["version"], ECOLOGY_VERSION)
        self.assertEqual(panel.summary["version"], 5)
        self.assertIn("activeLocalRegions", panel.body_label.text())
        self.assertIn("interestRecords", panel.body_label.text())
        self.assertIs(self.app.focusWidget(), self.canvas)
        self.assertEqual(self.world.revision, before_revision)
        self.assertEqual(self.world.chunk_count, before_chunks)
        self.assertEqual(self.save_path.read_bytes(), before_bytes)
        QTest.keyClick(self.canvas, Qt.Key.Key_F3)
        self.app.processEvents()
        self.assertFalse(panel.isVisible())
        self.assertFalse(panel._refresh_timer.isActive())


class ChatSessionEndToEndTests(_LiveChatUiTestBase):
    """Real ClientSession/RemoteWorker path: queued say and live view chat."""

    WORLD_NAME = "聊天 Session 端到端世界"

    def _make_window(self) -> MainWindow:
        self.connection = RemoteConnection(self.remote.connection_info())
        self.worker = RemoteWorker(self.connection)
        self.session = ClientSession(self.remote, self.worker)
        return MainWindow(self.remote, session=self.session)

    def test_session_say_and_ai_reply_arrive_through_views(self) -> None:
        self.assertFalse(self.window.chat_panel.isVisible())
        self._open_chat()
        QTest.keyClicks(self.chat_input, "session hello")
        QTest.keyClick(self.chat_input, Qt.Key.Key_Return)
        self.app.processEvents()
        self.assertTrue(self.window.chat_panel.isVisible())

        self.assertTrue(
            self._wait_until(
                lambda: any(
                    message.text == "session hello"
                    and message.actor_id == self.remote.actor_id
                    for message in self.world.chat
                )
            ),
            "the session command did not reach the server chat log",
        )
        self.assertTrue(
            self._wait_until(
                lambda: "session hello" in self.window.chat_log.toPlainText()
            ),
            "the queued say did not appear in the client chat panel",
        )
        self.assertTrue(
            self._wait_until(
                lambda: self.remote.speech_for(self.remote.actor_id)
                == "session hello"
            ),
            "the existing speech bubble payload was not refreshed",
        )
        self.assertEqual(self.window.chat_input.text(), "")
        self.assertTrue(self.window._chat_active)

        ai = self.world.add_actor("ai", "DeepSeek").actor
        self.world.apply_command(
            ai.actor_id,
            {"action": "say", "text": "AI reply session"},
        )
        self.assertTrue(
            self._wait_until(
                lambda: "AI reply session" in self.window.chat_log.toPlainText()
            ),
            "the AI reply did not appear in the client chat panel",
        )
        plain = self.window.chat_log.toPlainText()
        self.assertIn("DeepSeek", plain)
        self.assertIn("session hello", plain)


class AccountCharacterUiTests(unittest.TestCase):
    """Explicit logout versus ordinary window close for a real account actor."""

    JOIN_CODE = "JOIN-ui-7788"

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        apply_dark_theme(cls.app)

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.save_path = Path(self.temp.name) / "world.msgpack"
        self.session_file = Path(self.temp.name) / "session.json"
        world = World.create("performance", self.save_path, name="账号 UI 世界")
        self.server = GameApiServer(
            world, self.session_file, join_code=self.JOIN_CODE
        )
        self.server.start()
        self.addCleanup(self._stop_server)
        self.remote = RemoteWorld.for_address(f"127.0.0.1:{self.server.port}")
        registered = self.remote.register_account(
            self.JOIN_CODE, "账号玩家", "pw-ui-123"
        )
        self.actor_id = registered["actor"]["actorId"]
        self.remote.refresh_view(33, 20)
        self.window = MainWindow(self.remote)
        self.window.show()
        self.app.processEvents()

    def _stop_server(self) -> None:
        self.window.close()
        self.app.processEvents()
        self.remote.release_controller()
        self.server.stop()

    def test_explicit_logout_hides_actor_and_revokes_resume(self) -> None:
        self.assertIsNotNone(self.window.logout_button)
        self.assertTrue(self.server.world.is_actor_visible(self.actor_id))
        signals: list[bool] = []
        self.window.accountLoggedOut.connect(lambda: signals.append(True))

        self.window.logout_button.click()
        self.app.processEvents()

        self.assertEqual(signals, [True])
        self.assertTrue(self.remote.logged_out)
        self.assertIsNone(self.remote.account_name)
        self.assertIsNone(self.remote.resume_token)
        self.assertIsNone(self.remote._controller_token)
        self.assertFalse(self.server.world.is_actor_visible(self.actor_id))
        self.assertFalse(self.window.isVisible())

    def test_normal_window_close_does_not_logout_and_keeps_resume_token(self) -> None:
        resume_token = self.remote.resume_token
        self.assertIsNotNone(resume_token)

        self.window.close()
        self.app.processEvents()

        self.assertFalse(self.window._account_logged_out)
        self.assertFalse(self.remote.logged_out)
        self.assertEqual(self.remote.account_name, "账号玩家")
        self.assertEqual(self.remote.resume_token, resume_token)
        self.assertTrue(self.server.world.is_actor_visible(self.actor_id))

        resumed = RemoteWorld.for_address(f"127.0.0.1:{self.server.port}")
        try:
            resumed.resume_account(resume_token)
            self.assertEqual(resumed.actor_id, self.actor_id)
            resumed.refresh_view(21, 11)
        finally:
            resumed.release_controller()

    def test_local_host_token_human_has_no_logout_control(self) -> None:
        local = RemoteWorld(self.session_file)
        local.join_as_human()
        local.refresh_view(33, 20)
        window = MainWindow(local)
        window.show()
        self.app.processEvents()
        try:
            self.assertIsNone(window.logout_button)
            self.assertIsNone(local.account_name)
        finally:
            window.close()
            local.release_controller()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
