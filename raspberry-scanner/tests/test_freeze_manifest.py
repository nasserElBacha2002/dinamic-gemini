import unittest

from freeze_manifest import freeze_manifest_fields


class FreezeManifestTests(unittest.TestCase):
    def test_prefers_inventory_context_revision(self) -> None:
        freeze_id, generation = freeze_manifest_fields(
            {
                "capture_inventory_context_revision": "ctx-1",
                "capture_bundle_revision": "bundle-1",
                "capture_freeze_generation": 1,
            }
        )
        self.assertEqual(freeze_id, "ctx-1")
        self.assertEqual(generation, 1)

    def test_falls_back_to_bundle_revision(self) -> None:
        freeze_id, generation = freeze_manifest_fields(
            {"capture_bundle_revision": "bundle-only"}
        )
        self.assertEqual(freeze_id, "bundle-only")
        self.assertEqual(generation, 1)


if __name__ == "__main__":
    unittest.main()