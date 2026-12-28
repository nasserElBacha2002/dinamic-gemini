import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from panel_security import authorize_panel_request, clamp_pagination


class PanelAuthTests(unittest.TestCase):
    def test_clamp_pagination(self) -> None:
        self.assertEqual(clamp_pagination(-5, 999, max_limit=50), (0, 50))

    def test_authorize_when_token_unset(self) -> None:
        env = os.environ.pop("DINAMIC_PANEL_TOKEN", None)
        try:
            self.assertTrue(authorize_panel_request({}))
        finally:
            if env is not None:
                os.environ["DINAMIC_PANEL_TOKEN"] = env

    def test_authorize_with_token(self) -> None:
        os.environ["DINAMIC_PANEL_TOKEN"] = "secret-token"
        try:
            self.assertFalse(authorize_panel_request({}))
            self.assertTrue(
                authorize_panel_request({"X-Dinamic-Panel-Token": "secret-token"})
            )
            self.assertTrue(
                authorize_panel_request({"Authorization": "Bearer secret-token"})
            )
        finally:
            os.environ.pop("DINAMIC_PANEL_TOKEN", None)