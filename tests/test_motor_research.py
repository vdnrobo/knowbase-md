import csv
import json
from pathlib import Path
import tempfile
import unittest

import motor_research
import test_category_pages


def measurements():
    rows = []
    for frequency in (100, 250, 500, 1000, 2000, 5000):
        for mode in ("FWD", "INV_HIGH"):
            for pwm in range(10, 251, 10):
                for wheel in ("L", "R"):
                    ticks = pwm * 4 if mode == "FWD" else -(255 - pwm) * 4
                    if mode == "FWD" and wheel == "R" and frequency == 100 and pwm in (10, 20):
                        ticks = -57 if pwm == 10 else -100
                    rows.append(dict(mode=mode, wheel=wheel, freq_hz=frequency, cmd=pwm if mode == "FWD" else -pwm,
                                     pwm_duty=pwm, duration_ms=1000, ticks=ticks, ticks_per_sec=float(ticks)))
    return rows


def write_csv(root, rows, fields=motor_research.FIELDS):
    path = root / "02-BOOBA" / "files" / motor_research.CSV_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as source:
        writer = csv.DictWriter(source, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    return path


class MotorDataTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.rows = measurements()

    def test_full_sweep_and_original_signed_values(self):
        write_csv(self.root, self.rows)
        data = motor_research.load_data(self.root)
        self.assertEqual(data["count"], 600)
        self.assertEqual(len(data["series"]), 24)
        self.assertEqual(data["durations"], [1000])
        self.assertEqual(data["frequencies"], [100, 250, 500, 1000, 2000, 5000])
        self.assertEqual(data["unexpected_signs"], 2)
        for series in data["series"]:
            self.assertEqual(len(series["points"]), 25)
            pwm = list(range(10, 251, 10))
            self.assertEqual([r["pwm_duty"] for r in series["points"]], pwm if series['mode'] == 'FWD' else pwm[::-1])
            self.assertEqual([r["effective_pwm"] for r in series["points"]], pwm if series['mode'] == 'FWD' else list(range(5, 246, 10)))
        right = next(s for s in data["series"] if s["id"] == "FWD:R:100")
        self.assertEqual([r["ticks_per_sec"] for r in right["points"][:2]], [-57., -100.])
        inverse = next(s for s in data["series"] if s["id"] == "INV_HIGH:L:100")
        self.assertLess(inverse["points"][0]["ticks_per_sec"], 0)

    def test_inverse_pwm_is_transformed_without_modifying_source_measurements(self):
        rows = [dict(self.rows[0], mode=mode, pwm_duty=pwm, ticks=-100 if mode == 'INV_HIGH' else 100,
                     ticks_per_sec=-100. if mode == 'INV_HIGH' else 100.)
                for mode in ('FWD', 'INV_HIGH') for pwm in (0, 64, 255)]
        path = write_csv(self.root, rows)
        before = path.read_bytes()
        data = motor_research.load_data(self.root)
        self.assertEqual(path.read_bytes(), before)
        originals = {(r['mode'], r['pwm_duty']): r for r in rows}
        for series in data['series']:
            self.assertEqual([r['effective_pwm'] for r in series['points']], sorted(r['effective_pwm'] for r in series['points']))
            for point in series['points']:
                original = originals[(point['mode'], point['pwm_duty'])]
                self.assertEqual({field: point[field] for field in motor_research.FIELDS}, original)
                self.assertEqual(point['effective_pwm'], 255 - original['pwm_duty'] if series['mode'] == 'INV_HIGH' else original['pwm_duty'])

    def test_uses_duration_instead_of_assuming_one_second(self):
        row = dict(self.rows[0], duration_ms=500, ticks=25, ticks_per_sec=50.)
        write_csv(self.root, [row])
        data = motor_research.load_data(self.root)
        self.assertEqual(data["series"][0]["points"][0]["ticks_per_sec"], 50.)

    def test_invalid_values_and_signs_are_not_silently_normalized(self):
        for change in ({"mode": "<script>"}, {"wheel": "other"}, {"freq_hz": 0},
                       {"duration_ms": 0}, {"pwm_duty": 256}, {"cmd": -256},
                       {"ticks_per_sec": float("nan")}, {"ticks_per_sec": float("inf")},
                       {"ticks_per_sec": 123}, {"ticks": "bad"}):
            with self.subTest(change=change):
                write_csv(self.root, [dict(self.rows[0], **change)])
                with self.assertRaises(ValueError):
                    motor_research.load_data(self.root)

    def test_duplicates_empty_missing_and_bad_columns(self):
        with self.assertRaises(OSError):
            motor_research.load_data(self.root)
        for rows in ([], [self.rows[0], self.rows[0]]):
            write_csv(self.root, rows)
            with self.assertRaises(ValueError):
                motor_research.load_data(self.root)
        path = write_csv(self.root, [])
        path.write_text("wrong,columns\n1,2\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            motor_research.load_data(self.root)

    def test_safe_json_and_page_resources(self):
        raw = {"text": "</script><img src=x>&"}
        encoded = motor_research.json_script(raw)
        self.assertNotIn("<", encoded)
        self.assertEqual(json.loads(encoded), raw)
        write_csv(self.root, self.rows)
        page = motor_research.render(motor_research.load_data(self.root))
        self.assertIn('type="application/json"', page)
        self.assertIn('type="importmap"', page)
        self.assertIn('/static/motor-research.js', page)
        self.assertIn('/02-BOOBA/files/motor_inv_high_sweep.csv', page)
        self.assertIn('<noscript>', page)
        self.assertIn('data-export-png hidden', page)
        self.assertIn('255 − pwm_duty', page)


class MotorPageTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_category_pages.CategoryPageTests('test_loaded_categories_have_urls')
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.root = Path(self.fixture.directory.name) / "articles"

    def test_route_and_other_pages_do_not_load_graph_dependencies(self):
        write_csv(self.root, measurements())
        status, headers, body = self.fixture.request(motor_research.ROUTE)
        self.assertEqual(status, 200)
        self.assertIn('class="container article-container research-container"', body)
        self.assertIn('/static/motor-research.css', body)
        self.assertIn('motor-research-data', body)
        self.assertIn('site-theme', body)
        self.assertIn('site-footer', body)
        self.assertIn('site_visitor=', headers.get('Set-Cookie', ''))
        for path in ('/', '/categories/01-course', '/01-course/00-intro', '/authors', '/missing'):
            _, _, html = self.fixture.request(path)
            self.assertNotIn('/static/motor-research.js', html)
            self.assertNotIn('/static/motor-research.css', html)

    def test_missing_and_invalid_data_show_503_not_a_broken_canvas(self):
        for exists in (False, True):
            if exists:
                write_csv(self.root, [dict(measurements()[0], duration_ms=0)])
            status, headers, body = self.fixture.request(motor_research.ROUTE)
            self.assertEqual(status, 503)
            self.assertIn('role="alert"', body)
            self.assertNotIn('motor-research-data', body)
            self.assertNotIn('site_visitor=', headers.get('Set-Cookie', ''))
            self.assertEqual(self.fixture.request('/')[0], 200)


if __name__ == '__main__':
    unittest.main()
