import unittest

from services.trainer.org_metadata import (
    content_hash,
    extract_node_id,
    extract_outgoing_links,
    extract_title,
)


class OrgMetadataTests(unittest.TestCase):
    def test_extracts_id_from_a_properties_drawer(self):
        text = ":PROPERTIES:\n:ID:       550e8400-e29b-41d4-a716-446655440000\n:END:\n#+title: Bellman equations\n"
        self.assertEqual(extract_node_id(text), "550e8400-e29b-41d4-a716-446655440000")

    def test_no_id_present_returns_none(self):
        self.assertIsNone(extract_node_id("#+title: Just a plain org file\n\nSome text.\n"))

    def test_extracts_title_directive(self):
        text = ":PROPERTIES:\n:ID: abc\n:END:\n#+title: Policy Gradients\n\nBody text.\n"
        self.assertEqual(extract_title(text, fallback="fallback.org"), "Policy Gradients")

    def test_missing_title_falls_back(self):
        self.assertEqual(extract_title("no directive here", fallback="fallback.org"), "fallback.org")

    def test_extracts_distinct_outgoing_links_in_order(self):
        text = (
            "See [[id:node-a][Node A]] and also [[id:node-b]].\n"
            "Referenced again: [[id:node-a][Node A again]].\n"
        )
        self.assertEqual(extract_outgoing_links(text), ["node-a", "node-b"])

    def test_no_links_returns_empty_list(self):
        self.assertEqual(extract_outgoing_links("Just prose, no links."), [])

    def test_content_hash_is_stable_and_sensitive_to_changes(self):
        self.assertEqual(content_hash("same text"), content_hash("same text"))
        self.assertNotEqual(content_hash("same text"), content_hash("different text"))


if __name__ == "__main__":
    unittest.main()
