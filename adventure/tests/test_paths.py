import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from adventure import paths


class AppPathTests(unittest.TestCase):
    def test_source_defaults_live_in_the_repository_saves_directory(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("YAM_ADVENTURE_DATA_DIR", None)
            os.environ.pop("YAM_ADVENTURE_SESSION_FILE", None)
            self.assertEqual(paths.default_saves_dir(), paths.application_root() / "saves")
            self.assertEqual(paths.default_log_dir(), paths.application_root() / "saves" / "logs")
            self.assertEqual(
                paths.default_session_file(),
                paths.application_root() / "saves" / "session.json",
            )

    def test_environment_overrides_choose_a_portable_data_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with mock.patch.dict(
                os.environ,
                {"YAM_ADVENTURE_DATA_DIR": str(root)},
            ):
                os.environ.pop("YAM_ADVENTURE_SESSION_FILE", None)
                self.assertEqual(paths.default_saves_dir(), root / "saves")
                self.assertEqual(paths.default_log_dir(), root / "saves" / "logs")
                self.assertEqual(paths.default_session_file(), root / "saves" / "session.json")

            session = root / "custom-session.json"
            with mock.patch.dict(
                os.environ,
                {"YAM_ADVENTURE_SESSION_FILE": str(session)},
            ):
                self.assertEqual(paths.default_session_file(), session)

    def test_frozen_builds_use_a_per_user_data_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            user_root = Path(temp) / "YamAdventure"
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("YAM_ADVENTURE_DATA_DIR", None)
                with mock.patch("adventure.paths.is_frozen", return_value=True), mock.patch(
                    "adventure.paths.user_data_root",
                    return_value=user_root,
                ):
                    self.assertEqual(paths.default_saves_dir(), user_root / "saves")
                    self.assertEqual(paths.default_session_file(), user_root / "saves" / "session.json")

    def test_application_root_for_frozen_build_is_the_executable_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            exe = Path(temp) / "YamAdventure.exe"
            with mock.patch("adventure.paths.is_frozen", return_value=True), mock.patch(
                "adventure.paths.sys.executable",
                str(exe),
            ):
                self.assertEqual(paths.application_root(), exe.resolve().parent)


if __name__ == "__main__":
    unittest.main()
