import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from panel_security import (
    PanelSecurityError,
    resolve_photo_file,
    resolve_under_root,
    safe_static_filename,
    validate_capture_session_id,
)


class PanelSecurityTests(unittest.TestCase):
    def test_session_id_validation(self) -> None:
        good = "550e8400-e29b-41d4-a716-446655440000"
        self.assertEqual(validate_capture_session_id(good), good)
        with self.assertRaises(PanelSecurityError):
            validate_capture_session_id("../etc/passwd")

    def test_static_whitelist(self) -> None:
        self.assertEqual(safe_static_filename("panel.js"), "panel.js")
        self.assertIsNone(safe_static_filename("../secrets"))

    def test_resolve_under_root_blocks_traversal(self) -> None:
        root = Path(tempfile.mkdtemp())
        with self.assertRaises(PanelSecurityError):
            resolve_under_root(root, "../../etc/passwd")

    def test_photo_path_validation(self) -> None:
        root = Path(tempfile.mkdtemp())
        session = "550e8400-e29b-41d4-a716-446655440000"
        target = root / session
        target.mkdir(parents=True)
        (target / "0001.jpg").write_bytes(b"\xff\xd8\xff\xd9")
        resolved = resolve_photo_file(root, session, "0001.jpg")
        self.assertTrue(resolved.is_file())
        with self.assertRaises(PanelSecurityError):
            resolve_photo_file(root, session, "../0001.jpg")