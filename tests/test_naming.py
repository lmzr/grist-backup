"""Filename building: `_sanitize` and `_default_filename`. Pure, no I/O."""

import re

import pytest

from grist_backup.cli import _default_filename, _sanitize


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Budget", "Budget"),
        ("a/b", "a_b"),
        ("a\\b", "a_b"),
        ("a:b", "a_b"),
        ('a*b?c"d<e>f|g', "a_b_c_d_e_f_g"),
        ("a\x00b\x1fc", "a_b_c"),
        ("a//b", "a_b"),  # runs of unsafe chars collapse into one underscore
        ("  spaced  ", "spaced"),
        ("...dots...", "dots"),
        ("", "_"),
        ("///", "_"),
        ("...", "_"),
    ],
)
def test_sanitize(raw, expected):
    assert _sanitize(raw) == expected


def test_sanitize_never_returns_empty_or_separators():
    for raw in ("", "/", "\\", ".", "..", "   "):
        out = _sanitize(raw)
        assert out
        assert "/" not in out
        assert out not in (".", "..")


def test_default_filename_compressed():
    name = _default_filename("Budget", compress=True, timestamp_format="%Y-%m-%d")
    assert re.fullmatch(r"Budget_\d{4}-\d{2}-\d{2}\.grist\.xz", name)


def test_default_filename_uncompressed():
    name = _default_filename("Budget", compress=False, timestamp_format="%Y-%m-%d")
    assert re.fullmatch(r"Budget_\d{4}-\d{2}-\d{2}\.grist", name)


def test_default_filename_honors_custom_timestamp_format():
    name = _default_filename("Budget", compress=True, timestamp_format="FIXED")
    assert name == "Budget_FIXED.grist.xz"


def test_default_filename_sanitizes_doc_name():
    name = _default_filename("A/B:C", compress=True, timestamp_format="T")
    assert name == "A_B_C_T.grist.xz"
