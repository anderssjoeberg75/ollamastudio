"""The shipped systemd unit must not run the web UI as root (issue #120)."""
import configparser
import os
import unittest

UNIT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "ollama-studio-web.service")


def _service_section():
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    with open(UNIT, encoding="utf-8") as f:
        parser.read_string(f.read())
    return parser["Service"]


class ServiceHardeningTests(unittest.TestCase):
    def test_runs_as_dedicated_unprivileged_user(self):
        user = _service_section().get("User", "").strip()
        self.assertTrue(user, "User= must be set")
        self.assertNotEqual(user, "root")

    def test_sandboxing_directives_are_enabled(self):
        service = _service_section()
        self.assertEqual(service.get("NoNewPrivileges"), "yes")
        self.assertEqual(service.get("PrivateTmp"), "yes")
        self.assertIn(service.get("ProtectSystem"), ("full", "strict"))


if __name__ == "__main__":
    unittest.main()
