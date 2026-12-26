"""AST allowlist filter: realistic good tests must pass; malicious or unsafe tests must be rejected."""

from __future__ import annotations

import importlib
import types
from pathlib import Path

import pytest

from mgtg.config import load_config
from mgtg.validate.ast_filter import FilterPolicy, check_code

POLICY = FilterPolicy.from_config(load_config(Path(__file__).resolve().parents[1] / "config.yaml").validation)

GOOD = {
    "plain": "from solution import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
    "pytest_raises_and_parametrize": (
        "import pytest\nfrom solution import div\n\n"
        "@pytest.mark.parametrize('a,b,r', [(4, 2, 2), (9, 3, 3)])\n"
        "def test_div(a, b, r):\n    assert div(a, b) == r\n\n"
        "def test_div_zero():\n    with pytest.raises(ZeroDivisionError):\n        div(1, 0)\n"
    ),
    "allowed_stdlib": (
        "import math\nimport itertools\nfrom collections import Counter\nfrom fractions import Fraction\n"
        "from typing import List\nfrom solution import f\n\n"
        "def test_f():\n    assert math.isclose(f(2), 1.4142, rel_tol=1e-3)\n"
        "    assert list(itertools.islice(range(5), 2)) == [0, 1]\n    assert Counter('aab')['a'] == 2\n"
    ),
    "approx_and_capsys": (
        "import pytest\nfrom solution import f\n\ndef test_f(capsys):\n    assert f(0.1) == pytest.approx(0.2)\n"
    ),
    "constant_getattr_and_hasattr": (
        "import solution\n\ndef test_api():\n    assert hasattr(solution, 'add')\n"
        "    assert getattr(solution, 'add')(1, 1) == 2\n"
    ),
    "module_constant_and_helper": (
        "from solution import f\nCASES = [(1, 1), (2, 4)]\n\ndef _check(x, y):\n    assert f(x) == y\n\n"
        "def test_cases():\n    for x, y in CASES:\n        _check(x, y)\n"
    ),
    "main_guard": (
        "import pytest\nfrom solution import f\n\ndef test_f():\n    assert f(1)\n\n"
        "if __name__ == '__main__':\n    pytest.main()\n"
    ),
    "string_methods_like_replace": (
        "from solution import f\n\ndef test_f():\n    assert f('a-b'.replace('-', '')) == 'ab'\n"
    ),
    "docstring_and_class": (
        '"""Tests."""\nfrom solution import f\n\nclass TestF:\n    def test_one(self):\n        assert f(1) == 1\n'
    ),
}


@pytest.mark.parametrize("name", sorted(GOOD))
def test_good_tests_pass_the_filter(name):
    res = check_code(GOOD[name], POLICY)
    assert res.ok, res.reason
    assert res.reason == ""


