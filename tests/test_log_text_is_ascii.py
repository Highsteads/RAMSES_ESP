#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_log_text_is_ascii.py
# Description: Every piece of text the plugin's code builds - Event Log lines, Pushover
#              texts and device states alike - is plain ASCII, the house rule for log text.
#              Comments and docstrings are free to use any character, because nothing
#              ever shows them, so only the other string literals are checked.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import ast
import glob
import io
import os
import tokenize

from conftest import SERVER_PLUGIN

# Python 3.12 and later split an f-string into pieces; FSTRING_MIDDLE holds its text.
_TEXT_TOKENS = {tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", tokenize.STRING)}


def _docstring_lines(tree):
    """The line numbers of every docstring in the module."""
    lines = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                                 ast.AsyncFunctionDef)):
            continue
        first = node.body[0] if node.body else None
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
                and isinstance(first.value.value, str):
            lines.update(range(first.lineno, first.end_lineno + 1))
    return lines


def _non_ascii_text(path):
    """(line, text) for every string literal outside a docstring that is not ASCII."""
    with open(path, encoding="utf-8") as fh:
        source = fh.read()
    docstrings = _docstring_lines(ast.parse(source))
    found = []
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type in _TEXT_TOKENS and tok.start[0] not in docstrings \
                and not tok.string.isascii():
            found.append((tok.start[0], tok.string))
    return found


def test_the_check_finds_a_non_ascii_log_line(tmp_path):
    """The check itself must be able to fail, or a pass means nothing."""
    sample = tmp_path / "sample.py"
    sample.write_text(
        'def f(log, exc):\n'
        '    """A docstring may say — anything."""\n'
        '    # So may a comment — like this one.\n'
        '    log.error(f"Unhandled error — carrying on: {exc}")\n'
        '    log.info("plain")\n',
        encoding="utf-8")
    found = _non_ascii_text(str(sample))
    assert [line for line, _text in found] == [4]


def test_every_text_the_plugin_builds_is_ascii():
    files = sorted(glob.glob(os.path.join(SERVER_PLUGIN, "*.py")))
    assert files, "no plugin code found"
    offenders = [f"{os.path.basename(path)}:{line}: {text[:70]!r}"
                 for path in files for line, text in _non_ascii_text(path)]
    assert offenders == []
