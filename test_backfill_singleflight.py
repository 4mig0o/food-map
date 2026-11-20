import threading
import time
import unittest

import server


class BackfillSingleFlightTests(unittest.TestCase):
    """写盘后缓存失效时，界面会并发打出多个 /api/dishes/backfill。

    改造前每个请求各自跑一遍全量重算（单次 4–10 秒），互相抢 GIL，
    浏览器端实测要 54 秒；Playwright 等 30 秒就判失败。
    """

    def setUp(self):
        self._saved = server._compute_dish_backfill_report
        self.calls = 0
        self.lock = threading.Lock()

        def fake():
            with self.lock:
                self.calls += 1
                calls = self.calls
            time.sleep(0.2)
            return {"restaurants": [], "marker": calls}

        server._compute_dish_backfill_report = fake
        setattr(server.dish_backfill_report, "cached", None)

    def tearDown(self):
        server._compute_dish_backfill_report = self._saved
        setattr(server.dish_backfill_report, "cached", None)

    def test_concurrent_callers_share_one_compute(self):
        results = []
        threads = [threading.Thread(target=lambda: results.append(server.dish_backfill_report()))
                   for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(self.calls, 1, "并发请求只应触发一次重算")
        self.assertEqual(len(results), 6)
        self.assertTrue(all(item["marker"] == 1 for item in results))

    def test_second_call_is_served_from_cache(self):
        first = server.dish_backfill_report()
        second = server.dish_backfill_report()
        self.assertIs(first, second)
        self.assertEqual(self.calls, 1)


if __name__ == "__main__":
    unittest.main()
