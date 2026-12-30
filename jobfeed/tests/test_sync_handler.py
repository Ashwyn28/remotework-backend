import os
import tempfile
import unittest
from unittest import mock

from jobfeed import sync_handler
from jobfeed.board import Result
from jobfeed.regions import MU, UK
from jobfeed.storage import DirStore


class SyncHandlerTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.bucket = DirStore(folder.name)
        self.built = []

        def build(store, region):
            self.built.append(region)
            store.write("data/board.json", region.code.encode(), "", "")
            store.write("static/logos/a.png", b"", "", "")
            self.assertEqual(store.read("data/board.json"), region.code.encode())
            self.assertEqual(store.keys("static/logos/"), ["static/logos/a.png"])
            return Result()

        for patch in (
            mock.patch.dict(os.environ, {"DATA_BUCKET": "b"}),
            mock.patch.object(sync_handler, "S3Store", lambda name: self.bucket),
            mock.patch.object(sync_handler, "build", build),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_regions_never_share_files(self):
        for event in ({}, None, {"region": "mu"}):
            sync_handler.handler(event, None)
        self.assertEqual(self.built, [UK, UK, MU])
        self.assertEqual(self.bucket.read("data/board.json"), b"uk")
        self.assertEqual(
            self.bucket.keys(""),
            ["data/board.json", "mu/data/board.json", "mu/static/logos/a.png", "static/logos/a.png"],
        )

    def test_an_unknown_region_fails_instead_of_overwriting_the_uk_board(self):
        with self.assertRaises(KeyError):
            sync_handler.handler({"region": "fr"}, None)
        self.assertEqual(self.built, [])


if __name__ == "__main__":
    unittest.main()
