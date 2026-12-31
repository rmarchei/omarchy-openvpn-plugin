"""Guard text bindings in the widget, including on CI without a running shell."""

from pathlib import Path
import re
import unittest

PANEL = (Path(__file__).parents[1] / "Panel.qml").read_text()


class PanelTextTests(unittest.TestCase):
    def test_text_items_are_explicitly_plain(self):
        # A filename such as <img src='x'> can reach a label via a profile,
        # a configuration error, or a backend message.
        items = re.findall(r"^([ \t]*)(?:component \w+: )?Text \{(.*?)^\1}", PANEL, re.MULTILINE | re.DOTALL)
        self.assertTrue(items)
        for _, body in items:
            self.assertIn("textFormat: Text.PlainText", body)

    def test_shared_labels_neutralize_profile_markup(self):
        self.assertIn('replace(/</g, "\u2039")', PANEL)
        self.assertIn('replace(/>/g, "\u203a")', PANEL)
        for field in ("profile.name", "profileItem.modelData.relativePath", "root.editName.toUpperCase()"):
            self.assertIn(f"sharedLabel({field})", PANEL)
