import base64
import csv
import io
import json
import unittest
from lab import run


def call(text, format="json", fields=None, **other):
    return run({"text": text,"files":[],"options":{"format":format,"fields":fields or ["example_field"],**other}})


class Redactor(unittest.TestCase):
    def test_nested_json_case_and_output_notice(self):
        out = call('{"Example_Field":"example-private","keep":[{"example_field":123,"note":"safe"}]}')
        self.assertEqual(json.loads(out["artifact"]["text"]),
                         {"Example_Field":"[REDACTED]","keep":[{"example_field":"[REDACTED]","note":"safe"}]})
        self.assertNotIn("example-private", json.dumps(out))
        self.assertEqual(out["summary"]["fields_changed"], {"example_field":2})

    def test_json_lines_delete_and_unmatched_case_sensitive(self):
        out = call('{"Example_Field":1}\n{"example_field":2,"status":"ok"}', "jsonl",
                   case_sensitive=True, mode="delete")
        self.assertEqual([json.loads(s) for s in out["artifact"]["text"].splitlines()], [{"Example_Field":1},{"status":"ok"}])
        self.assertEqual(call('{"Other":1}')["summary"]["fields_not_found"], ["example_field"])

    def test_csv_delete_multiline_and_neutralize_formula(self):
        out = call('id,example_field,note\n1,"a,b","line one\nline two"\n2,e,=2+3\n', "csv", mode="delete")
        rows = list(csv.DictReader(io.StringIO(out["artifact"]["text"])))
        self.assertEqual(rows,[{"id":"1","note":"line one\nline two"},{"id":"2","note":"'=2+3"}])
        self.assertEqual(out["summary"]["fields_changed"], {"example_field":2})

    def test_invalid_inputs_without_echo(self):
        for raw in ('{"example_field":1,"example_field":2}', '{"example_field":NaN}'):
            with self.assertRaisesRegex(ValueError, "Invalid JSON"):
                call(raw)
        with self.assertRaisesRegex(ValueError, "every CSV column"):
            call("example_field\nvalue\n","csv",mode="delete")
        with self.assertRaisesRegex(ValueError, "header width"):
            call("example_field,other\nvalue\n","csv")

    def test_base64_file(self):
        src = base64.b64encode(b'{"example_field": "synthetic"}').decode()
        out = run({"text":"","files":[{"name":"export.json","base64":src}],
                   "options":{"format":"json","fields":["example_field"]}})
        self.assertNotIn("synthetic", json.dumps(out))
