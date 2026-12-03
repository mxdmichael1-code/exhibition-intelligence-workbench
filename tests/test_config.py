import os
import tempfile
import unittest
from pathlib import Path

from exhibition_intel.config import load_env_file


class EnvironmentFileTest(unittest.TestCase):
    def test_loads_values_without_shell_evaluation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text('TEST_RESEARCH_VALUE="plain value"\nTEST_RESEARCH_LITERAL=$(unsafe)\n', encoding="utf-8")
            try:
                load_env_file(str(path), override=True)
                self.assertEqual(os.environ["TEST_RESEARCH_VALUE"], "plain value")
                self.assertEqual(os.environ["TEST_RESEARCH_LITERAL"], "$(unsafe)")
            finally:
                os.environ.pop("TEST_RESEARCH_VALUE", None)
                os.environ.pop("TEST_RESEARCH_LITERAL", None)


if __name__ == "__main__":
    unittest.main()
