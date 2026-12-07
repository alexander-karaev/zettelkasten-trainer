import threading
import unittest

from services.trainer.ids import new_id, parse_id


class IdTests(unittest.TestCase):
    # Ensures generated IDs are valid UUIDv7 strings.
    def test_new_id_returns_uuid7(self):
        identifier = parse_id(new_id())

        self.assertEqual(identifier.version, 7)
        self.assertEqual(identifier.variant, "specified in RFC 4122")

    # Ensures the ID wrapper preserves UUIDv7's useful chronological ordering.
    def test_new_ids_are_monotonic_in_generation_order(self):
        identifiers = [new_id() for _ in range(1000)]

        self.assertEqual(identifiers, sorted(identifiers))

    # Stress-tests practical uniqueness through the shared thread-safe wrapper.
    def test_new_ids_are_unique_across_threads(self):
        identifiers = []
        lock = threading.Lock()

        def generate_batch():
            batch = [new_id() for _ in range(250)]
            with lock:
                identifiers.extend(batch)

        threads = [threading.Thread(target=generate_batch) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(len(identifiers), 2000)
        self.assertEqual(len(set(identifiers)), 2000)


if __name__ == "__main__":
    unittest.main()
