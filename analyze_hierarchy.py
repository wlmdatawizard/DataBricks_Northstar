"""Rank SDK entry points and list their callable methods."""

import argparse
import ast
from collections import Counter
from functools import lru_cache
import json
from pathlib import Path
import re
import tokenize

from sdk_hierarchy import FUNCTIONS, bindings, callable_metadata, find_package


def public(name):
    return not name.startswith("_")


def entry_point_name(class_id, aliases):
    short_name = class_id.rsplit(".", 1)[-1]
    return short_name if short_name in aliases else aliases[0] if aliases else class_id


def label_entries(entries):
    labeled = {}
    for entry, display in entries:
        label = display.rsplit(".", 1)[-1]
        if label in labeled:
            label = entry["class"]
        labeled[label] = entry
    return labeled


def analyze_hierarchy(hierarchy):
    candidates, _ = analyze_reports(hierarchy)
    return candidates


def parameter_descriptions(signature, docstring):
    """Pair signature parameters with their SDK docstring descriptions."""
    documented = {}
    current = None
    for line in (docstring or "").splitlines():
        field = re.match(r":param\s+(?:\S+\s+)?(\w+):\s*(.*)", line)
        if field:
            current, description = field.groups()
            documented[current] = [description]
        elif line and not line[0].isspace():
            current = None
        elif current:
            documented[current].append(line.strip())

    def details(name):
        return {"description": " ".join(filter(None, documented.get(name, []))) or None}

    groups = {"required": {}, "optional": {}}
    try:
        args = ast.parse(f"def method{signature or ''}: pass").body[0].args
    except SyntaxError:
        if documented:
            groups["unclassified"] = {name: details(name) for name in documented}
        return groups

    positional = [*args.posonlyargs, *args.args]
    defaults = [None] * (len(positional) - len(args.defaults)) + args.defaults
    parameters = list(zip(positional, defaults))
    if parameters and parameters[0][0].arg in {"self", "cls"}:
        parameters.pop(0)
    if args.vararg:
        parameters.append((args.vararg, None))
    parameters.extend(zip(args.kwonlyargs, args.kw_defaults))
    if args.kwarg:
        parameters.append((args.kwarg, None))

    for arg, default in parameters:
        record = details(arg.arg)
        if default is not None:
            record["default"] = ast.unparse(default)
        group = "optional" if default is not None or arg in (args.vararg, args.kwarg) else "required"
        groups[group][arg.arg] = record
    return groups


