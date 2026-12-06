"""Build a source-based hierarchy of an installed Python package."""

import ast
from importlib.machinery import PathFinder
from importlib.util import resolve_name
from pathlib import Path
import tokenize


FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def find_package(name):
    """Find a dotted module without importing it or its parents."""
    if not all(part.isidentifier() for part in name.split(".")):
        raise ValueError(f"Expected a Python import name, got {name!r}")
    search_locations = None
    parts = name.split(".")
    for length in range(1, len(parts) + 1):
        prefix = ".".join(parts[:length])
        spec = PathFinder.find_spec(prefix, search_locations)
        if spec is None:
            raise ValueError(f"Cannot find {prefix!r} in this Python environment")
        search_locations = spec.submodule_search_locations
        if search_locations is None and length < len(parts):
            raise ValueError(f"{prefix!r} is a module and has no submodules")
    return spec


def source_modules(name, spec):
    locations = spec.submodule_search_locations
    if locations is None:
        yield name, Path(spec.origin) if spec.origin else None
        return

    sources = {name: None}
    for location in locations:
        root = Path(location)
        for path in sorted(root.rglob("*.py*")):
            if path.suffix not in {".py", ".pyi"}:
                continue
            parts = list(path.relative_to(root).with_suffix("").parts)
            if parts[-1] == "__init__":
                parts.pop()
            if not all(part.isidentifier() for part in parts):
                continue
            for length in range(1, len(parts)):
                parent = ".".join([name, *parts[:length]])
                sources.setdefault(parent, None)
            module = ".".join([name, *parts])
            previous = sources.get(module)
            if previous is None or (previous.suffix == ".pyi" and path.suffix == ".py"):
                sources[module] = path
    yield from sorted(sources.items())


def bindings(body):
    """Include declarations behind module/class conditionals such as TYPE_CHECKING."""
    for node in body:
        if isinstance(node, ast.If):
            yield from bindings(node.body)
            yield from bindings(node.orelse)
        elif isinstance(node, ast.Try):
            yield from bindings(node.body)
            for handler in node.handlers:
                yield from bindings(handler.body)
            yield from bindings(node.orelse)
            yield from bindings(node.finalbody)
        else:
            yield node


def annotation_text(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return ast.unparse(node) if node is not None else None


def callable_metadata(node):
    returns = annotation_text(node.returns)
    return {
        "signature": f"({ast.unparse(node.args)})" + (f" -> {returns}" if returns else ""),
        "return_annotation": returns,
        "async": isinstance(node, ast.AsyncFunctionDef),
    }


def read_class(node, qualified_name, classes, module):
    record = {
        "module": module,
        "bases": [{"annotation": ast.unparse(base)} for base in node.bases],
        "methods": {},
        "properties": {},
        "attributes": {},
        "classes": {},
    }
    classes[qualified_name] = record
    for member in bindings(node.body):
        if isinstance(member, FUNCTIONS):
            decorators = {ast.unparse(decorator) for decorator in member.decorator_list}
            if any(name.endswith((".setter", ".deleter")) for name in decorators):
                continue
            prop = any(name.rsplit(".", 1)[-1] in {"property", "cached_property"}
                       for name in decorators)
            section = "properties" if prop else "methods"
            record[section][member.name] = callable_metadata(member)
        elif isinstance(member, ast.ClassDef):
            nested = f"{qualified_name}.{member.name}"
            record["classes"][member.name] = nested
            read_class(member, nested, classes, module)
        else:
            read_attributes(member, record["attributes"])


def read_attributes(node, attributes):
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        attributes[node.target.id] = {"annotation": annotation_text(node.annotation)}
    elif isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Name):
                attributes[target.id] = {"annotation": None}


def read_module(tree, module, package, record, classes):
    for node in bindings(tree.body):
        if isinstance(node, ast.ClassDef):
            qualified = f"{module}.{node.name}"
            record["classes"][node.name] = qualified
            read_class(node, qualified, classes, module)
        elif isinstance(node, FUNCTIONS):
            record["functions"][node.name] = callable_metadata(node)
        elif isinstance(node, ast.Import):
            for entry in node.names:
                first = entry.name.split(".")[0]
                record["imports"][entry.asname or first] = entry.name if entry.asname else first
        elif isinstance(node, ast.ImportFrom):
            target = node.module or ""
            if node.level:
                try:
                    target = resolve_name("." * node.level + target, package)
                except ImportError:
                    continue
            for entry in node.names:
                if entry.name != "*":
                    record["imports"][entry.asname or entry.name] = f"{target}.{entry.name}"
        else:
            read_attributes(node, record["attributes"])


def class_target(annotation, module, modules, classes):
    if not annotation:
        return None
    try:
        expression = ast.parse(annotation, mode="eval").body
    except SyntaxError:
        return None
    if isinstance(expression, ast.Subscript):
        expression = expression.value
    if not isinstance(expression, (ast.Name, ast.Attribute)):
        return None

    name = ast.unparse(expression)
    first, dot, tail = name.partition(".")
    imported = modules[module]["imports"].get(first)
    candidates = [f"{module}.{name}", name]
    if imported:
        candidates.append(imported + dot + tail)

    seen = set()
    while candidates:
        candidate = candidates.pop(0)
        if candidate in seen:
            continue
        seen.add(candidate)
        if candidate in classes:
            return candidate
        parts = candidate.split(".")
        for index in range(len(parts) - 1, 0, -1):
            owner = modules.get(".".join(parts[:index]))
            if owner is not None:
                alias = owner["imports"].get(parts[index])
                if alias:
                    candidates.append(".".join([alias, *parts[index + 1:]]))
                break
    return None


def build_package_hierarchy(name):
    spec = find_package(name)
    modules = {}
    classes = {}
    for module, path in source_modules(name, spec):
        record = {
            "submodules": [],
            "classes": {},
            "functions": {},
            "attributes": {},
            "imports": {},
        }
        modules[module] = record
        if path is None:
            continue
        if path.suffix not in {".py", ".pyi"}:
            record["source_error"] = "Python source unavailable"
            continue
        try:
            with tokenize.open(path) as source:
                tree = ast.parse(source.read(), filename=str(path))
        except (OSError, SyntaxError, UnicodeError) as error:
            record["source_error"] = str(error)
            continue
        package = module if path.stem == "__init__" else module.rpartition(".")[0]
        read_module(tree, module, package, record, classes)

    for module in modules:
        parent = module.rpartition(".")[0]
        if parent in modules:
            modules[parent]["submodules"].append(module)

    for record in classes.values():
        module = record["module"]
        for base in record["bases"]:
            base["target_class"] = class_target(base["annotation"], module, modules, classes)
        for member in record["properties"].values():
            member["target_class"] = class_target(
                member["return_annotation"], module, modules, classes
            )

    return {"package": name, "modules": modules, "classes": classes}

