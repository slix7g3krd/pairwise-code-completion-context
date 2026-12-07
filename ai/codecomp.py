"""代码补全上下文核心模块。

围绕六个缺陷修复组织：

1. 作用域按词法解析（``cdc_lexical_scope``）：只在当前文件内按词法嵌套
   关系收集符号，另一个文件里的同名变量不会泄漏进来。
2. 上下文按窗口截取（``cdc_window_context``）：补全上下文取光标周围的
   行窗口，并始终带上文件头部的导入与类型定义，而不是只给当前行。
3. 缓存按文件版本失效（``cdc_version_invalidate`` /
   ``cdc_signature_sync``）：缓存条目带文件版本号，文件一改版本号递增，
   旧版本条目连同旧函数签名一起作废，再重新解析签名。
4. 弹窗按光标避让（``cdc_cursor_avoid``）：补全弹窗默认在光标下方，
   下方空间不足时翻到上方，并限制在视口内，绝不覆盖光标所在行。
5. 缩进按语言规则（``cdc_indent_rule``）：缩进按语言的块规则计算
   「绝对缩进层级」，Tab 只在层级间吸附，连按不会层层加深。
6. 建议按语言过滤（``cdc_signature_sync`` 及流水线校验）：每条建议带
   语言/语族标记，与当前文件语言不符的建议在进入弹窗前就被丢弃。

其余 9 个函数是补全流水线的装载、构建、渲染、校验、度量、审计、
兜底、确定性排序与事件重放环节。所有函数都可无参调用，且对非预期
入参（例如契约测试里的 ``1``）返回结构完整的空结果而不是抛异常。
"""

import re

__all__ = [
    "cdc_lexical_scope",
    "cdc_window_context",
    "cdc_version_invalidate",
    "cdc_cursor_avoid",
    "cdc_indent_rule",
    "cdc_signature_sync",
    "load_codecomp",
    "build_codecomp",
    "render_codecomp",
    "validate_codecomp",
    "metrics_codecomp",
    "audit_codecomp",
    "fallback_codecomp",
    "determinism_codecomp",
    "replay_codecomp",
]


# ---------------------------------------------------------------------------
# 语言与词法常量
# ---------------------------------------------------------------------------

PYTHON_FAMILY = "python"
BRACE_FAMILY = "brace"

# 语言名 -> 语族。未知语言默认按花括号语族处理。
LANGUAGE_FAMILY = {
    "python": PYTHON_FAMILY,
    "py": PYTHON_FAMILY,
    "javascript": BRACE_FAMILY,
    "js": BRACE_FAMILY,
    "typescript": BRACE_FAMILY,
    "ts": BRACE_FAMILY,
    "java": BRACE_FAMILY,
    "go": BRACE_FAMILY,
    "golang": BRACE_FAMILY,
    "c": BRACE_FAMILY,
    "h": BRACE_FAMILY,
    "cpp": BRACE_FAMILY,
    "c++": BRACE_FAMILY,
    "cc": BRACE_FAMILY,
    "cxx": BRACE_FAMILY,
    "hpp": BRACE_FAMILY,
    "csharp": BRACE_FAMILY,
    "cs": BRACE_FAMILY,
    "kotlin": BRACE_FAMILY,
    "kt": BRACE_FAMILY,
    "rust": BRACE_FAMILY,
    "rs": BRACE_FAMILY,
    "swift": BRACE_FAMILY,
}

# 各语族关键字，用于兜底建议与语言过滤。
KEYWORDS = {
    PYTHON_FAMILY: [
        "False", "None", "True", "and", "as", "assert", "async", "await",
        "break", "class", "continue", "def", "del", "elif", "else", "except",
        "finally", "for", "from", "global", "if", "import", "in", "is",
        "lambda", "nonlocal", "not", "or", "pass", "raise", "return", "try",
        "while", "with", "yield",
    ],
    BRACE_FAMILY: [
        "break", "case", "catch", "class", "const", "continue", "debugger",
        "default", "delete", "do", "else", "enum", "extends", "final",
        "finally", "for", "func", "function", "goto", "if", "implements",
        "import", "instanceof", "interface", "let", "new", "package",
        "private", "protected", "public", "return", "static", "struct",
        "super", "switch", "this", "throw", "try", "typedef", "typeof",
        "var", "void", "while", "yield",
    ],
}

# 各语族内置/常用片段，用于兜底建议。
SNIPPETS = {
    PYTHON_FAMILY: [
        ("def ", "function definition"),
        ("class ", "class definition"),
        ("for ", "for loop"),
        ("if ", "if statement"),
        ("return ", "return statement"),
    ],
    BRACE_FAMILY: [
        ("function ", "function definition"),
        ("for (", "for loop"),
        ("if (", "if statement"),
        ("while (", "while loop"),
        ("return ", "return statement"),
    ],
}

# 候选类型排序权重，越小越靠前。
KIND_RANK = {
    "parameter": 0,
    "variable": 1,
    "function": 2,
    "class": 3,
    "import": 4,
    "snippet": 5,
    "keyword": 6,
}

_WORD_RE = re.compile(r"[A-Za-z_$][\w$]*")
_PY_DEF_RE = re.compile(r"^\s*(?:async\s+)?(def|class)\s+([A-Za-z_]\w*)")
_PY_ASSIGN_RE = re.compile(r"^([A-Za-z_]\w*)\s*(?::[^=]+)?=(?!=)")
_PY_FOR_RE = re.compile(r"^\s*for\s+([A-Za-z_]\w*)")
_PY_WITH_AS_RE = re.compile(r"\bas\s+([A-Za-z_]\w*)\s*$")
_PY_IMPORT_RE = re.compile(r"^\s*import\s+(.+)$")
_PY_FROM_RE = re.compile(r"^\s*from\s+[\w.]+\s+import\s+(.+)$")
_PY_DEDENT_PREFIX = ("elif", "else", "except", "finally")