def analyze_reports(hierarchy, limit=0):
    package = hierarchy["package"]
    modules = hierarchy["modules"]
    classes = hierarchy["classes"]
    root = modules[package]

    @lru_cache(maxsize=None)
    def resolve_class(name, trail=()):
        if name in classes:
            return name
        if name in trail:
            return None
        module, _, member = name.rpartition(".")
        alias = modules.get(module, {}).get("imports", {}).get(member)
        return resolve_class(alias, (*trail, name)) if alias else None

    exports = {}
    for name in root["classes"].keys() | root["imports"].keys():
        if public(name):
            target = resolve_class(f"{package}.{name}")
            if target:
                exports.setdefault(target, []).append(name)

    @lru_cache(maxsize=None)
    def lineage(class_id, trail=()):
        if class_id in trail:
            return ()
        bases = tuple(dict.fromkeys(
            base["target_class"]
            for base in classes[class_id]["bases"]
            if base.get("target_class") in classes
        ))
        parents = [lineage(base, (*trail, class_id)) for base in bases]
        sequences = [list(parent) for parent in parents if parent] + [list(bases)]
        order = [class_id]
        while pending := [sequence for sequence in sequences if sequence]:
            candidate = next(
                (sequence[0] for sequence in pending
                 if all(sequence[0] not in other[1:] for other in pending)),
                None,
            )
            if candidate is None:
                # Source exports can contain conditional or unresolved class definitions.
                return tuple(dict.fromkeys([*order, *(item for group in pending for item in group)]))
            order.append(candidate)
            for sequence in pending:
                if sequence[0] == candidate:
                    sequence.pop(0)
        return tuple(dict.fromkeys(order))

    @lru_cache(maxsize=None)
    def members(class_id, kind):
        result = {}
        for owner in reversed(lineage(class_id)):
            record = classes[owner]
            for section in ("methods", "properties", "attributes", "classes"):
                for name, member in record.get(section, {}).items():
                    if section == kind and public(name):
                        result[name] = (owner, member)
                    else:
                        result.pop(name, None)
        return result

    candidates = []
    for class_id in classes:
        aliases = sorted(exports.get(class_id, []))
        if not aliases and not all(map(public, class_id.removeprefix(package).split(".")[1:])):
            continue
        display = entry_point_name(class_id, aliases)
        direct = {(owner, name) for name, (owner, _) in members(class_id, "methods").items()}
        services = []
        indirect = set()
        for name, (_, prop) in members(class_id, "properties").items():
            target = prop.get("target_class")
            if target not in classes:
                continue
            methods = members(target, "methods")
            if not methods:
                continue
            indirect.update((owner, method) for method, (owner, _) in methods.items())
            examples = sorted(methods, key=lambda method: (method not in {"list", "get", "create"}, method))
            services.append({
                "property": name,
                "class": target,
                "public_method_count": len(methods),
                "example_call_paths": [f"{display}.{name}.{method}()" for method in examples[:3]],
            })
        if not (aliases or direct or services):
            continue
        candidates.append({
            "class": class_id,
            "top_level_exports": aliases,
            "direct_public_methods": len(direct),
            "indirect_public_methods": len(indirect - direct),
            "service_properties": len(services),
            "distinct_service_classes": len({service["class"] for service in services}),
            "services": sorted(services, key=lambda service: service["property"]),
        })

    ranked = sorted(candidates, key=lambda item: (
        not bool(item["top_level_exports"]),
        -item["distinct_service_classes"],
        -item["indirect_public_methods"],
        -item["direct_public_methods"],
        item["class"],
    ))

    @lru_cache(maxsize=None)
    def source_descriptions(module):
        try:
            origin = find_package(module).origin
            if not origin or Path(origin).suffix not in {".py", ".pyi"}:
                return {}
            with tokenize.open(origin) as source:
                tree = ast.parse(source.read(), filename=origin)
        except (OSError, ValueError, SyntaxError):
            return {}

        descriptions = {}

        def visit_class(node, owner):
            for member in bindings(node.body):
                if isinstance(member, ast.ClassDef):
                    visit_class(member, f"{owner}.{member.name}")
                elif isinstance(member, FUNCTIONS):
                    decorators = [ast.unparse(decorator) for decorator in member.decorator_list]
                    if any(name.endswith((".setter", ".deleter")) or
                           name.rsplit(".", 1)[-1] in {"property", "cached_property"}
                           for name in decorators):
                        continue
                    key = (owner, member.name, callable_metadata(member)["signature"])
                    descriptions[key] = ast.get_docstring(member)

        for node in bindings(tree.body):
            if isinstance(node, ast.ClassDef):
                visit_class(node, f"{module}.{node.name}")
        return descriptions

    def method_rows(prefix, class_id):
        for name, (owner, method) in members(class_id, "methods").items():
            signature = method.get("signature")
            doc = method.get("docstring") or source_descriptions(classes[owner]["module"]).get(
                (owner, name, signature)
            )
            yield {
                "call_path": f"{prefix}.{name}",
                "signature": signature,
                "defining_class": owner,
                "description": doc.strip().splitlines()[0] if doc and doc.strip() else None,
                "parameters": parameter_descriptions(signature, doc),
            }

    callable_entries = []
    for entry in ranked[:limit]:
        class_id = entry["class"]
        display = entry_point_name(class_id, entry["top_level_exports"])
        methods = list(method_rows(display, class_id))
        for service in entry["services"]:
            methods.extend(method_rows(f"{display}.{service['property']}", service["class"]))
        relative_paths = {
            method["call_path"].removeprefix(f"{display}."): method
            for method in sorted(methods, key=lambda method: method["call_path"])
        }
        name_counts = Counter(path.rsplit(".", 1)[-1] for path in relative_paths)
        labeled_methods = {}
        for path, method in relative_paths.items():
            name = path.rsplit(".", 1)[-1]
            label = name if name_counts[name] == 1 else path
            labeled_methods[label] = method
        callable_entries.append(({
            "name": display,
            "class": class_id,
            "methods": labeled_methods,
        }, display))
    return ranked, label_entries(callable_entries)


