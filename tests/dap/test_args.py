"""Tests for dataclass-driven DAP argument parsing helpers."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from pyrung.dap.args import parse_args


class _ParseError(ValueError):
    pass


@dataclass
class _LaunchArgs:
    program: str


@dataclass
class _VariablesArgs:
    variablesReference: int
    optionalName: str | None = None


def test_parse_args_parses_required_field() -> None:
    parsed = parse_args(_LaunchArgs, {"program": "x.py"}, error=_ParseError)
    assert parsed.program == "x.py"


def test_parse_args_rejects_omitted_required_field() -> None:
    with pytest.raises(_ParseError, match="Missing required field: program"):
        parse_args(_LaunchArgs, {}, error=_ParseError)


def test_parse_args_rejects_invalid_type() -> None:
    with pytest.raises(_ParseError, match="Field program cannot take a value of type int"):
        parse_args(_LaunchArgs, {"program": 123}, error=_ParseError)


def test_parse_args_accepts_none_for_optional_field() -> None:
    parsed = parse_args(
        _VariablesArgs,
        {"variablesReference": 1, "optionalName": None},
        error=_ParseError,
    )
    assert parsed.optionalName is None


def test_parse_args_requires_mapping_inputs() -> None:
    with pytest.raises(_ParseError, match="Arguments must be an object"):
        parse_args(_LaunchArgs, 1, error=_ParseError)
