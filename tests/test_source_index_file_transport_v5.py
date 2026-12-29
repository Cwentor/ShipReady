"""Windows-safe fixed syntax parser transport. No imported source execution."""
from __future__ import annotations
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from shipready import source_index as source


class FixedParserTransport(unittest.TestCase):
    def test_fixed_script_exact_lf_crlf_and_tamper_guard(self):
        actual=source._verified_ts_parser()
        self.assertIsNotNone(actual)
        raw=actual.read_bytes().replace(b"\r\n",b"\n")
        with TemporaryDirectory(prefix="shipready-fixed-parser-") as folder:
            package=Path(folder)/"shipready";package.mkdir()
            fixed=package/"source_index_ts.cjs"
            with patch.object(source,"__file__",str(package/"source_index.py")):
                fixed.write_bytes(raw)
                self.assertEqual(source._verified_ts_parser(),fixed)
                fixed.write_bytes(raw.replace(b"\n",b"\r\n"))
                self.assertEqual(source._verified_ts_parser(),fixed)
                fixed.write_bytes(raw.replace(b"createSourceFile",b"createWrongFile",1))
                self.assertIsNone(source._verified_ts_parser())
                fixed.unlink()
                self.assertIsNone(source._verified_ts_parser())

    def test_parser_binding_rejects_before_any_node_dispatch(self):
        with patch.object(source,"_verified_ts_parser",return_value=None), \
             patch.object(source.subprocess,"run",side_effect=AssertionError("unverified parser dispatched")):
            rows,warnings=source._scan_js([{"key":"test","path":"test.js","ext":".js","offset":0,"text":"const n=1;"}])
            self.assertEqual(rows,{})
            self.assertTrue(warnings)

    @unittest.skipUnless(shutil.which("node") and (Path(source.__file__).resolve().parent.parent/"frontend/node_modules/typescript/lib/typescript.js").is_file(),
                         "Trusted platform TypeScript parser unavailable")
    def test_real_fixed_parser_short_transport_never_executes_source(self):
        with TemporaryDirectory(prefix="shipready-fixed-parser-source-") as folder:
            side=Path(folder)/"would-execute.txt"
            script=("const fs=require('node:fs'); fs.writeFileSync("+json.dumps(str(side))+",'forbidden');\n"
                    "export function calculate(n){return n*2;}\n")
            rows,warnings=source._scan_js([{"key":"sentinel","path":"synthetic.ts","ext":".ts","offset":0,"text":script}])
            self.assertFalse(warnings,warnings)
            self.assertEqual(set(rows),{"sentinel"})
            self.assertIn("calculate",{r["name"] for r in rows["sentinel"]["symbols"]})
            self.assertFalse(side.exists())
