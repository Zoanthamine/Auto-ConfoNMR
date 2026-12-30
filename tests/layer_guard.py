"""A01 import rules. Inspect sources as data, including postponed and package imports."""
import argparse
import ast
from collections import defaultdict
import csv
from dataclasses import dataclass
from importlib.util import resolve_name
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "tests/architecture"
ALLOWED = {
    "domain": {"domain"},
    "application": {"domain", "application"},
    "entry": {"domain", "application", "entry"},
    "adapter": {"domain", "application", "adapter"},
    "host": {"domain", "application", "entry", "adapter", "host"},
}
DRIVERS = {"sqlite3", "subprocess", "socket", "paramiko", "asyncssh", "multiprocessing",
           "winreg", "requests", "fabric", "ftplib", "asyncio.subprocess", "os.system",
           "os.popen", "qsub", "qstat", "qdel"}
# Existing adapter -> application edge is ALSO scheduled for removal (V5 A05).
REMOVE = {("wsl_control", "studio_engine")}
# Script entry is frozen too, but not executed by importing the science module.
CLI = ast.parse("if __name__ == '__main__':\n    from workflow_cli import launch\n    launch()").body[0]
# Non-literal calls cannot establish a local import by inspection. Pin expression and scope.
DYNAMIC = {
    ("dp5_single", "score", "spec_from_file_location", "'goodman_dp5', upstream / 'DP5.py'"),
    ("nmrflow", "check_requirements", "import_module", "name"),
    ("nmrflow", "check_requirements", "import_module",
     "'rdkit.Chem.rdFMCS' if needed['alignment'] else 'rdkit.Chem'"),
}


@dataclass
class Sources:
    paths: dict
    direct: dict
    static: dict
    imports: dict
    dynamic: list
    scripts: dict

    def graph(self, imports):
        return {src: sorted(targets & self.paths.keys()) for src, targets in imports.items()}


def modules(root):
    """Include ordinary packages and importable namespace packages."""
    for path in sorted(root.glob("*.py")):
        if not path.name.startswith("test_"):
            yield path
    for folder in sorted(root.iterdir()):
        if folder.name in {"tests", "__pycache__"} or not folder.name.isidentifier() or not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*.py")):
            relative = path.relative_to(root)
            if relative.as_posix() == "profiles/v5_orca7/export_sts_schemeC_profile.py":
                continue  # Standalone coefficient conversion script, outside the application.
            if all(part.isidentifier() for part in relative.with_suffix("").parts):
                yield path


