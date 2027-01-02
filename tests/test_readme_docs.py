from pathlib import Path
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestReadmeDocs(unittest.TestCase):
    def test_readme_has_no_removed_pentest_references(self):
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        for forbidden in (
            "pentest_authorized",
            "PENTEST_ALLOW_PRIVATE",
            "External pentest",
            "5b.",
            "fas 5b",
        ):
            self.assertNotIn(
                forbidden.lower(),
                readme.lower(),
                f"README.md still references removed pentest feature: {forbidden!r}",
            )

    def test_harness_engine_docstring_has_no_phase_5b(self):
        engine = (REPO_ROOT / "studio" / "harness" / "engine.py").read_text(encoding="utf-8")
        self.assertNotIn("5b.", engine)
        self.assertNotIn("External Pentest", engine)


if __name__ == "__main__":
    unittest.main()
