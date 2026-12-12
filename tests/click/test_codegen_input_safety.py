"""Untrusted CSV is instruction data, not an extension of Python syntax."""

from __future__ import annotations

import ast
import csv
from pathlib import Path

import pytest
from laddercodec import CSV_HEADER

from pyrung.click import ladder_to_pyrung, ladder_to_pyrung_project
from pyrung.click.ladder.types import LadderBundle


def _rows(token: str, condition: str = "-") -> tuple[tuple[str, ...], ...]:
    return (
        CSV_HEADER,
        tuple(["R", condition] + ["-"] * 30 + [token]),
    )


def _bundle(token: str, condition: str = "-") -> LadderBundle:
    return LadderBundle(main_rows=_rows(token, condition), subroutine_rows=())


@pytest.mark.parametrize(
    "token",
    [
        "math(len([]),DS1)",
        "math(__import__('os'),DS1)",
        "math((lambda: 1)(),DS1)",
        "math([x for x in []],DS1)",
        "math((x := 1),DS1)",
        "math(DS1.__class__,DS2)",
        'copy(f"{len([])}",TXT1)',
        """copy('"' + len([]) + '"',TXT1)""",
        'math(1 # "quoted comment",DS1)',
        "copy(1,DS1,convert=len([]))",
        "copy(ModbusAddress(offset=len([])),DS1)",
        "print(1)",
    ],
)
@pytest.mark.parametrize("project", [False, True])
def test_csv_rejects_python_syntax(token: str, project: bool, tmp_path: Path) -> None:
    source = tmp_path / "main.csv"
    with source.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerows(_rows(token))
    generate = ladder_to_pyrung_project if project else ladder_to_pyrung
    with pytest.raises(ValueError):
        generate(source)


def test_condition_cannot_introduce_python_calls() -> None:
    with pytest.raises(ValueError, match="Unsupported CSV operand"):
        ladder_to_pyrung(_bundle("out(Y001)", "len([])==0"))


def _text_argument(code: str, name: str) -> object:
    tree = ast.parse(code)
    call = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name
    )
    assert isinstance(call.args[0], ast.Constant)
    return call.args[0].value


_STRING_VALUES = [
    'a "quoted" value, with (parentheses)',
    "C:\\new\\test\\",
    '";len([]);#',
    "Unicode: \u03bb",
]


@pytest.mark.parametrize("value", _STRING_VALUES)
def test_click_string_values_remain_literal_data(value: str) -> None:
    # A Copy keeps its text as typed, with no escape for a quote.
    token = 'copy("' + value + '",TXT1)'
    assert _text_argument(ladder_to_pyrung(_bundle(token)), "copy") == value


@pytest.mark.parametrize("value", _STRING_VALUES)
def test_a_fill_text_reads_a_doubled_quote_as_one(value: str) -> None:
    token = 'fill("' + value.replace('"', '""') + '",TXT1..TXT2)'
    assert _text_argument(ladder_to_pyrung(_bundle(token)), "fill") == value


def test_a_copy_text_that_looks_like_python_stays_text() -> None:
    # laddercodec reads this source as the text a"+str(1)+"b, so the import does too.
    code = ladder_to_pyrung(_bundle('copy("a"+str(1)+"b",TXT1)'))
    assert _text_argument(code, "copy") == 'a"+str(1)+"b'


def test_raw_instruction_fields_that_are_not_hex_bytes_are_refused() -> None:
    # laddercodec reads a raw() field only as hex bytes, so no other text reaches the code.
    with pytest.raises(ValueError, match="is not hex bytes"):
        ladder_to_pyrung(_bundle("raw(Future,field=';len([]);#)"))


@pytest.mark.parametrize("nickname", ['a"+str(1)+"b', "name\nlen([])\r#", "C:\\new"])
def test_range_nickname_is_a_literal(nickname: str, tmp_path: Path) -> None:
    nickname_csv = tmp_path / "nicknames.csv"
    with nickname_csv.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            ["Address", "Data Type", "Nickname", "Initial Value", "Retentive", "Address Comment"]
        )
        writer.writerow(["DS1", "INT", nickname, "", "Yes", ""])
    code = ladder_to_pyrung(_bundle("fill(0,DS1..DS2)"), nickname_csv=nickname_csv)
    tree = ast.parse(code)
    names = [
        keyword.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        for keyword in node.keywords
        if keyword.arg == "name"
    ]
    assert any(isinstance(name, ast.Constant) and name.value == nickname for name in names)
    assert not any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"str", "len"}
        for node in ast.walk(tree)
    )


