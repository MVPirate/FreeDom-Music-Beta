import asyncio
import unittest

from backend.import_queue import ImportQueue


class ImportQueueTest(unittest.TestCase):
    def test_small_import_interrupts_large_only_after_running_tasks_finish(self):
        queue = ImportQueue(5, small_limit=3)
        large = queue.submit(range(20), label="large")
        self.assertEqual([queue.get_nowait() for _ in range(5)], list(range(5)))
        first = queue.submit(["a", "b", "c"], label="first")
        second = queue.submit(["d"], label="second")
        self.assertEqual(queue.estimate(second)[0], 3)

        for _ in range(4):
            queue.task_done()
            with self.assertRaises(asyncio.QueueEmpty):
                queue.get_nowait()
        queue.task_done()
        self.assertEqual([queue.get_nowait() for _ in range(3)], ["a", "b", "c"])
        self.assertIs(queue.active, first)
        with self.assertRaises(asyncio.QueueEmpty):
            queue.get_nowait()
        for _ in range(3):
            queue.task_done()
        self.assertEqual(queue.get_nowait(), "d")
        queue.task_done()
        self.assertEqual(queue.get_nowait(), 5)
        self.assertIs(queue.active, large)

    def test_five_high_priority_imports_give_oldest_large_a_turn(self):
        queue = ImportQueue(5)
        first = queue.submit(range(12))
        second = queue.submit(range(100, 112))
        for i in range(7):
            queue.submit([f"small {i}"])
        self.assertEqual(queue.estimate(first)[0], 6)
        for i in range(5):
            self.assertEqual(queue.get_nowait(), f"small {i}")
            queue.task_done()
        self.assertEqual([queue.get_nowait() for _ in range(5)], list(range(5)))
        self.assertIs(queue.active, first)
        with self.assertRaises(asyncio.QueueEmpty):
            queue.get_nowait()
        for _ in range(5):
            queue.task_done()
        for i in range(5, 7):
            self.assertEqual(queue.get_nowait(), f"small {i}")
            queue.task_done()
        for i in range(5, 12):
            self.assertEqual(queue.get_nowait(), i)
            queue.task_done()
        self.assertEqual(queue.get_nowait(), 100)
        self.assertIs(queue.active, second)

    def test_ordered_import_and_sweeper_share_scheduler(self):
        queue = ImportQueue(5)
        queue.submit(["first like", "second like"], ordered=True)
        queue.put_nowait({"sweeper_retry": {"track_id": 41}})
        self.assertEqual(queue.get_nowait(), "first like")
        with self.assertRaises(asyncio.QueueEmpty):
            queue.get_nowait()
        queue.task_done()
        self.assertEqual(queue.get_nowait(), "second like")
        queue.task_done()
        self.assertEqual(queue.get_nowait(), {"sweeper_retry": {"track_id": 41}})
        queue.task_done()
        self.assertEqual(queue.snapshot(), [])
