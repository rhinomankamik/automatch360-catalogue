import unittest

import update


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
