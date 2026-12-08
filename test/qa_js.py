# -*- coding: utf-8 -*-
"""前端 JS 静态检查：括号/字符串配平 + App 导出符号引用校验。"""

import re
import sys
from pathlib import Path

try:
    HERE = Path(__file__).resolve().parent
except NameError:
    HERE = Path("<面板所在目录>/test")
PUBLIC = HERE.parent / "public"

problems = []


def tokenize(src: str):
    """尽量正确地区分：字符串、模板字符串、注释、正则字面量。"""
    i, n = 0, len(src)
    line = 1
    out = []           # (kind, text, line)
    prev = ""          # 上一个有效 token 文本
    while i < n:
        c = src[i]
        if c == "\n":
            line += 1
            i += 1
            prev = prev if prev in ("\n",) else prev
            continue
        if c in " \t\r":
            i += 1
            continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            if j < 0:
                problems.append("第 %d 行：块注释未闭合" % line)
                return out
            line += src.count("\n", i, j)
            i = j + 2
            continue
        if c in "\"'":
            quote = c
            j = i + 1
            closed = False
            while j < n:
                ch = src[j]
                if ch == "\\":
                    j += 2
                    continue
                if ch == quote:
                    closed = True
                    break
                if ch == "\n":
                    problems.append("第 %d 行：字符串未闭合" % line)
                    j = n
                    break
                j += 1
            if not closed and j >= n:
                problems.append("第 %d 行：字符串未闭合" % line)
            text = src[i:j + 1]
            out.append(("str", text, line))
            line += text.count("\n")
            prev = "str"
            i = j + 1
            continue
        if c == "`":
            j = i + 1
            depth = 0
            closed = False
            while j < n:
                ch = src[j]
                if ch == "\\":
                    j += 2
                    continue
                if ch == "`" and depth == 0:
                    closed = True
                    break
                if src.startswith("${", j):
                    depth += 1
                    j += 2
                    continue
                if ch == "}" and depth > 0:
                    depth -= 1
                    j += 1
                    continue
                j += 1
            if not closed:
                problems.append("第 %d 行：模板字符串未闭合" % line)
                j = n
            text = src[i:j + 1]
            out.append(("tpl", text, line))
            line += text.count("\n")
            prev = "tpl"
            i = j + 1
            continue
        if c == "/":
            # 判断是否为正则字面量
            is_regex = prev in ("", "(", ",", "=", ":", "[", "!", "&", "|", "?", "{", "}",
                                ";", "+", "-", "*", "%", "<", ">", "~", "^", "return",
                                "typeof", "case", "in", "of", "new", "delete", "void")
            if is_regex:
                j = i + 1
                in_class = False
                closed = False
                while j < n:
                    ch = src[j]
                    if ch == "\\":
                        j += 2
                        continue
                    if ch == "[":
                        in_class = True
                    elif ch == "]":
                        in_class = False
                    elif ch == "/" and not in_class:
                        closed = True
                        break
                    elif ch == "\n":
                        break
                    j += 1
                if closed:
                    j += 1
                    while j < n and src[j].isalpha():
                        j += 1
                    out.append(("regex", src[i:j], line))
                    prev = "regex"
                    i = j
                    continue
        # 普通字符
        out.append(("punct", c, line))
        if c not in " \t\r\n":
            prev = c
        i += 1
    return out


def check_file(path: Path):
    src = path.read_text("utf-8")
    toks = tokenize(src)
    stack = []
    pairs = {")": "(", "]": "[", "}": "{"}
    for kind, text, line in toks:
        if kind == "punct":
            if text in "([{":
                stack.append((text, line))
            elif text in ")]}":
                if not stack:
                    problems.append("%s 第 %d 行：多余的 %s" % (path.name, line, text))
                else:
                    open_c, open_line = stack.pop()
                    if open_c != pairs[text]:
                        problems.append("%s 第 %d 行：%s 与第 %d 行的 %s 不匹配"
                                        % (path.name, line, text, open_line, open_c))
    for open_c, open_line in stack:
        problems.append("%s 第 %d 行：未闭合的 %s" % (path.name, open_line, open_c))
    return src


def check_exports(app_src: str, views_src: str):
    m = re.search(r"window\.App = \{(.*?)\n  \};", app_src, re.S)
    if not m:
        problems.append("app.js 中找不到 window.App 导出块")
        return
    body = m.group(1)
    exported = set(re.findall(r"(?:^|[,{])\s*([A-Za-z_$][\w$]*)\s*:", body))
    # 方法简写形式 refreshConfig: async function ... 已被上面的正则覆盖
    used = set(re.findall(r"\bA\.([A-Za-z_$][\w$]*)", views_src))
    missing = sorted(u for u in used if u not in exported)
    print("App 导出：", ", ".join(sorted(exported)))
    print("views.js 引用：", ", ".join(sorted(used)))
    if missing:
        problems.append("views.js 引用了不存在的 App 成员：%s" % ", ".join(missing))
    # 未使用导出（信息性）
    unused = sorted(exported - used)
    if unused:
        print("（未在 views.js 中使用，可忽略）：", ", ".join(unused))


def check_action_handlers(views_src: str):
    handlers = set(re.findall(r"data-action=\"([\w.-]+)\"", views_src))
    defined = set(re.findall(r"'([\w.-]+)':\s*(?:async\s+)?function", views_src))
    defined |= set(re.findall(r"'([\w.-]+)':\s*async\s+function", views_src))
    defined |= set(re.findall(r"'([\w.-]+)':\s*function", views_src))
    defined |= set(re.findall(r"\.actions\['([\w.-]+)'\]\s*=\s*(?:async\s+)?function", views_src))
    global_actions = {"logout", "retry", "diagnose"}
    missing = sorted(h for h in handlers if h not in defined and h not in global_actions)
    if missing:
        problems.append("data-action 没有对应处理函数：%s" % ", ".join(missing))
    print("data-action：", ", ".join(sorted(handlers)))


def main():
    app_src = check_file(PUBLIC / "app.js")
    views_src = check_file(PUBLIC / "views.js")
    features_src = check_file(PUBLIC / "admin_features.js")
    index_src = (PUBLIC / "index.html").read_text("utf-8")
    style_src = (PUBLIC / "style.css").read_text("utf-8")
    check_exports(app_src, views_src + '\n' + features_src)
    check_action_handlers(views_src + '\n' + features_src)

    for fname, src in (("app.js", app_src), ("views.js", views_src)):
        if "document.getElementById('app')" in src and '"app"' not in index_src:
            problems.append("%s 使用 #app 但 index.html 没有" % fname)
    if 'id="app"' not in index_src or 'id="view"' in index_src:
        pass
    for need in ("modal-root", "toast-root", "/app.js", "/views.js", "/admin_features.js", "/style.css"):
        if need not in index_src:
            problems.append("index.html 缺少 %s" % need)
    if "--accent" not in style_src:
        problems.append("style.css 缺少主题变量")

    print("\n检查结果：")
    if problems:
        for p in problems:
            print("  ✗", p)
        return 1
    print("  ✓ 括号 / 字符串 / 模板字符串全部配平")
    print("  ✓ App 导出符号与引用一致")
    print("  ✓ data-action 均有处理函数")
    print("  ✓ index.html / style.css 结构完整")
    return 0


if __name__ == "__main__":
    sys.exit(main())
