import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app


class ScopeValidationTests(unittest.TestCase):
    def test_caba_request_rejects_moron_and_unknown_city(self):
        items = [
            app.Prospect(business_name="Cafe Palermo", city="CABA — Palermo"),
            app.Prospect(business_name="Cafe Moron", city="Morón, Buenos Aires"),
            app.Prospect(business_name="Cafe Unknown", city=None),
        ]
        result = app.validate_scope(items, "Cafeterías de CABA")
        self.assertEqual([p.business_name for p in result], ["Cafe Palermo"])

    def test_non_caba_query_keeps_results(self):
        items = [app.Prospect(business_name="Cafe Moron", city="Morón")]
        self.assertEqual(len(app.validate_scope(items, "Cafeterías de Morón")), 1)


class SearchIsolationTests(unittest.TestCase):
    def test_results_are_associated_with_their_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "prospects.sqlite3"
            with patch.object(app, "DATA_DIR", Path(tmp)), patch.object(app, "DB_PATH", db):
                app.init_db()
                import sqlite3
                with sqlite3.connect(db) as conn:
                    conn.executemany(
                        """INSERT INTO search_jobs
                           (id,query,requested,status,created_at,updated_at)
                           VALUES (?,?,1,'completed','2026-01-01','2026-01-01')""",
                        [("job-a", "Cafés CABA", 1, "completed", "2026-01-01", "2026-01-01"), ("job-b", "Dentistas CABA", 1, "completed", "2026-01-01", "2026-01-01")]
                    )
                cafe = app.Prospect(
                    business_name="Cafe Uno", category="Cafetería", city="CABA — Palermo",
                    source_url="https://example.com/cafe"
                )
                dentist = app.Prospect(
                    business_name="Clinica Dos", category="Odontología", city="CABA — Belgrano",
                    source_url="https://example.com/clinica"
                )
                app.save_prospects([cafe], "job-a")
                app.save_prospects([dentist], "job-b")
                self.assertEqual([p["business_name"] for p in app.get_prospects(job_id="job-a")], ["Cafe Uno"])
                self.assertEqual([p["business_name"] for p in app.get_prospects(job_id="job-b")], ["Clinica Dos"])


if __name__ == "__main__":
    unittest.main()