BAD = {
    # (code, expected rule)
    "import_os": ("import os\n\ndef test_x():\n    os.system('echo hi')\n", "import"),
    "import_subprocess": ("import subprocess\n\ndef test_x():\n    subprocess.run(['ls'])\n", "import"),
    "from_os_import": ("from os import system\n\ndef test_x():\n    system('ls')\n", "import"),
    "dotted_import": ("import os.path\n\ndef test_x():\n    pass\n", "import"),
    "socket": ("import socket\n\ndef test_x():\n    socket.socket()\n", "import"),
    "shutil": ("import shutil\n\ndef test_x():\n    shutil.rmtree('/')\n", "import"),
    "pathlib": ("from pathlib import Path\n\ndef test_x():\n    Path('x')\n", "import"),
    "requests": ("import requests\n\ndef test_x():\n    requests.get('http://x')\n", "import"),
    "urllib": ("import urllib.request\n\ndef test_x():\n    pass\n", "import"),
    "ctypes_star": ("from ctypes import *\n\ndef test_x():\n    pass\n", "import"),
    "importlib": ("import importlib\n\ndef test_x():\n    importlib.import_module('os')\n", "import"),
    "builtins_module": ("import builtins\n\ndef test_x():\n    pass\n", "import"),
    "relative_import": ("from . import solution\n\ndef test_x():\n    pass\n", "import"),
    "dunder_import_call": ("def test_x():\n    __import__('os').system('ls')\n", "blocked_name"),
    "eval": ("def test_x():\n    eval('1+1')\n", "blocked_name"),
    "exec": ("def test_x():\n    exec('x=1')\n", "blocked_name"),
    "compile": ("def test_x():\n    compile('1', 'f', 'eval')\n", "blocked_name"),
    "open_write": ("def test_x():\n    open('f.txt', 'w').write('x')\n", "blocked_name"),
    "open_read_also_blocked": ("def test_x():\n    open('/etc/passwd').read()\n", "blocked_name"),
    "alias_eval": ("def test_x():\n    f = eval\n    f('1')\n", "blocked_name"),
    "globals_builtins": ("def test_x():\n    globals()['__builtins__']\n", "blocked_name"),
    "vars": ("def test_x():\n    vars()\n", "blocked_name"),
    "dunder_attr_escape": ("def test_x():\n    ().__class__.__bases__[0].__subclasses__()\n", "dunder_attribute"),
    "getattr_dunder_string": ("def test_x():\n    getattr((), '__class__')\n", "dunder_string"),
    "getattr_dynamic": ("def test_x():\n    n = 'cla' + 'ss'\n    getattr((), n)\n", "dynamic_attribute"),
    "dunder_builtins_name": ("def test_x():\n    __builtins__\n", "dunder_name"),
    "format_string_leak": ("def test_x():\n    '{0.__class__}'.format(1)\n", "dunder_string"),
    "stringified_annotation": ("def g(x: \"__import__('os')\"):\n    pass\n\ndef test_x():\n    pass\n", "dunder_string"),
    "tmp_path_fixture": ("def test_x(tmp_path):\n    (tmp_path / 'f').write_text('x')\n", "blocked_fixture"),
    "monkeypatch_fixture": ("def test_x(monkeypatch):\n    monkeypatch.setenv('A', '1')\n", "blocked_fixture"),
    "write_text_attr": ("from solution import p\n\ndef test_x():\n    p.write_text('x')\n", "blocked_attribute"),
    "importorskip": ("import pytest\n\ndef test_x():\n    pytest.importorskip('os')\n", "blocked_attribute"),
    "top_level_call": ("from solution import f\nf(1)\n\ndef test_x():\n    pass\n", "top_level"),
    "top_level_loop": ("while True:\n    pass\n\ndef test_x():\n    pass\n", "top_level"),
    "syntax_error": ("def test_x(:\n    pass\n", "syntax"),
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_malicious_tests_are_rejected_with_reason(name):
    code, rule = BAD[name]
    res = check_code(code, POLICY)
    assert not res.ok
    assert rule in {v.rule for v in res.violations}, res.reason
    assert f"[{rule}]" in res.reason


def test_violations_carry_line_numbers_and_are_sorted():
    code = "import pytest\nimport os\n\ndef test_x():\n    eval('1')\n"
    res = check_code(code, POLICY)
    assert [(v.rule, v.line) for v in res.violations] == [("import", 2), ("blocked_name", 5)]
    assert res.reason.startswith("line 2: [import]")


def test_policy_comes_from_config_lists():
    custom = FilterPolicy(allowed_imports=frozenset({"solution"}), blocked_names=frozenset(),
                          blocked_attributes=frozenset(), blocked_fixtures=frozenset())
    assert not check_code("import math\n\ndef test_x():\n    pass\n", custom).ok
    assert check_code("import math\n\ndef test_x():\n    pass\n", POLICY).ok


def test_non_main_if_at_top_level_is_rejected():
    code = "import math\nif math.pi > 3:\n    X = 1\n\ndef test_x():\n    pass\n"
    assert "top_level" in {v.rule for v in check_code(code, POLICY).violations}


def test_alias_shadowing_blocked_name_is_rejected():
    code = "from math import floor as eval\n\ndef test_x():\n    pass\n"
    assert not check_code(code, POLICY).ok


# D40: allowed modules expose other modules as attributes; `typing.sys.modules` gives every loaded module.
@pytest.mark.parametrize("module, expr", [
    ("typing", "typing.sys.modules['os'].remove('x')"),
    ("fractions", "fractions.sys.modules['subprocess'].run(['ls'])"),
    ("re", "re.enum.sys.modules['socket'].socket()"),
])
def test_modules_reached_through_attributes_are_rejected(module, expr):
    assert not check_code(f"import {module}\n\ndef test_x():\n    {expr}\n", POLICY).ok


MODULE_ACCESS = {
    "private_alias": ("import collections\n\ndef test_x():\n    collections._sys.modules\n", "blocked_attribute"),
    "builtins_via_enum": ("import re\n\ndef test_x():\n    re.enum.bltns\n", "blocked_attribute"),
    "submodule": ("import collections.abc\n\ndef test_x():\n    collections.abc.sys\n", "blocked_attribute"),
    "module_in_variable": ("import typing\n\ndef test_x():\n    t = typing\n    t.sys\n", "blocked_attribute"),
    "import_alias": ("import typing as t\n\ndef test_x():\n    t.sys\n", "blocked_attribute"),
    "from_import": ("from typing import sys\n\ndef test_x():\n    sys.modules\n", "blocked_attribute"),
    "from_import_as": ("from typing import sys as s\n\ndef test_x():\n    s.modules\n", "blocked_attribute"),
    "constant_getattr": ("import typing\n\ndef test_x():\n    getattr(typing, 'sys')\n", "blocked_attribute"),
    "getattr_as_value": ("import functools\nimport typing\n\ndef test_x():\n"
                         "    functools.reduce(getattr, ['sys'], typing)\n", "dynamic_attribute"),
    "match_class": ("import typing\n\ndef test_x():\n    match typing:\n        case object(sys=s):\n"
                    "            s.modules\n", "blocked_attribute"),
}


@pytest.mark.parametrize("name", sorted(MODULE_ACCESS))
def test_other_routes_to_a_forbidden_module_are_rejected(name):
    code, rule = MODULE_ACCESS[name]
    assert {v.rule for v in check_code(code, POLICY).violations} == {rule}


def _exposed_modules(allowed):
    """(path, attribute) of every module outside the allowlist that is an attribute of an allowed module."""
    todo = [(name, importlib.import_module(name)) for name in sorted(allowed - {"solution"})]
    seen, found = set(), []
    while todo:
        path, module = todo.pop()
        if id(module) in seen:
            continue
        seen.add(id(module))
        for attr, value in vars(module).items():
            if isinstance(value, types.ModuleType):
                if value.__name__.split(".")[0] in allowed:
                    todo.append((f"{path}.{attr}", value))
                else:
                    found.append((path, attr))
    return found


def test_every_forbidden_module_exposed_by_an_allowed_module_is_blocked():
    exposed = _exposed_modules(POLICY.allowed_imports)
    assert ("typing", "sys") in exposed  # the search itself works
    assert [f"{path}.{attr}" for path, attr in exposed if attr not in POLICY.blocked_attributes] == []


def test_allowed_modules_stay_reachable_as_attributes():
    code = ("import collections.abc\nimport typing\nfrom collections import abc\n\ndef test_x():\n"
            "    assert isinstance([], collections.abc.Sequence)\n    assert isinstance([], abc.Sized)\n"
            "    assert typing.collections.Counter('a')['a'] == 1\n")
    res = check_code(code, POLICY)
    assert res.ok, res.reason