def group_callable_entries(entries):
    grouped = {}
    for label, entry in entries.items():
        direct_methods = {}
        services = {}
        prefix = f"{entry['name']}."
        for method in entry["methods"].values():
            path = method["call_path"].removeprefix(prefix)
            service, separator, name = path.partition(".")
            if separator:
                services.setdefault(service, {})[name] = method
            else:
                direct_methods[path] = method
        grouped[label] = {
            "name": entry["name"],
            "class": entry["class"],
            "direct_methods": direct_methods,
            "services": services,
        }
    return grouped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hierarchy", type=Path, help="JSON from the package-wide explorer")
    parser.add_argument("--limit", type=int, default=10, help="Number of candidates to report")
    parser.add_argument("--output", type=Path, help="Report path (defaults beside the input)")
    parser.add_argument("--callables-output", type=Path,
                        help="Flat callable report path (defaults beside the input)")
    parser.add_argument("--grouped-callables-output", type=Path,
                        help="Grouped callable report path (defaults beside the input)")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit must be at least 1")

    output = args.output or args.hierarchy.with_name(f"{args.hierarchy.stem}_entry_points.json")
    callables_output = args.callables_output or args.hierarchy.with_name(
        f"{args.hierarchy.stem}_entry_point_callables.json"
    )
    grouped_output = args.grouped_callables_output or args.hierarchy.with_name(
        f"{args.hierarchy.stem}_entry_point_callables_by_service.json"
    )
    paths = (args.hierarchy, output, callables_output, grouped_output)
    if len({path.resolve() for path in paths}) != len(paths):
        parser.error("The input hierarchy and report paths must all differ")
    try:
        hierarchy = json.loads(args.hierarchy.read_text(encoding="utf-8-sig"))
        candidates, callable_entries = analyze_reports(hierarchy, args.limit)
        report = {
            "package": hierarchy["package"],
            "ranking_order": [
                "top-level export inferred from definitions and imports",
                "distinct one-hop service classes",
                "unique indirect public methods",
                "direct public methods",
            ],
            "candidates_considered": len(candidates),
            "entry_points": label_entries(
                (
                    {
                        **entry,
                        "services": {service["property"]: service for service in entry["services"]},
                    },
                    entry_point_name(entry["class"], entry["top_level_exports"]),
                )
                for entry in candidates[:args.limit]
            ),
        }
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        callables_output.parent.mkdir(parents=True, exist_ok=True)
        callable_report = {"package": hierarchy["package"], "entry_points": callable_entries}
        callables_output.write_text(json.dumps(callable_report, indent=2) + "\n", encoding="utf-8")
        grouped_report = {
            "package": hierarchy["package"],
            "entry_points": group_callable_entries(callable_entries),
        }
        grouped_output.parent.mkdir(parents=True, exist_ok=True)
        grouped_output.write_text(json.dumps(grouped_report, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        parser.exit(1, f"Could not analyze package hierarchy: {error}\n")

    for rank, entry in enumerate(report["entry_points"].values(), start=1):
        print(f"{rank:2}. {entry['class']}  "
              f"({entry['service_properties']} service properties, "
              f"{entry['indirect_public_methods']} indirect public methods)")
    print(f"Saved entry-point report to {output}")
    print(f"Saved callable report to {callables_output}")
    print(f"Saved grouped callable report to {grouped_output}")


if __name__ == "__main__":
    main()