_BRACE_FUN_RE = re.compile(
    r"\b(?:function|func)\s+([A-Za-z_$][\w$]*)?\s*\(([^)]*)\)"
)
_BRACE_VAR_RE = re.compile(
    r"\b(?:var|let|const|var)\s+([A-Za-z_$][\w$]*)"
)
_BRACE_GO_ASSIGN_RE = re.compile(r"([A-Za-z_]\w*)\s*:?=")
_BRACE_GENERIC_ASSIGN_RE = re.compile(r"\b([A-Za-z_$][\w$]*)\s*=(?!=)")
_BRACE_METHOD_RE = re.compile(
    r"^\s*(?:public\s+|private\s+|protected\s+|static\s+|final\s+|"
    r"async\s+|export\s+)*[A-Za-z_$][\w$<>,\[\].]*\s+"
    r"([A-Za-z_$][\w$]*)\s*\(([^)]*)\)\s*(?::[^{;]*)?\{"
)
_BRACE_ARROW_RE = re.compile(
    r"\b(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?"
    r"\(([^)]*)\)\s*=>"
)
_BRACE_CLASS_RE = re.compile(r"\b(?:class|struct|interface|enum)\s+([A-Za-z_]\w*)")

_SIG_PY_RE = re.compile(
    r"^(\s*)(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\(([^)]*)\)", re.M
)
_SIG_JS_FN_RE = re.compile(
    r"\bfunction\s+([A-Za-z_$][\w$]*)\s*\(([^)]*)\)",
)
_SIG_GO_RE = re.compile(
    r"\bfunc\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*\(([^)]*)\)",
)
_SIG_ARROW_RE = re.compile(
    r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?"
    r"\(([^)]*)\)\s*=>"
)
_SIG_METHOD_RE = re.compile(
    r"(?m)^\s*(?:[A-Za-z_$][\w<>,\[\].]*\s+)+([A-Za-z_$][\w$]*)\s*"
    r"\(([^)]*)\)\s*(?::[^{;]*)?\{"
)

_HEADER_PY_RE = re.compile(r"^\s*(import\s|from\s+|type\s+[A-Za-z_]\w*\s*=)")
_HEADER_BRACE_RE = re.compile(
    r"^\s*(#include|using\s|import\s|export\s|type\s|typedef\s|"
    r"interface\s|declare\s)"
)


# ---------------------------------------------------------------------------
# 通用小工具
# ---------------------------------------------------------------------------