def dependencies(tree, package, local):
    """Yield (node, name), resolving import aliases, package initializers and relative paths."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node, alias.name
        if isinstance(node, ast.ImportFrom):
            name = resolve_name("." * node.level + (node.module or ""), package)
            yield node, name
            for alias in node.names:
                child = name + "." + alias.name
                if child in local or child in DRIVERS:
                    yield node, child


def command_calls(tree):
    """Inspect launch arguments only, never diagnostics or executable discovery."""
    launchers = {"subprocess": {"run", "Popen", "call", "check_call", "check_output", "getoutput",
                                "getstatusoutput"},
                 "os": {"system", "popen"}, "asyncio": {"create_subprocess_exec", "create_subprocess_shell"}}
    modules = {}
    functions = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update({a.asname or a.name: a.name for a in node.names if a.name in launchers})
        elif isinstance(node, ast.ImportFrom) and node.module in launchers:
            functions.update({a.asname or a.name: (node.module, a.name) for a in node.names})
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            module, name = modules.get(node.func.value.id), node.func.attr
        elif isinstance(node.func, ast.Name) and node.func.id in functions:
            module, name = functions[node.func.id]
        else:
            continue
        if name not in launchers.get(module, ()):
            continue
        if module == "os":
            yield "os." + name
        if not node.args:
            continue
        arg = node.args[0]
        if isinstance(arg, (ast.List, ast.Tuple)) and arg.elts:
            arg = arg.elts[0]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            match = re.match(r"^(?:\S*/)?(qsub|qstat|qdel)(?:\s|$)", arg.value)
            if match:
                yield match[1]
        elif isinstance(arg, ast.Name) and arg.id in {"qsub", "qstat", "qdel"}:
            yield arg.id


def dynamic_calls(tree, package):
    aliases = {key: key for key in ("import_module", "__import__", "spec_from_file_location")}
    containing = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in {"importlib", "importlib.util", "builtins"}:
            aliases.update({a.asname: a.name for a in node.names if a.name in aliases and a.asname})
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for child in ast.walk(node):
                containing[child] = node.name
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = getattr(node.func, "id", getattr(node.func, "attr", None))
        if fn not in aliases:
            continue
        fn = aliases[fn]
        arg = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == "name"), None)
        name = None
        if fn != "spec_from_file_location" and isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            name = resolve_name(arg.value, package)
        expression = ast.unparse(arg) if arg else ""
        if fn == "spec_from_file_location":
            expression = ", ".join(map(ast.unparse, node.args))
        yield containing.get(node, "<module>"), fn, expression, name


def inspect_sources(root):
    paths = {}
    for path in modules(root):
        relative = path.relative_to(root)
        name = ".".join((relative.parent if path.stem == "__init__" else relative.with_suffix("")).parts)
        if name in paths:
            raise ValueError("Ambiguous module: " + name)
        paths[name] = relative.as_posix()
    info = Sources(paths, {}, {}, {}, [], {})
    for src, path in paths.items():
        tree = ast.parse((root / path).read_bytes(), filename=path)
        package = src if path.endswith("/__init__.py") else src.rpartition(".")[0]
        direct, static = set(), set()
        boot = None
        if src == "nmrflow" and tree.body and ast.dump(tree.body[-1]) == ast.dump(CLI):
            boot = tree.body[-1].body[0]
            info.scripts[src] = {"workflow_cli"}

        def expand(name):
            parts = name.split(".")
            return {".".join(parts[:i]) for i in range(1, len(parts) + 1)} - {src}

        for node, dest in dependencies(tree, package, paths):
            if node is boot:
                continue
            static.update(expand(dest))
            if node in tree.body:
                direct.update(expand(dest))
        info.direct[src] = direct
        info.static[src] = static
        info.imports[src] = static.copy()
        info.imports[src].update(command_calls(tree))
        for context, fn, arg, dest in dynamic_calls(tree, package):
            info.dynamic.append((src, context, fn, arg, dest))
            if dest:
                info.imports[src].update(expand(dest))
    return info


def cycles(graph):
    """Group mutually reachable modules once. The graph has about 100 vertices."""
    def reachable(src):
        visited, pending = set(), [src]
        while pending:
            item = pending.pop()
            if item not in visited:
                visited.add(item)
                pending.extend(graph[item])
        return visited

    reach = {name: reachable(name) for name in graph}
    groups = {tuple(sorted(dst for dst in targets if src in reach[dst]))
              for src, targets in reach.items()}
    return sorted((list(g) for g in groups if len(g) > 1), key=lambda g: (-len(g), g))


def violations(info, layers):
    for src, deps in info.imports.items():
        for dest in sorted(deps):
            if src in {"project_console", "studio_projects"} and dest in {"qsub", "qstat", "qdel"}:
                yield src, dest
            elif dest in DRIVERS and layers[src] in {"domain", "application", "entry"}:
                yield src, dest
            elif dest in layers and (layers[dest] not in ALLOWED[layers[src]] or (src, dest) in REMOVE
                                     or (layers[src] == "entry" and dest == "project_console")):
                yield src, dest


def check(info, layers, exceptions, old_groups, completed):
    errors = []
    if (info.paths.keys() != layers.keys() or not set(layers.values()) <= ALLOWED.keys()):
        raise ValueError(f"unclassified or obsolete modules: {sorted(info.paths.keys() ^ layers.keys())}")
    allowed = set()
    if "A11" in completed and exceptions:
        errors.append("A11 requires an empty reverse dependency register")
    for edge in exceptions:
        pair = edge["source"], edge["target"]
        if (pair in allowed or not edge["owner"].strip() or not edge["reason"].strip()
                or any(not re.fullmatch("A(0[3-9]|1[01])", edge[key]) for key in ("remove", "expires"))):
            raise ValueError(f"Invalid exception: {edge}")
        if completed.intersection((edge["expires"], edge["remove"])):
            errors.append("expired: " + " -> ".join(pair))
        allowed.add(pair)
    for row in info.dynamic:
        if row[-1] is None and row[:-1] not in DYNAMIC:
            errors.append(f"unreviewed dynamic import: {row}")
    current = set(violations(info, layers))
    for pair in sorted(current - allowed):
        errors.append("forbidden: " + " -> ".join(pair))
    for pair in sorted(allowed - current):
        errors.append("retire obsolete exception: " + " -> ".join(pair))
    for group in cycles(info.graph(info.direct)):
        errors.append(f"top-level cycle: {group}")
    graph = info.graph(info.imports)
    for group in cycles(graph):
        if "A11" in completed and any(layers[m] == "domain" for m in group):
            errors.append(f"cycle in the computation domain: {group}")
        if len({layers[m] for m in group}) > 1:
            current_edges = {(s, t) for s in group for t in graph[s] if t in group}
            if not any(current_edges <= old for old in old_groups):
                errors.append(f"new cross-layer cycle: {group}")
    if errors:
        raise ValueError("\n".join(errors))


def runtime_closure(info, files):
    missing = set()
    for src, path in info.paths.items():
        if path not in files:
            continue
        deps = info.imports[src] | info.scripts.get(src, set())
        for dep in deps & info.paths.keys():
            if info.paths[dep] not in files:
                missing.add(info.paths[dep])
    if missing:
        raise ValueError("unfrozen dependencies: " + ", ".join(sorted(missing)))


def report(info):
    top, static, complete = (info.graph(graph) for graph in (info.direct, info.static, info.imports))
    return dict(paths=info.paths, direct=top, including_lazy=static, dynamic=info.dynamic,
                script_only={k: sorted(v) for k, v in info.scripts.items()},
                direct_edges=sum(map(len, top.values())), all_static_edges=sum(map(len, static.values())),
                nmrflow_direct=sum("nmrflow" in deps for deps in top.values()),
                nmrflow_static=sum("nmrflow" in deps for deps in static.values()),
                direct_cycles=cycles(top), static_cycles=cycles(static), full_cycles=cycles(complete))


def read_csv(name):
    with (RULES / name).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def audit(root, completed=()):
    rows = read_csv("modules.csv")
    layers = {r["module"]: r["layer"] for r in rows}
    if len(layers) != len(rows) or len({r["logical_id"] for r in rows}) != len(rows):
        raise ValueError("duplicate logical module")
    groups = defaultdict(set)
    physical = {r["logical_id"]: r["module"] for r in rows}
    for row in rows:
        if row["legacy_cycle"]:
            for target in row["legacy_targets"].split():
                groups[row["legacy_cycle"]].add((row["module"], physical[target]))
    info = inspect_sources(root)
    done = json.loads((RULES / "completed.json").read_bytes())
    check(info, layers, read_csv("exceptions.csv"), groups.values(), set(done).union(completed))
    return info


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--completed", nargs="*", default=[])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    result = audit(ROOT, args.completed)
    if args.json:
        print(json.dumps(report(result), indent=2))
    else:
        print(f"Layer rules passed for {len(result.paths)} modules.")
