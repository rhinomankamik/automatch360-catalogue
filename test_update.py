import csv
import io
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

import update


class FeedResponse(io.BytesIO):
    def __init__(self, url, payload, length=None):
        super().__init__(payload)
        self.url = url
        self.headers = {"Content-Length": str(len(payload) if length is None else length)}

    def geturl(self):
        return self.url


class FeedTest(unittest.TestCase):
    archive_url = "https://www.fueleconomy.gov/feg/epadata/vehicles.csv.zip"
    csv_url = "https://www.fueleconomy.gov/feg/epadata/vehicles.csv"

    def setUp(self):
        self.csv_bytes = self.vehicle_csv(update.CSV_FIELDS)
        self.zip_bytes = self.vehicle_archive(self.csv_bytes)

    def vehicle_csv(self, fields):
        buffer = io.StringIO(newline="")
        writer = csv.DictWriter(buffer, sorted(fields))
        writer.writeheader()
        for row_id, make in enumerate(sorted(update.MAKES), start=50000):
            writer.writerow({
                "id": row_id, "make": make, "model": "Fixture", "year": 2026,
                "comb08": 35, "fuelType": "Regular",
                "createdOn": "Mon Aug 18 00:00:00 EDT 2025",
            })
        return buffer.getvalue().encode()

    def vehicle_archive(self, payload):
        with io.BytesIO() as archive:
            with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as compressed:
                compressed.writestr("vehicles.csv", payload)
            return archive.getvalue()

    def http_error(self, url, status=503):
        return urllib.error.HTTPError(url, status, "Fixture response", {}, None)

    def test_recovers_after_repeated_transient_primary_errors(self):
        responses = [
            self.http_error(self.archive_url),
            TimeoutError("Read timed out"),
            FeedResponse(self.archive_url, self.zip_bytes),
        ]
        with mock.patch("urllib.request.urlopen", side_effect=responses) as get, mock.patch("time.sleep") as sleep:
            rows = update.load_rows()
        self.assertEqual({row["make"] for row in rows}, update.MAKES)
        self.assertEqual([call.args[0].full_url for call in get.call_args_list], [self.archive_url] * 3)
        self.assertEqual(sleep.call_count, 2)

    def test_official_csv_and_archive_produce_identical_facts(self):
        responses = [self.http_error(self.archive_url) for _ in range(3)]
        responses.append(FeedResponse(self.csv_url, self.csv_bytes))
        with mock.patch("urllib.request.urlopen", side_effect=responses) as get, mock.patch("time.sleep"):
            fallback = update.load_rows()
        self.assertEqual([call.args[0].full_url for call in get.call_args_list], [self.archive_url] * 3 + [self.csv_url])
        with mock.patch("urllib.request.urlopen", return_value=FeedResponse(self.archive_url, self.zip_bytes)):
            primary = update.load_rows()
        self.assertEqual(fallback, primary)
        self.assertEqual([row["id"] for row in fallback], [str(row_id) for row_id in range(50000, 50006)])
        self.assertEqual({row["createdOn"] for row in fallback}, {"Mon Aug 18 00:00:00 EDT 2025"})

    def test_corrupt_primary_archive_uses_verified_csv(self):
        corrupt = bytearray(self.zip_bytes)
        # The fixture has a 30-byte local ZIP header, the filename, and no extra fields.
        data_offset = 30 + len("vehicles.csv")
        corrupt[data_offset] = 0xFF  # Reserved DEFLATE block type.
        with mock.patch("urllib.request.urlopen", side_effect=[
            FeedResponse(self.archive_url, corrupt),
            FeedResponse(self.csv_url, self.csv_bytes),
        ]) as get, mock.patch("time.sleep") as sleep:
            rows = update.load_rows()
        self.assertEqual({row["make"] for row in rows}, update.MAKES)
        self.assertEqual([call.args[0].full_url for call in get.call_args_list], [self.archive_url, self.csv_url])
        sleep.assert_not_called()


    def test_semantically_invalid_primary_uses_verified_csv(self):
        for old, new in ((b"50000", b"bad-id"), (b"Fixture", b" ")):
            bad_csv = self.csv_bytes.replace(old, new, 1)
            with self.subTest(field=old), mock.patch("urllib.request.urlopen", side_effect=[
                FeedResponse(self.archive_url, self.vehicle_archive(bad_csv)),
                FeedResponse(self.csv_url, self.csv_bytes),
            ]) as get, mock.patch("time.sleep") as sleep:
                rows = update.load_rows()
                self.assertEqual(rows[0]["id"], "50000")
                self.assertEqual(rows[0]["model"], "Fixture")
                self.assertEqual([call.args[0].full_url for call in get.call_args_list], [self.archive_url, self.csv_url])
                sleep.assert_not_called()

    def test_rejects_fallback_with_missing_fact_column(self):
        missing_column = self.vehicle_csv(update.CSV_FIELDS - {"atvType"})
        with mock.patch("urllib.request.urlopen", side_effect=[
            self.http_error(self.archive_url, status=404),
            FeedResponse(self.csv_url, missing_column),
        ]):
            with self.assertRaisesRegex(RuntimeError, "schema changed"):
                update.load_rows()

    def test_rejects_invalid_fallback(self):
        for payload, error in (
            (b"<html>Not a vehicle download</html>", "schema changed"),
            (self.csv_bytes.rsplit(b"\r\n", 2)[0] + b"\r\n", "missing expected coverage"),
            (self.csv_bytes + b"malformed\r\n", "incomplete vehicle row"),
        ):
            with self.subTest(error=error), mock.patch("urllib.request.urlopen", side_effect=[
                self.http_error(self.archive_url, status=404),
                FeedResponse(self.csv_url, payload),
            ]) as get, mock.patch("time.sleep") as sleep:
                with self.assertRaisesRegex(RuntimeError, error):
                    update.load_rows()
                self.assertEqual(get.call_count, 2)
                sleep.assert_not_called()

    def test_rejects_fallback_redirect(self):
        with mock.patch("urllib.request.urlopen", side_effect=[
            self.http_error(self.archive_url, status=404),
            FeedResponse("https://example.com/vehicles.csv", self.csv_bytes),
        ]), mock.patch("time.sleep"):
            with self.assertRaisesRegex(RuntimeError, "redirected"):
                update.load_rows()

    def test_full_outage_leaves_snapshot_state_and_review_byte_for_byte(self):
        def unavailable(request, timeout):
            raise self.http_error(request.full_url)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            public = root / "public" / "catalogue.json"
            public.parent.mkdir()
            files = {
                public: b'{"revision":2,"checkedAt":"2026-12-11T06:17:00Z"}\n',
                root / "state.json": b'{"aliases":{"50000":"epa/50000"}}\n',
                root / "review.json": b'[]\n',
            }
            for path, original in files.items():
                path.write_bytes(original)
            with mock.patch("urllib.request.urlopen", side_effect=unavailable) as get, mock.patch("time.sleep"):
                with mock.patch("sys.argv", ["update.py", "--root", str(root)]):
                    with self.assertRaisesRegex(RuntimeError, "HTTP Error 503"):
                        update.main()
            self.assertEqual([call.args[0].full_url for call in get.call_args_list], [self.archive_url] * 3 + [self.csv_url] * 3)
            for path, original in files.items():
                self.assertEqual(path.read_bytes(), original)


