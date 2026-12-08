# -*- coding: utf-8 -*-
"""用 esprima 解析前端 JS，做语法 + 未声明标识符检查。"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / ".tools" / "esprima-4.0.1"
PUBLIC = ROOT / "public"
sys.path.insert(0, str(TOOLS))
import esprima  # noqa: E402

GLOBALS = set("""window document location navigator console setTimeout clearTimeout setInterval
clearInterval Promise fetch FormData URLSearchParams Event CustomEvent MutationObserver
Date Math JSON Number String Boolean Array Object RegExp Error TypeError RangeError
isNaN parseInt parseFloat encodeURIComponent decodeURIComponent encodeURI decodeURI
undefined alert confirm prompt Intl Map Set WeakMap WeakSet Symbol Infinity NaN
AbortController AbortSignal TextEncoder TextDecoder Blob File FileReader atob btoa
localStorage sessionStorage history""".split())


def to_plain(x):
    if isinstance(x, dict):
        return {k: to_plain(v) for k, v in x.items()}
    if isinstance(x, list):
        return [to_plain(i) for i in x]
    if hasattr(x, "__dict__"):
        return {k: to_plain(v) for k, v in x.__dict__.items()}
    return x


def collect_pattern(p, decls):
    if not isinstance(p, dict):
        return
    t = p.get("type")
    if t == "Identifier":
        decls.add(p["name"])
    elif t == "ObjectPattern":
        for prop in p.get("properties", []) or []:
            if isinstance(prop, dict):
                if prop.get("type") == "Property":
                    collect_pattern(prop.get("value"), decls)
                elif prop.get("type") == "RestElement":
                    collect_pattern(prop.get("argument"), decls)
    elif t == "ArrayPattern":
        for el in p.get("elements", []) or []:
            collect_pattern(el, decls)
    elif t == "AssignmentPattern":
        collect_pattern(p.get("left"), decls)
    elif t == "RestElement":
        collect_pattern(p.get("argument"), decls)


def walk(node, decls):
    if not isinstance(node, dict):
        return
    t = node.get("type")
    if t == "VariableDeclarator":
        collect_pattern(node.get("id"), decls)
    if t in ("FunctionDeclaration", "FunctionExpression", "ArrowFunctionExpression"):
        fn_id = node.get("id")
        if t == "FunctionDeclaration" and isinstance(fn_id, dict):
            decls.add(fn_id["name"])
        for p in node.get("params", []) or []:
            collect_pattern(p, decls)
    if t == "CatchClause":
        collect_pattern(node.get("param"), decls)
    if t in ("ClassDeclaration", "ClassExpression") and isinstance(node.get("id"), dict):
        decls.add(node["id"]["name"])
    for k, v in node.items():
        if k in ("type", "loc", "range", "raw"):
            continue
        for child in (v if isinstance(v, list) else [v]):
            if isinstance(child, dict):
                walk(child, decls)


def visit(node, parent, decls, issues):
    if not isinstance(node, dict):
        return
    if node.get("type") == "Identifier":
        name = node.get("name")
        skip = False
        if isinstance(parent, dict):
            pt = parent.get("type")
            if pt == "MemberExpression" and parent.get("property") is node and not parent.get("computed"):
                skip = True
            elif pt == "Property" and parent.get("key") is node and not parent.get("computed"):
                skip = True
            elif pt in ("LabeledStatement", "BreakStatement", "ContinueStatement"):
                skip = True
            elif pt in ("FunctionDeclaration", "FunctionExpression", "ClassDeclaration",
                        "ClassExpression") and parent.get("id") is node:
                skip = True
            elif pt == "MethodDefinition" and parent.get("key") is node:
                skip = True
            elif pt == "VariableDeclarator" and parent.get("id") is node:
                skip = True
            elif pt == "CatchClause" and parent.get("param") is node:
                skip = True
        if not skip and name not in decls and name not in GLOBALS:
            loc = node.get("loc") or {}
            line = (loc.get("start") or {}).get("line", "?")
            issues.append((name, line))
    for k, v in node.items():
        if k in ("type", "loc", "range", "raw"):
            continue
        for child in (v if isinstance(v, list) else [v]):
            if isinstance(child, dict):
                visit(child, node, decls, issues)


def main():
    failures = 0
    for name in ("app.js", "views.js", "admin_features.js"):
        src = (PUBLIC / name).read_text("utf-8")
        tree = to_plain(esprima.parseScript(src))
        decls = set()
        walk(tree, decls)
        issues = []
        visit(tree, None, decls, issues)
        uniq = sorted(set(issues))
        print("== %s：语法解析通过，声明 %d 个符号" % (name, len(decls)))
        if uniq:
            failures += len(uniq)
            for ident, line in uniq:
                print("   ? 未声明标识符 %s（第 %s 行）" % (ident, line))
        else:
            print("   没有未声明标识符")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
