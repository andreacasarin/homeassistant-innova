"""Check the development dependency against the integration manifest."""

from importlib.metadata import distribution
import json
from pathlib import Path
from unittest import TestCase

from homeassistant.util.package import is_installed


class TestDependency(TestCase):
    def test_manifest_and_tests_use_the_same_client(self):
        root = Path(__file__).resolve().parents[1]
        manifest = json.loads(
            (root / "custom_components/innova/manifest.json").read_text()
        )
        (requirement,) = manifest["requirements"]
        self.assertIn(requirement, (root / "requirements.txt").read_text().splitlines())
        self.assertTrue(is_installed(requirement))
        if requirement.startswith("https://"):
            source = distribution("innova-controls").read_text("direct_url.json")
            self.assertIsNotNone(source, "Refresh the client from requirements.txt")
            self.assertEqual(
                json.loads(source)["url"],
                requirement.split("#")[0],
                "Refresh the client as described in README.md",
            )
