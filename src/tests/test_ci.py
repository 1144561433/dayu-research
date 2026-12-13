import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src import ci


class SchemaChecks(unittest.TestCase):
    def test_rejects_ambiguous_schema_before_validating_samples(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(ci, "ROOT", Path(tmp)), patch.object(ci, "run") as run:
            target = Path(tmp) / "schemas/test.schema.json"
            target.parent.mkdir()
            for value in ('{"type":"bogus","type":"object"}', '{"default":NaN}'):
                target.write_text(value)
                with self.assertRaises(ValueError):
                    ci.check_schemas()
            run.assert_not_called()
