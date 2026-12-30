"""A01. Exercise the same source checks as CI on temporary, deliberately broken copies."""
from pathlib import Path
import tempfile
import unittest

from layer_guard import check, inspect_sources, runtime_closure


class DependencyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.layers = {"read": "application", "page": "entry",
                       "wsl": "adapter", "scheduler": "adapter"}
        for name in self.layers:
            self.put(name + ".py", "")

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_forbidden_dependencies_including_lazy_imports(self):
        for source, dest in (("read", "wsl"), ("page", "scheduler"), ("read", "sqlite3")):
            for pattern in ("import {d}", "def query():\n    from {d} import run",
                            "import importlib as lib\ndef query():\n    lib.import_module('{d}')"):
                with self.subTest(source=source, dest=dest, pattern=pattern):
                    self.put(source + ".py", pattern.format(d=dest))
                    with self.assertRaisesRegex(ValueError, source + " -> " + dest):
                        check(inspect_sources(self.root), self.layers, [], [], set())
                    self.put(source + ".py", "")

    def test_script_only_composition_is_exact_and_frozen(self):
        self.layers.update(nmrflow="application", workflow_cli="host")
        self.put("workflow_cli.py", "def launch(): pass")
        code = "if __name__ == '__main__':\n    from workflow_cli import launch\n    launch()"
        self.put("nmrflow.py", code)
        info = inspect_sources(self.root)
        check(info, self.layers, [], [], set())
        with self.assertRaisesRegex(ValueError, "workflow_cli.py"):
            runtime_closure(info, {"nmrflow.py"})
        for bad in (code.replace("==", "!="), code + "\n    launch()", "import workflow_cli\n" + code,
                    "def run():\n    import workflow_cli\n" + code):
            self.put("nmrflow.py", bad)
            with self.assertRaisesRegex(ValueError, "nmrflow -> workflow_cli"):
                check(inspect_sources(self.root), self.layers, [], [], set())

    def test_unclassified_module_and_unreviewed_dynamic_loader(self):
        self.put("addon/__init__.py", "")
        with self.assertRaisesRegex(ValueError, "unclassified.*addon"):
            check(inspect_sources(self.root), self.layers, [], [], set())
        self.layers["addon"] = "domain"
        self.put("read.py", "def load(name): return __import__(name)")
        with self.assertRaisesRegex(ValueError, "dynamic"):
            check(inspect_sources(self.root), self.layers, [], [], set())

    def test_page_cannot_invoke_scheduler_directly(self):
        for call in ("import os as system\nsystem.system('qstat -f')",
                     "from subprocess import run as dispatch\ndef submit(): dispatch(['qsub', 'sample'])",
                     "def cancel():\n    from os import popen\n    popen('qdel 1')"):
            self.put("page.py", call)
            with self.subTest(call=call), self.assertRaisesRegex(ValueError, "page -> q"):
                check(inspect_sources(self.root), self.layers, [], [], set())

    def test_status_text_and_tool_lookup_are_not_process_launches(self):
        self.put("page.py", "import shutil\nprint('qstat unavailable')\nshutil.which('qstat')")
        check(inspect_sources(self.root), self.layers, [], [], set())

    def test_namespace_packages_need_explicit_layers_and_runtime_files(self):
        self.put("app/queries/fetch.py", "def lazy():\n    import wsl")
        self.put("read.py", "from app.queries import fetch")
        info = inspect_sources(self.root)
        with self.assertRaisesRegex(ValueError, "unclassified.*app.queries.fetch"):
            check(info, self.layers, [], [], set())
        self.layers["app.queries.fetch"] = "application"
        with self.assertRaisesRegex(ValueError, "app.queries.fetch -> wsl"):
            check(info, self.layers, [], [], set())
        with self.assertRaisesRegex(ValueError, "app/queries/fetch.py"):
            runtime_closure(info, {"read.py"})

    def test_expiry_and_new_cycle_even_with_exception(self):
        edge = dict(source="read", target="wsl", owner="platform", reason="bridge",
                    remove="A05", expires="A05")
        self.put("read.py", "def query():\n    import wsl")
        info = inspect_sources(self.root)
        check(info, self.layers, [edge], [], set())
        with self.assertRaisesRegex(ValueError, "expired"):
            check(info, self.layers, [edge], [], {"A05"})
        self.put("wsl.py", "import read")
        with self.assertRaisesRegex(ValueError, "cycle"):
            check(inspect_sources(self.root), self.layers, [edge], [], set())

    def test_relative_imports_and_lazy_runtime_paths(self):
        self.put("tools_pkg/__init__.py", "from . import settings")
        self.put("tools_pkg/settings.py", "")
        self.put("tools_pkg/sub/__init__.py", "")
        self.put("tools_pkg/sub/query.py",
                 "def load():\n    from .. import settings\n    from .leaf import lookup")
        self.put("tools_pkg/sub/leaf.py", "def lookup(): pass")
        self.put("read.py", "from tools_pkg.sub import query")
        info = inspect_sources(self.root)
        files = {"read.py", "tools_pkg/__init__.py", "tools_pkg/settings.py",
                 "tools_pkg/sub/__init__.py", "tools_pkg/sub/query.py", "tools_pkg/sub/leaf.py"}
        runtime_closure(info, files)
        for path in files - {"read.py"}:
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, path):
                runtime_closure(info, files - {path})