def test_a_subroutine_name_with_a_quote_is_refused() -> None:
    # laddercodec reads a call() name only without a quote, so a name can't end the string.
    token = 'call("Pump"" + str(1) + """)'
    bundle = LadderBundle(main_rows=_rows(token), subroutine_rows=())
    with pytest.raises(ValueError, match="as a Call instruction"):
        ladder_to_pyrung(bundle)


def test_subroutine_name_is_data_in_both_output_formats() -> None:
    # A CLICK subroutine name has at most 24 characters.
    name = "Pump+str(1)+len([]) #"
    token = 'call("' + name + '")'
    bundle = LadderBundle(main_rows=_rows(token), subroutine_rows=((name, _rows("out(Y001)")),))
    sources = [ladder_to_pyrung(bundle)]
    sources.extend(
        source for path, source in ladder_to_pyrung_project(bundle).items() if path.endswith(".py")
    )
    declarations = []
    for source in sources:
        tree = ast.parse(source)
        declarations.extend(
            node.args[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "subroutine"
        )
    assert len(declarations) == 2
    assert all(isinstance(node, ast.Constant) and node.value == name for node in declarations)


@pytest.mark.parametrize(
    "expression",
    [
        "DS1 + 2 * (DS2 - 1)",
        "DS1 ^ 2",
        "DS1 MOD 3",
        "DH1 AND FFFFh",
        "DH1 XOR DH2",
        "SUM(DS1:DS4)",
        "SQRT(DS1)",
        "SIN(PI)",
        "DH[DS1] + 1",
        "SQRT(DS1) + SIN(DS2)",
        "DH[DS1] + DH[DS2]",
        "MAX(DS1:DS4)",
        "MIN ( DS1 : DS4 )",
        "MDN(DD1:DD4)",
        "AVG(DF1:DF4)",
        "SUM(C1:C8)",
        "ABS(DS1)",
        "MAX ( DS1 : DS4 ) + ABS(DS5)",
        "ABS ( DS1 )",
        "SQRT ( DS1 ) + SIN ( DS2 )",
        "LSH ( DH1 , 2 )",
        "RAND ( 1 , 100 )",
        "RAND ( DS1 , DS2 ) * 2",
        "DS1 + 2 * ( DS2 - 1 )",
        "- ( DS1 + 2 )",
    ],
)
def test_supported_click_expressions_still_generate(expression: str) -> None:
    code = ladder_to_pyrung(_bundle(f"math({expression},DS10)"))
    ast.parse(code)


@pytest.mark.parametrize(
    ("spaced", "bare"),
    [
        ("ABS ( DS1 )", "ABS(DS1)"),
        ("ABS ( DS50 - 5 ) * 2", "ABS(DS50 - 5) * 2"),
        ("SQRT ( DS1 ) + SIN ( PI )", "SQRT(DS1) + SIN(PI)"),
        ("LSH ( DH1 , 2 )", "LSH(DH1,2)"),
        ("RAND ( DS1 , 100 )", "RAND(DS1,100)"),
        ("SUM ( DS1 : DS4 ) + ABS ( DS5 )", "SUM(DS1:DS4) + ABS(DS5)"),
        ("DS1 * ( DS2 + 1 )", "DS1 * (DS2 + 1)"),
        ("DS1 MOD ( DS2 + 1 )", "DS1 MOD (DS2 + 1)"),
        ("- ( DS1 + 2 )", "-(DS1 + 2)"),
        ("DS1 * - ( DS2 + 1 )", "DS1 * -(DS2 + 1)"),
        ("ABS ( DH[DS1] )", "ABS(DH[DS1])"),
    ],
)
def test_click_spaced_formula_imports_like_bare(spaced: str, bare: str) -> None:
    """Import a spaced formula like its bare form. CLICK writes NAME ( a , b ) and ( a + b ), but a
    hand-written CSV may not.
    """
    assert ladder_to_pyrung(_bundle(f"math({spaced},DS10)")) == ladder_to_pyrung(
        _bundle(f"math({bare},DS10)")
    )
