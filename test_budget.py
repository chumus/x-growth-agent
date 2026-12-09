import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import budget


class SpendingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name)/"usage.sqlite3"

    def test_concurrent_workers_share_cap_and_persist_uncertain_requests(self):
        def attempt(_):
            try:
                return budget.reserve(self.db,1000,"不同工作线程")
            except budget.BudgetError:
                return None
        with ThreadPoolExecutor(max_workers=8) as workers:
            tickets = [t for t in workers.map(attempt,range(8)) if t]
        self.assertEqual(len(tickets),5)
        self.assertEqual(budget.status(self.db)["pending_mills"],5000)
        budget.settle(self.db,tickets[0],5)
        self.assertEqual(budget.status(self.db)["used_mills"],4005)
        with self.assertRaises(budget.BudgetError):
            budget.settle(self.db,tickets[0],0)
        with self.assertRaises(budget.BudgetError):
            budget.reserve(self.db,996,"超额",cap_mills=100000)

    def test_month_boundary_cannot_reset_a_rolling_limit(self):
        with patch("budget.time.time",return_value=1800000000):
            ticket = budget.reserve(self.db,5000,"跨月")
            budget.settle(self.db,ticket,5000)
        with patch("budget.time.time",return_value=1800000000+86400*30):
            with self.assertRaises(budget.BudgetError):
                budget.reserve(self.db,1,"提前读取")
        with patch("budget.time.time",return_value=1800000000+86400*31+1):
            self.assertEqual(budget.status(self.db)["used_mills"],0)