class UpdateTest(unittest.TestCase):
    def setUp(self):
        self.seed = {"schemaVersion": 1, "revision": 1, "versions": [], "news": []}
        self.row = {
            "id": "12345", "make": "Honda", "baseModel": "Civic", "model": "Civic 4Dr",
            "year": "2026", "fuelType": "Regular", "cylinders": "4", "displ": "2.0",
            "trany": "Automatic (variable gear ratios)", "drive": "Front-Wheel Drive",
            "comb08": "35", "createdOn": "Mon Aug 18 00:00:00 EDT 2025",
        }

    def test_first_import_and_repeat(self):
        first, state, review = update.publish(self.seed, {}, [self.row], [], "2026-11-29T10:17:00Z")
        self.assertFalse(review)
        self.assertEqual(len(first["versions"]), 1)
        self.assertEqual(first["versions"][0]["market"], "US")
        self.assertEqual(first["news"][0]["kind"], "New version")
        second, _, _ = update.publish(first, state, [self.row], [], "2026-11-30T10:17:00Z")
        self.assertEqual(second["revision"], first["revision"])
        self.assertEqual(second["versions"], first["versions"])
        self.assertEqual(second["news"], first["news"])

    def test_spec_change_preserves_id_and_records_field(self):
        first, state, _ = update.publish(self.seed, {}, [self.row], [], "2026-11-29T10:17:00Z")
        changed = dict(self.row, comb08="36")
        second, _, _ = update.publish(first, state, [changed], [], "2026-11-30T10:17:00Z")
        self.assertEqual(first["versions"][0]["id"], second["versions"][0]["id"])
        self.assertEqual(second["news"][-1]["kind"], "Specification change")
        self.assertIn("EPA combined fuel economy", second["news"][-1]["summary"])

    def test_conflicting_duplicate_withholds_field_and_creates_review(self):
        changed = dict(self.row, comb08="33")
        snapshot, _, review = update.publish(
            self.seed, {}, [self.row, changed], [], "2026-11-30T10:17:00Z"
        )
        self.assertEqual(len(snapshot["versions"]), 1)
        self.assertNotIn("EPA combined fuel economy", snapshot["versions"][0]["specifications"])
        self.assertEqual(review[0]["field"], "EPA combined fuel economy")

    def test_unapproved_proposal_stays_private(self):
        proposal = {"id": "classic", "decision": "pending", "version": {"id": "archive/classic"}}
        snapshot, _, review = update.publish(
            self.seed, {}, [], [proposal], "2026-11-30T10:17:00Z"
        )
        self.assertFalse(snapshot["versions"])
        self.assertEqual(review[0]["id"], "classic")

    def test_resolution_applies_only_to_reviewed_claims(self):
        first, state, _ = update.publish(self.seed, {}, [self.row], [], "2026-11-29T10:17:00Z")
        conflicting = dict(self.row, comb08="34")
        cited = {"title": "Review source", "url": "https://www.fueleconomy.gov/feg/ws/", "scope": "Fixture"}
        resolution = {"id": "epa/12345", "field": "EPA combined fuel economy",
                      "claims": ["35 mpg (US)", "34 mpg (US)"], "value": "34 mpg (US)", "source": cited}
        resolved, state, review = update.publish(
            first, state, [self.row, conflicting], [], "2026-11-30T10:17:00Z", [resolution]
        )
        self.assertFalse(review)
        self.assertIn(cited, resolved["versions"][0]["sources"])
        self.assertEqual(resolved["versions"][0]["specifications"]["EPA combined fuel economy"], "34 mpg (US)")
        next_result, _, review = update.publish(
            resolved, state, [self.row, dict(conflicting, comb08="33")], [], "2026-12-01T10:17:00Z", [resolution]
        )
        self.assertTrue(review)
        self.assertNotIn("EPA combined fuel economy", next_result["versions"][0]["specifications"])


if __name__ == "__main__":
    unittest.main()
