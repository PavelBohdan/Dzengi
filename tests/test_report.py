import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import report


class ActiveSymbolsTests(unittest.TestCase):
    def test_environment_symbols_extend_configured_symbols(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            config_path.write_text(
                json.dumps({"symbols": ["XRP%2FUSD"]}),
                encoding="utf-8",
            )
            with (
                patch.object(report, "BASE_DIR", Path(directory)),
                patch.dict(os.environ, {"DZENGI_SYMBOLS": "ARQQ,XRP/USD"}),
            ):
                symbols = report.active_symbols()

        self.assertEqual(symbols, {"XRP/USD", "ARQQ"})


if __name__ == "__main__":
    unittest.main()
