"""Guard text bindings in the widget, including on CI without a running shell."""

import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).parents[1]
PANEL = (ROOT / "Panel.qml").read_text()


class CatalogTests(unittest.TestCase):
    def test_all_message_keys_have_english_fallbacks(self):
        catalog = json.loads((ROOT / "i18n/en.json").read_text())
        backend = (ROOT / "scripts/openvpn-plugin").read_text()
        setup = (ROOT / "scripts/openvpn-dependencies").read_text()
        simple = set(re.findall(r'strings\.t\("([^"]+)"', PANEL))
        simple.update(re.findall(r'\btr\("([^"]+)"', backend))
        simple.update(re.findall(r"tr_string ([\w.]+)", setup))
        plural = set(re.findall(r'strings\.tn\("([^"]+)"', PANEL))
        self.assertEqual(set(catalog), simple | plural)
        for key in simple - plural:
            self.assertIsInstance(catalog[key], str)
            self.assertTrue(catalog[key].strip(), key)
        for key in plural:
            for form in ("one", "other"):
                self.assertIn("%1", catalog[key][form], key)

    def test_translations_preserve_placeholders(self):
        english = json.loads((ROOT / "i18n/en.json").read_text())
        for path in (ROOT / "i18n").glob("*.json"):
            for key, value in json.loads(path.read_text()).items():
                source = english[key]
                self.assertEqual(type(value), type(source), (path, key))
                if isinstance(source, dict):
                    source = source["other"]
                    self.assertIn("other", value)
                for text in value.values() if isinstance(value, dict) else [value]:
                    self.assertTrue(text.strip(), (path, key))
                    self.assertEqual(set(re.findall(r"%\d+", text)), set(re.findall(r"%\d+", source)), (path, key))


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