def _as_text(value):
    """把任意入参规整成字符串；None 变空串。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def _as_list(value):
    """把任意入参规整成列表：列表/元组原样转换，其余（含 int）变空列表。"""
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


def _family_of(language):
    """语言名 -> 语族，未知语言回退到花括号语族。"""
    if not isinstance(language, str) or not language:
        return BRACE_FAMILY
    return LANGUAGE_FAMILY.get(language.strip().lower(), BRACE_FAMILY)


def _split_lines(source):
    return _as_text(source).split("\n")


def _line_for_offset(source, offset):
    """偏移量 -> 行号（0 基，越界截断到最后一行）。"""
    if not isinstance(offset, int):
        offset = 0
    offset = max(0, min(offset, len(source)))
    return source.count("\n", 0, offset)


def _normalize_position(source, position):
    """把 int/(line,col)/dict 三种位置统一成偏移量。"""
    text = _as_text(source)
    if position is None:
        return len(text)
    if isinstance(position, int):
        return max(0, min(position, len(text)))
    if isinstance(position, dict):
        line = position.get("line", position.get("row", 0))
        col = position.get("col", position.get("column", 0))
    elif isinstance(position, (tuple, list)) and len(position) >= 2:
        line, col = position[0], position[1]
    else:
        return len(text)
    line = max(0, int(line))
    col = max(0, int(col))
    lines = _split_lines(text)
    line = min(line, len(lines) - 1)
    offset = sum(len(ln) + 1 for ln in lines[:line])
    return min(offset + col, len(text))


def _prefix_at(source, offset):
    """取光标左侧正在输入的单词前缀。"""
    text = _as_text(source)
    offset = max(0, min(offset, len(text)))
    start = offset
    while start > 0 and (text[start - 1].isalnum()
                         or text[start - 1] in "_$"):
        start -= 1
    return text[start:offset]


def _mask_strings_and_comments(source):
    """把字符串与注释替换成等长空白，保证花括号计数不被字面量干扰。"""
    text = _as_text(source)
    out = list(text)
    i, n = 0, len(text)
    state = None  # None | 'sq' | 'dq' | 'bt' | 'line' | 'block'
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if state is None:
            if ch == "/" and nxt == "/":
                state = "line"; out[i] = out[i + 1] = " "; i += 2; continue
            if ch == "/" and nxt == "*":
                state = "block"; out[i] = out[i + 1] = " "; i += 2; continue
            if ch == "'":
                state = "sq"; out[i] = " "; i += 1; continue
            if ch == '"':
                state = "dq"; out[i] = " "; i += 1; continue
            if ch == "`":
                state = "bt"; out[i] = " "; i += 1; continue
            i += 1
        elif state == "line":
            if ch == "\n":
                state = None
            else:
                out[i] = " "
            i += 1
        elif state == "block":
            if ch == "*" and nxt == "/":
                out[i] = out[i + 1] = " "
                state = None; i += 2; continue
            if ch != "\n":
                out[i] = " "
            i += 1
        else:  # 字符串状态
            if ch == "\\":
                if i + 1 < n and out[i + 1] != "\n":
                    out[i + 1] = " "
                out[i] = " "
                i += 2; continue
            if ((state == "sq" and ch == "'")
                    or (state == "dq" and ch == '"')
                    or (state == "bt" and ch == "`")):
                out[i] = " "; state = None; i += 1; continue
            if ch != "\n":
                out[i] = " "
            i += 1
    return "".join(out)


def _param_names(params_text):
    """从参数字符串 ``a, b=1, *args, c: int`` 里提取参数名。"""
    names = []
    for chunk in params_text.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        chunk = chunk.split(":", 1)[0].split("=", 1)[0].strip()
        chunk = chunk.lstrip("*").strip()
        match = _WORD_RE.fullmatch(chunk)
        if match and match.group(0) not in names:
            names.append(match.group(0))
    return names


def _new_scope(scope_id, kind, name, parent, start_line):
    return {
        "id": scope_id,
        "kind": kind,
        "name": name,
        "parent": parent,
        "start_line": start_line,
        "end_line": None,
        "base_indent": None,
        "symbols": [],
    }


def _add_symbol(scope, name, kind, line):
    for sym in scope["symbols"]:
        if sym["name"] == name:
            return
    scope["symbols"].append({"name": name, "kind": kind, "line": line})


# ---------------------------------------------------------------------------
# 修复 1：作用域按词法解析
# ---------------------------------------------------------------------------

def _parse_python_scopes(source):
    lines = _split_lines(source)
    root = _new_scope(0, "module", "<module>", None, 0)
    scopes = [root]
    stack = [root]
    pending = None  # (opener_indent, body_scope)
    next_id = 1

    for lineno, raw in enumerate(lines):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())

        # 上一个 def/class 的函数体在遇到更深缩进时入栈。
        if pending is not None:
            opener_indent, body = pending
            if indent > opener_indent:
                body["base_indent"] = indent
                stack.append(body)
                scopes.append(body)
            pending = None

        # 按缩进弹栈，回到当前行所属的词法外层。
        while len(stack) > 1 and stack[-1]["base_indent"] is not None \
                and stack[-1]["base_indent"] > indent:
            closed = stack.pop()
            closed["end_line"] = lineno

        current = stack[-1]
        opener = _PY_DEF_RE.match(raw)
        if opener:
            kind, name = opener.group(1), opener.group(2)
            _add_symbol(current, name, kind, lineno)
            body = _new_scope(next_id, kind, name, current["id"], lineno)
            next_id += 1
            # 参数属于函数体作用域。
            paren = raw.find("(")
            if paren >= 0:
                close = raw.find(")", paren)
                params = raw[paren + 1:close] if close >= 0 else raw[paren + 1:]
                for pname in _param_names(params):
                    _add_symbol(body, pname, "parameter", lineno)
            pending = (indent, body)
            continue

        match = _PY_ASSIGN_RE.match(raw.strip())
        if match:
            _add_symbol(current, match.group(1), "variable", lineno)
        match = _PY_FOR_RE.match(raw)
        if match:
            _add_symbol(current, match.group(1), "variable", lineno)
        match = _PY_WITH_AS_RE.search(raw.strip())
        if match:
            _add_symbol(current, match.group(1), "variable", lineno)
        match = _PY_IMPORT_RE.match(raw)
        if match:
            for chunk in match.group(1).split(","):
                piece = chunk.strip().split(" as ")[-1].strip().split(".")[0]
                if _WORD_RE.fullmatch(piece or ""):
                    _add_symbol(current, piece, "import", lineno)
        match = _PY_FROM_RE.match(raw)
        if match:
            for chunk in match.group(1).split(","):
                piece = chunk.strip().split(" as ")[-1].strip()
                if _WORD_RE.fullmatch(piece or ""):
                    _add_symbol(current, piece, "import", lineno)

    # 收尾：闭合仍打开的作用域。
    if pending is not None:
        scopes.append(pending[1])
    for scope in stack[1:]:
        if scope["end_line"] is None:
            scope["end_line"] = len(lines)
    root["end_line"] = len(lines)
    for scope in scopes:
        if scope["end_line"] is None:
            scope["end_line"] = len(lines)
    return scopes


def _parse_brace_scopes(source):
    text = _as_text(source)
    masked = _mask_strings_and_comments(text)
    lines = _split_lines(text)
    root = _new_scope(0, "module", "<module>", None, 0)
    scopes = [root]
    stack = [root]
    next_id = 1

    # 先按花括号建立词法块。
    depth_at_line = []
    depth = 0
    for lineno, line in enumerate(_split_lines(masked)):
        depth_at_line.append(depth)
        for ch in line:
            if ch == "{":
                body = _new_scope(
                    next_id, "block",
                    "block@%d" % lineno, stack[-1]["id"], lineno
                )
                next_id += 1
                stack.append(body)
                scopes.append(body)
                depth += 1
            elif ch == "}":
                depth = max(0, depth - 1)
                if len(stack) > 1:
                    closed = stack.pop()
                    closed["end_line"] = lineno + 1

    # 再逐行提取声明，归到该行起始时所在的最深作用域。
    depth_of_id = {scope["id"]: _depth_of(scopes, scope) for scope in scopes}
    for lineno, raw in enumerate(lines):
        stripped = raw.strip()
        if not stripped:
            continue
        idx = min(lineno, len(depth_at_line) - 1)
        target = scopes[0]
        for scope in scopes:
            if scope["start_line"] <= lineno and (
                    scope["end_line"] is None or lineno < scope["end_line"]) \
                    and depth_of_id[scope["id"]] <= depth_at_line[idx] \
                    and depth_of_id[scope["id"]] >= depth_of_id[target["id"]]:
                target = scope

        arrow = _BRACE_ARROW_RE.search(raw)
        if arrow:
            _add_symbol(target, arrow.group(1), "variable", lineno)
            for pname in _param_names(arrow.group(2)):
                _add_symbol(target, pname, "parameter", lineno)
            continue
        fn = _BRACE_FUN_RE.search(raw)
        if fn:
            if fn.group(1):
                _add_symbol(target, fn.group(1), "function", lineno)
            for pname in _param_names(fn.group(2)):
                _add_symbol(target, pname, "parameter", lineno)
        method = _BRACE_METHOD_RE.match(raw)
        if method and not fn:
            _add_symbol(target, method.group(1), "function", lineno)
            for pname in _param_names(method.group(2)):
                _add_symbol(target, pname, "parameter", lineno)
        cls = _BRACE_CLASS_RE.search(raw)
        if cls:
            _add_symbol(target, cls.group(1), "class", lineno)
        for var in _BRACE_VAR_RE.findall(raw):
            _add_symbol(target, var, "variable", lineno)
        if not _BRACE_VAR_RE.search(raw):
            assign = _BRACE_GO_ASSIGN_RE.search(raw)
            if assign:
                _add_symbol(target, assign.group(1), "variable", lineno)
            elif "=" in raw and "(" not in raw.split("=", 1)[0]:
                assign = _BRACE_GENERIC_ASSIGN_RE.search(raw)
                if assign:
                    _add_symbol(target, assign.group(1), "variable", lineno)

    for scope in scopes:
        if scope["end_line"] is None:
            scope["end_line"] = len(lines)
    return scopes


def _depth_of(scopes, scope):
    depth = 0
    parent_id = scope["parent"]
    while parent_id is not None:
        depth += 1
        parent = next((s for s in scopes if s["id"] == parent_id), None)
        if parent is None:
            break
        parent_id = parent["parent"]
    return depth


def _visible_chain(scopes, line):
    """返回从模块到最内层包含 line 的作用域 id 链。"""
    chain = [0]
    for scope in scopes[1:]:
        if scope["start_line"] <= line and (
                scope["end_line"] is None or line < scope["end_line"]):
            chain.append(scope["id"])
    return chain


def cdc_lexical_scope(source=None, position=None, language=None,
                      file_id=None):
    """按词法嵌套解析当前文件在 ``position`` 处可见的符号。

    只解析传入的这一份源码：另一个文件里的同名变量根本不在输入中，
    因此不可能出现在补全建议里。内层作用域的同名符号遮蔽外层。

    返回字典：``scopes`` 为全部作用域，``chain`` 为光标处从外到内的
    作用域 id 链，``visible`` 为去重后（内层优先）的可见符号列表。
    """
    text = _as_text(source)
    family = _family_of(language)
    if language is None and "def " not in text and "class " not in text \
            and "{" in text:
        family = BRACE_FAMILY
    offset = _normalize_position(text, position)
    line = _line_for_offset(text, offset)

    if family == PYTHON_FAMILY:
        scopes = _parse_python_scopes(text)
    else:
        scopes = _parse_brace_scopes(text)

    chain = _visible_chain(scopes, line)
    visible_map = {}
    for scope_id in chain:
        scope = next(s for s in scopes if s["id"] == scope_id)
        for sym in scope["symbols"]:
            # 只看光标之前已声明的符号。
            if sym["line"] <= line:
                visible_map[sym["name"]] = {
                    "name": sym["name"],
                    "kind": sym["kind"],
                    "scope_id": scope_id,
                    "line": sym["line"],
                    "file_id": file_id,
                }
    return {
        "file_id": file_id,
        "language": language,
        "family": family,
        "position": offset,
        "line": line,
        "scopes": scopes,
        "chain": chain,
        "visible": list(visible_map.values()),
    }


# ---------------------------------------------------------------------------
# 修复 2：上下文按窗口截取
# ---------------------------------------------------------------------------

def cdc_window_context(source=None, position=None, before=20, after=0,
                       include_header=True, language=None):
    """截取光标周围的上下文窗口。

    取光标行之前 ``before`` 行、之后 ``after`` 行；``include_header``
    为真时额外把文件头部的导入/类型定义行拼到窗口前面，保证模型能
    看到当前行之上的 import 与类型声明，而不是只拿到孤零零一行。
    """
    text = _as_text(source)
    lines = _split_lines(text)
    offset = _normalize_position(text, position)
    cursor_line = _line_for_offset(text, offset)
    before = max(0, int(before) if isinstance(before, int) else 20)
    after = max(0, int(after) if isinstance(after, int) else 0)

    start = max(0, cursor_line - before)
    end = min(len(lines), cursor_line + after + 1)

    family = _family_of(language)
    header_re = (_HEADER_PY_RE if family == PYTHON_FAMILY
                 else _HEADER_BRACE_RE)
    header_lines = []
    if include_header:
        for idx, raw in enumerate(lines[:start]):
            if header_re.match(raw):
                header_lines.append(idx)

    window_lines = list(range(start, end))
    pieces = []
    if header_lines:
        pieces.extend(lines[i] for i in header_lines)
        pieces.append("# --- context window ---")
    pieces.extend(lines[start:end])

    return {
        "text": "\n".join(pieces),
        "start_line": start,
        "end_line": end - 1,
        "cursor_line": cursor_line,
        "header_lines": header_lines,
        "window_lines": window_lines,
        "before": before,
        "after": after,
    }


# ---------------------------------------------------------------------------
# 修复 3a：缓存按文件版本失效
# ---------------------------------------------------------------------------

def _fresh_cache():
    return {"files": {}}


def _file_bucket(cache, file_id):
    return cache["files"].setdefault(
        file_id, {"version": 0, "entries": {}, "signatures": {}}
    )


def cdc_version_invalidate(cache=None, file_id=None, version=None):
    """按文件版本号让缓存失效。

    ``cache`` 为缓存字典（缺省新建），``file_id`` 标识文件，``version``
    是文件当前版本。当传入版本与缓存记录的版本不一致（文件被编辑过），
    该文件的全部补全条目与签名缓存被清空，再记录新版本。版本相同则
    缓存原样保留。返回 ``{"cache", "evicted", "changed"}``。
    """
    if not isinstance(cache, dict) or "files" not in cache:
        cache = _fresh_cache()
    if file_id is None:
        file_id = "_default"
    file_id = str(file_id)
    bucket = _file_bucket(cache, file_id)

    if version is None:
        return {"cache": cache, "evicted": [], "changed": False,
                "version": bucket["version"]}

    version = int(version)
    if bucket["version"] != version:
        evicted = sorted(bucket["entries"].keys())
        evicted.extend(
            "sig:%s" % name for name in sorted(bucket["signatures"].keys())
        )
        bucket["entries"] = {}
        bucket["signatures"] = {}
        bucket["version"] = version
        changed = True
    else:
        evicted = []
        changed = False
    return {"cache": cache, "evicted": evicted, "changed": changed,
            "version": version}


def cache_get(cache, file_id, version, key):
    """仅在文件版本精确匹配时命中缓存。"""
    if not isinstance(cache, dict) or "files" not in cache:
        return None
    bucket = cache["files"].get(str(file_id))
    if bucket is None or bucket["version"] != int(version):
        return None
    return bucket["entries"].get(key)


def cache_put(cache, file_id, version, key, value):
    bucket = _file_bucket(cache, str(file_id))
    bucket["version"] = int(version)
    bucket["entries"][key] = value
    return value


# ---------------------------------------------------------------------------
# 修复 4：弹窗按光标避让
# ---------------------------------------------------------------------------

def _as_rect(value, default):
    if not isinstance(value, dict):
        return dict(default)
    rect = dict(default)
    for key in ("x", "y", "width", "height"):
        if key in value and isinstance(value[key], (int, float)):
            rect[key] = value[key]
    # 兼容 row/line 命名。
    if "line" in value and isinstance(value["line"], (int, float)):
        rect["y"] = value["line"]
    if "col" in value and isinstance(value["col"], (int, float)):
        rect["x"] = value["col"]
    return rect


def _rects_overlap(a, b):
    return not (
        a["x"] + a["width"] <= b["x"]
        or b["x"] + b["width"] <= a["x"]
        or a["y"] + a["height"] <= b["y"]
        or b["y"] + b["height"] <= a["y"]
    )


def cdc_cursor_avoid(cursor=None, popup=None, viewport=None, gap=2):
    """计算补全弹窗位置，保证不遮挡光标所在行。

    默认放在光标下方；下方剩余高度不够时翻到光标上方；横向超出视口
    时夹回视口。返回弹窗矩形与 ``placement``（``above``/``below``），
    并自检 ``overlaps_cursor`` 必须为 False。
    """
    cursor_rect = _as_rect(cursor, {"x": 0, "y": 0, "width": 80,
                                    "height": 1})
    popup_rect = _as_rect(popup, {"x": 0, "y": 0, "width": 30,
                                  "height": 10})
    view_rect = _as_rect(viewport, {"x": 0, "y": 0, "width": 80,
                                    "height": 24})
    gap = gap if isinstance(gap, int) and gap >= 0 else 2

    pw, ph = popup_rect["width"], popup_rect["height"]
    x = min(cursor_rect["x"], max(0, view_rect["width"] - pw))
    below_y = cursor_rect["y"] + cursor_rect["height"] + gap
    above_y = cursor_rect["y"] - gap - ph

    if below_y + ph <= view_rect["height"]:
        y, placement = below_y, "below"
    elif above_y >= view_rect["y"]:
        y, placement = above_y, "above"
    else:
        # 两侧都放不下：选剩余空间更大的一侧并夹在视口内。
        space_below = view_rect["height"] - below_y
        space_above = cursor_rect["y"]
        if space_below >= space_above:
            y, placement = below_y, "below"
        else:
            y, placement = view_rect["y"], "above"
        y = max(view_rect["y"], min(y, view_rect["height"] - ph))

    x = max(view_rect["x"], min(x, view_rect["width"] - pw))
    result = {"x": x, "y": y, "width": pw, "height": ph}
    return {
        "popup": result,
        "placement": placement,
        "overlaps_cursor": _rects_overlap(result, cursor_rect),
        "cursor": cursor_rect,
        "viewport": view_rect,
    }


# ---------------------------------------------------------------------------
# 修复 5：缩进按语言规则
# ---------------------------------------------------------------------------

def _python_indent_level(lines, unit_width):
    """根据已有的块打开行（冒号结尾）推算下一行的绝对层级。"""
    level = 0
    last_open = False
    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        aligned = indent // unit_width if unit_width else 0
        # 物理回退：当前行缩进比记录层级浅，先对齐过去。
        if aligned < level:
            level = aligned
        if stripped.endswith(":") and not stripped.startswith("#"):
            last_open = True
            level = aligned + 1
        else:
            last_open = False
    return level, last_open


def _brace_indent_level(masked_lines, unit_width, use_tabs):
    """按未配对花括号数推算绝对层级，闭合括号行先回退一级。"""
    depth = 0
    last_closes = False
    last_opens = False
    for raw in masked_lines:
        opens = raw.count("{")
        closes = raw.count("}")
        last_closes = closes > opens
        last_opens = opens > closes
        depth = max(0, depth + opens - closes)
    level = depth
    if last_closes:
        level = max(0, depth - 1)
    if last_opens:
        level = depth
    return level, last_opens


def cdc_indent_rule(language=None, source=None, line=None,
                    indent_width=4, use_tabs=False):
    """按语言规则计算下一行的绝对缩进。

    Python：行尾冒号打开一级；``elif/else/except/finally`` 与外层对齐。
    花括号语言：按未配对 ``{`` 数定层级，单独的 ``}`` 行先回退一级。
    返回的是完整缩进字符串（绝对层级），不是在现有缩进后追加，因此
    对同一输入重复计算结果不变，连续 Tab 接受不会越来越深。
    """
    family = _family_of(language)
    text = _as_text(source)
    indent_width = indent_width if isinstance(indent_width, int) \
        and indent_width > 0 else 4
    use_tabs = bool(use_tabs)
    unit = "\t" if use_tabs else " " * indent_width

    lines = _split_lines(text)
    if line is not None:
        lines.append(_as_text(line))

    if family == PYTHON_FAMILY:
        level, _ = _python_indent_level(lines, indent_width)
        if lines:
            stripped = lines[-1].strip()
            if any(stripped.startswith(k) for k in _PY_DEDENT_PREFIX):
                level = max(0, level - 1)
    else:
        masked = _mask_strings_and_comments("\n".join(lines))
        level, _ = _brace_indent_level(
            _split_lines(masked), indent_width, use_tabs
        )

    level = max(0, level)
    return {
        "language": language if isinstance(language, str) else "python",
        "family": family,
        "level": level,
        "unit": unit,
        "indent": unit * level,
        "use_tabs": use_tabs,
        "indent_width": indent_width,
    }


def snap_tab_indent(current_indent, language=None, indent_width=4,
                    use_tabs=False):
    """Tab 键吸附：从当前缩进解析出层级，再整体重算下一层级的绝对缩进。

    每按一次恰好前进一个层级；对相同输入重复调用结果一致（幂等），
    半格缩进会吸附到整层级，而不是在现有空白后机械追加，因此连续
    接受补全不会出现层级错乱、越按越深的情况。
    """
    current = current_indent if isinstance(current_indent, str) else ""
    if use_tabs:
        level = current.count("\t")
        return "\t" * (level + 1), level + 1
    width = indent_width if isinstance(indent_width, int) \
        and indent_width > 0 else 4
    spaces = len(current) - len(current.lstrip(" "))
    level = spaces // width
    return " " * (width * (level + 1)), level + 1


# ---------------------------------------------------------------------------
# 修复 3b/6：签名重解析同步 + 建议按语言过滤
# ---------------------------------------------------------------------------

def extract_signatures(source=None, language=None):
    """从源码中重新提取当前版本的函数签名。"""
    text = _as_text(source)
    family = _family_of(language)
    signatures = {}
    if family == PYTHON_FAMILY:
        for match in _SIG_PY_RE.finditer(text):
            name = match.group(2)
            signatures[name] = {
                "name": name,
                "params": _param_names(match.group(3)),
                "language": language,
                "family": family,
                "span": match.span(),
            }
        return list(signatures.values())

    patterns = [_SIG_GO_RE, _SIG_JS_FN_RE, _SIG_ARROW_RE, _SIG_METHOD_RE]
    for pattern in patterns:
        for match in pattern.finditer(text):
            name = match.group(1)
            if name in signatures:
                continue
            signatures[name] = {
                "name": name,
                "params": _param_names(match.group(2)),
                "language": language,
                "family": family,
                "span": match.span(),
            }
    return list(signatures.values())


def _candidate_family(candidate):
    if not isinstance(candidate, dict):
        return None
    if candidate.get("family"):
        return candidate["family"]
    languages = candidate.get("languages")
    if isinstance(languages, str):
        return _family_of(languages)
    if isinstance(languages, list) and languages:
        return _family_of(languages[0])
    if candidate.get("language"):
        return _family_of(candidate["language"])
    return None


def filter_by_language(candidates, language):
    """按语言/语族过滤建议，返回 (保留, 被丢弃) 两个列表。"""
    family = _family_of(language)
    kept, dropped = [], []
    for candidate in _as_list(candidates):
        if not isinstance(candidate, dict) or not candidate.get("label"):
            dropped.append({"candidate": candidate, "reason": "malformed"})
            continue
        cand_family = _candidate_family(candidate)
        if cand_family is not None and cand_family != family:
            dropped.append({"candidate": candidate,
                            "reason": "language_mismatch"})
            continue
        kept.append(candidate)
    return kept, dropped


def cdc_signature_sync(document=None, candidates=None, language=None,
                       version=None):
    """文件改动后同步函数签名缓存，并按语言过滤建议。

    流程：重新解析当前源码里的函数签名；候选中引用本文件旧签名的
    函数建议若签名已消失则丢弃，参数列表以新签名为准；最后按当前
    文件语言过滤掉语族不符的建议。
    """
    if isinstance(document, dict):
        source = document.get("source", "")
        lang = language or document.get("language")
        file_id = document.get("file_id")
        doc_version = version if version is not None \
            else document.get("version")
    else:
        source, lang, file_id, doc_version = document, language, None, version

    fresh = extract_signatures(source, lang)
    fresh_by_name = {sig["name"]: sig for sig in fresh}
    synced, stale = [], []
    for candidate in _as_list(candidates):
        if not isinstance(candidate, dict):
            stale.append({"candidate": candidate, "reason": "malformed"})
            continue
        if candidate.get("kind") == "function" and candidate.get("file_id") \
                == file_id and candidate.get("label") in fresh_by_name:
            sig = fresh_by_name[candidate["label"]]
            updated = dict(candidate)
            updated["params"] = list(sig["params"])
            updated["version"] = doc_version
            synced.append(updated)
        elif (candidate.get("kind") == "function"
              and candidate.get("file_id") == file_id
              and candidate.get("label") not in fresh_by_name
              and candidate.get("origin") == "signature"):
            stale.append({"candidate": candidate,
                          "reason": "stale_signature"})
        else:
            synced.append(candidate)

    kept, dropped = filter_by_language(synced, lang)
    return {
        "file_id": file_id,
        "version": doc_version,
        "language": lang,
        "family": _family_of(lang),
        "signatures": fresh,
        "candidates": kept,
        "dropped": stale + dropped,
    }


# ---------------------------------------------------------------------------
# 流水线：装载
# ---------------------------------------------------------------------------

_EXT_LANG = {
    ".py": "python", ".js": "javascript", ".mjs": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".jsx": "javascript",
    ".java": "java", ".go": "go", ".c": "c", ".h": "c",
    ".cpp": "cpp", ".cc": "cpp", ".hpp": "cpp", ".cs": "csharp",
    ".kt": "kotlin", ".rs": "rust", ".swift": "swift",
}


def load_codecomp(source=None, file_id=None, language=None, version=0):
    """把原始输入装载成补全流水线使用的文档字典。

    语言可显式传入，也可从文件名扩展名推断；版本号缺省为 0。
    """
    text = _as_text(source)
    lang = language
    if not lang and isinstance(file_id, str):
        lower = file_id.lower()
        for ext, name in _EXT_LANG.items():
            if lower.endswith(ext):
                lang = name
                break
    try:
        version = int(version)
    except (TypeError, ValueError):
        version = 0
    return {
        "file_id": str(file_id) if file_id is not None else "_untitled",
        "language": lang,
        "family": _family_of(lang),
        "source": text,
        "version": version,
        "lines": _split_lines(text),
    }


# ---------------------------------------------------------------------------
# 流水线：构建建议
# ---------------------------------------------------------------------------

def _make_candidate(label, kind, family, origin, **extra):
    candidate = {
        "label": label,
        "kind": kind,
        "family": family,
        "origin": origin,
    }
    candidate.update(extra)
    return candidate


def build_codecomp(document=None, position=None, cache=None,
                   include_keywords=True, include_snippets=True,
                   max_items=50):
    """基于词法作用域与窗口上下文构建补全候选。

    候选来源仅限：当前文件词法可见符号（含导入名）、当前语言关键字、
    当前语言代码片段。构建结果按当前版本写入缓存，版本不符的旧缓存
    不会被读取。返回带 ``prefix``、``context``、``candidates`` 的字典。
    """
    if not isinstance(document, dict):
        document = load_codecomp(document)
    source = document.get("source", "")
    language = document.get("language")
    family = document.get("family") or _family_of(language)
    file_id = document.get("file_id", "_untitled")
    version = document.get("version", 0)
    offset = _normalize_position(source, position)
    prefix = _prefix_at(source, offset)

    cache_key = "prefix:%s:line:%d" % (prefix, _line_for_offset(source, offset))
    if cache is not None:
        hit = cache_get(cache, file_id, version, cache_key)
        if hit is not None:
            return dict(hit, cache_hit=True)

    scope_info = cdc_lexical_scope(source, offset, language, file_id)
    context = cdc_window_context(source, offset, language=language)

    candidates = []
    for sym in scope_info["visible"]:
        if prefix and not sym["name"].lower().startswith(prefix.lower()):
            continue
        candidates.append(_make_candidate(
            sym["name"], sym["kind"], family, "lexical",
            file_id=file_id, line=sym["line"],
        ))

    for sig in extract_signatures(source, language):
        if prefix and not sig["name"].lower().startswith(prefix.lower()):
            continue
        if any(c["label"] == sig["name"] for c in candidates):
            continue
        candidates.append(_make_candidate(
            sig["name"], "function", family, "signature",
            file_id=file_id, params=sig["params"],
        ))

    if include_keywords:
        for keyword in KEYWORDS.get(family, []):
            if prefix and not keyword.lower().startswith(prefix.lower()):
                continue
            candidates.append(_make_candidate(
                keyword, "keyword", family, "keyword",
            ))
    if include_snippets:
        for label, detail in SNIPPETS.get(family, []):
            token = label.strip()
            if prefix and not token.lower().startswith(prefix.lower()):
                continue
            candidates.append(_make_candidate(
                label, "snippet", family, "snippet", detail=detail,
            ))

    result = validate_codecomp(candidates, language, prefix)
    ordered = determinism_codecomp(result["valid"])
    if isinstance(max_items, int) and max_items > 0:
        ordered = ordered[:max_items]

    payload = {
        "file_id": file_id,
        "version": version,
        "position": offset,
        "prefix": prefix,
        "context": context,
        "candidates": ordered,
        "rejected": result["rejected"],
        "cache_hit": False,
    }
    if cache is not None:
        cache_put(cache, file_id, version, cache_key, payload)
    return payload


# ---------------------------------------------------------------------------
# 流水线：校验与语言过滤
# ---------------------------------------------------------------------------

def validate_codecomp(candidates=None, language=None, prefix=None):
    """校验候选：去重、去空、按前缀与语言过滤。"""
    kept, dropped = filter_by_language(_as_list(candidates), language)
    valid, seen = [], set()
    for candidate in kept:
        label = candidate.get("label")
        if not isinstance(label, str) or not label.strip():
            dropped.append({"candidate": candidate, "reason": "empty_label"})
            continue
        if prefix and not label.lower().startswith(str(prefix).lower()):
            dropped.append({"candidate": candidate,
                            "reason": "prefix_mismatch"})
            continue
        dedup_key = (label, candidate.get("kind"))
        if dedup_key in seen:
            dropped.append({"candidate": candidate, "reason": "duplicate"})
            continue
        seen.add(dedup_key)
        valid.append(candidate)
    return {"valid": valid, "rejected": dropped}


# ---------------------------------------------------------------------------
# 流水线：渲染弹窗
# ---------------------------------------------------------------------------

def render_codecomp(candidates=None, cursor=None, viewport=None,
                    max_visible=10, gap=2):
    """结合光标避让规则渲染补全弹窗与可见条目。"""
    items = [c for c in _as_list(candidates) if isinstance(c, dict)]
    max_visible = max_visible if isinstance(max_visible, int) \
        and max_visible > 0 else 10
    visible_items = items[:max_visible]
    width = max(
        [12] + [len(str(c.get("label", ""))) + 4 for c in visible_items]
    )
    geometry = cdc_cursor_avoid(
        cursor,
        {"width": width, "height": max(1, len(visible_items))},
        viewport,
        gap=gap,
    )
    rendered = [
        "%s%s" % (
            c.get("label", ""),
            "  (%s)" % c["kind"] if c.get("kind") else "",
        )
        for c in visible_items
    ]
    return {
        "popup": geometry["popup"],
        "placement": geometry["placement"],
        "overlaps_cursor": geometry["overlaps_cursor"],
        "items": visible_items,
        "rendered": rendered,
        "truncated": len(items) > len(visible_items),
        "total": len(items),
    }


# ---------------------------------------------------------------------------
# 流水线：度量
# ---------------------------------------------------------------------------

def _quantile(sorted_values, q):
    if not sorted_values:
        return 0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = q * (len(sorted_values) - 1)
    low = int(rank)
    high = min(low + 1, len(sorted_values) - 1)
    frac = rank - low
    return sorted_values[low] * (1 - frac) + sorted_values[high] * frac


def metrics_codecomp(events=None):
    """从补全事件流计算计数、接受率与延迟分位数。"""
    events = _as_list(events)
    counts = {"show": 0, "accept": 0, "cancel": 0, "error": 0}
    latencies, cache_hits, cache_total = [], 0, 0
    for event in events:
        if not isinstance(event, dict):
            continue
        kind = event.get("type", event.get("event", ""))
        if kind in counts:
            counts[kind] += 1
        latency = event.get("latency_ms")
        if isinstance(latency, (int, float)):
            latencies.append(float(latency))
        if "cache_hit" in event:
            cache_total += 1
            if event["cache_hit"]:
                cache_hits += 1
    latencies.sort()
    total_shown = counts["show"]
    return {
        "events": len(events),
        "counts": counts,
        "acceptance_rate": (counts["accept"] / total_shown)
        if total_shown else 0.0,
        "latency_avg": sum(latencies) / len(latencies) if latencies else 0.0,
        "latency_p50": _quantile(latencies, 0.50),
        "latency_p95": _quantile(latencies, 0.95),
        "cache_hit_rate": (cache_hits / cache_total) if cache_total else 0.0,
    }


# ---------------------------------------------------------------------------
# 流水线：审计
# ---------------------------------------------------------------------------

def audit_codecomp(event=None, trail=None):
    """把一条事件归一化后追加到审计链，返回新的审计链（不改输入）。"""
    new_trail = _as_list(trail)
    if not isinstance(event, dict):
        record = {"type": "unknown", "payload": event}
    else:
        record = dict(event)
    record.setdefault("type", "unknown")
    record["seq"] = len(new_trail)
    new_trail.append(record)
    return new_trail


# ---------------------------------------------------------------------------
# 流水线：兜底
# ---------------------------------------------------------------------------

def fallback_codecomp(document=None, position=None, language=None):
    """主流程无候选时的语言兜底建议。"""
    if isinstance(document, dict):
        lang = language or document.get("language")
    else:
        lang = language
    family = _family_of(lang)
    candidates = []
    for keyword in KEYWORDS.get(family, []):
        candidates.append(_make_candidate(
            keyword, "keyword", family, "fallback",
        ))
    for label, detail in SNIPPETS.get(family, []):
        candidates.append(_make_candidate(
            label, "snippet", family, "fallback", detail=detail,
        ))
    if not candidates:  # 极端未知语言：给中性片段，标双语族可用。
        for label in ("return", "if", "for"):
            candidates.append({
                "label": label, "kind": "keyword",
                "family": family, "origin": "fallback",
            })
    return {
        "language": lang,
        "family": family,
        "fallback": True,
        "candidates": determinism_codecomp(candidates),
    }


# ---------------------------------------------------------------------------
# 流水线：确定性排序
# ---------------------------------------------------------------------------

def determinism_codecomp(candidates=None, seed=0):
    """对候选做稳定排序：同输入永远得到同顺序的新列表。"""
    items = [c for c in _as_list(candidates) if isinstance(c, dict)]

    def sort_key(candidate):
        rank = KIND_RANK.get(candidate.get("kind", ""), 99)
        label = str(candidate.get("label", ""))
        return (rank, label.lower(), label)

    return sorted(items, key=sort_key)


# ---------------------------------------------------------------------------
# 流水线：事件重放
# ---------------------------------------------------------------------------

def replay_codecomp(events=None):
    """按顺序重放编辑/补全事件，验证版本失效与补全行为的确定性。

    支持的事件：
      * ``{"type": "open", "file_id", "language", "source"}``
      * ``{"type": "edit", "file_id", "source"}`` —— 版本自动 +1 并失效缓存
      * ``{"type": "complete", "file_id", "position"}``
      * ``{"type": "accept", "label"}``
    整个重放不读取时钟，同样的事件序列必然得到同样的最终状态。
    """
    cache = _fresh_cache()
    documents = {}
    accepted = []
    completions = []
    errors = []

    for index, event in enumerate(_as_list(events)):
        if not isinstance(event, dict):
            errors.append({"index": index, "reason": "not_an_event"})
            continue
        kind = event.get("type")
        file_id = str(event.get("file_id", "_default"))

        if kind == "open":
            doc = load_codecomp(
                event.get("source", ""), file_id,
                event.get("language"), event.get("version", 0),
            )
            documents[file_id] = doc
            cdc_version_invalidate(cache, file_id, doc["version"])
        elif kind == "edit":
            doc = documents.get(file_id)
            if doc is None:
                errors.append({"index": index, "reason": "unknown_file"})
                continue
            new_version = event.get("version", doc["version"] + 1)
            doc = load_codecomp(
                event.get("source", doc["source"]), file_id,
                event.get("language", doc["language"]), new_version,
            )
            documents[file_id] = doc
            cdc_version_invalidate(cache, file_id, doc["version"])
        elif kind == "complete":
            doc = documents.get(file_id)
            if doc is None:
                errors.append({"index": index, "reason": "unknown_file"})
                continue
            result = build_codecomp(doc, event.get("position"), cache)
            completions.append({
                "index": index,
                "file_id": file_id,
                "version": doc["version"],
                "prefix": result["prefix"],
                "labels": [c["label"] for c in result["candidates"]],
                "cache_hit": result["cache_hit"],
            })
        elif kind == "accept":
            accepted.append(event.get("label"))
        else:
            errors.append({"index": index, "reason": "unknown_event_type"})

    return {
        "documents": {
            fid: {"version": doc["version"],
                  "language": doc["language"],
                  "length": len(doc["source"])}
            for fid, doc in documents.items()
        },
        "cache_versions": {
            fid: bucket["version"] for fid, bucket in cache["files"].items()
        },
        "cache_entries": {
            fid: sorted(bucket["entries"].keys())
            for fid, bucket in cache["files"].items()
        },
        "completions": completions,
        "accepted": accepted,
        "errors": errors,
        "events_applied": len(_as_list(events)),
    }
