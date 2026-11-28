"""Define the helper functions that generated code calls, once for every renderer.

``code.py`` (helpers inline), ``pyrung_rt.py`` (every helper) and the in-process
kernel all emit these same definitions.  Each one picks the helpers it needs.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from pyrung.circuitpy.codegen._constants import (
    _DINT_MAX,
    _DINT_MIN,
    _HELPER_ORDER,
    _INT_MAX,
    _INT_MIN,
)
from pyrung.core.expression import DOUBLE_INT_LIMIT, POW_EXACT_MAX, POW_LOG_LIMIT
from pyrung.core.storage import NOT_A_CHAR, REAL_MAX, TXT_CHARS, WORD_STORE_FLOOR

#: The characters of the bytes 80h..9Fh, as an ASCII literal.  Every other byte shows the
#: character with its own code, so the generated code keeps only these 32 of
#: ``storage.TXT_CHARS``.
_ROW_80 = ascii(TXT_CHARS[0x80:0xA0])


def _own_code(code: str) -> str:
    """Return source that is True when the code *code* is a byte that shows its own code."""
    return f"({code} < 128 or 159 < {code} < 256)"


def holds_char_source(name: str) -> str:
    """Return Python source that is True when a Char can hold the value in *name*.

    It makes the test that ``pyrung.core.storage.holds_char`` makes, so the generated
    code and the scan accept the same values.
    """
    return (
        f'(isinstance({name}, str) and ({name} == "" or '
        f"(len({name}) == 1 and ({_own_code(f'ord({name})')} or {name} in {_ROW_80}))))"
    )


def txt_byte_source(name: str) -> str:
    """Return Python source for the byte of the Char character in *name*.

    It is ``storage.char_to_byte`` for a character that a Char holds.
    """
    code = f"ord({name})"
    return f"({code} if {_own_code(code)} else 128 + {_ROW_80}.index({name}))"


def txt_char_source(code: str) -> str:
    """Return Python source for the character that a Char shows for the byte in *code*.

    It is ``storage.byte_to_char`` for a byte 0..255.  *code* is read more than once.
    """
    return f"(chr({code}) if {code} < 128 or {code} > 159 else {_ROW_80}[{code} - 128])"


_HELPER_DEFS: dict[str, list[str]] = {
    "_clamp_int": [
        "def _clamp_int(value):",
        "    if value < -32768:",
        "        return -32768",
        "    if value > 32767:",
        "        return 32767",
        "    return int(value)",
        "",
    ],
    "_wrap_int": [
        "def _wrap_int(value, bits, signed):",
        "    mask = (1 << bits) - 1",
        "    v = int(value) & mask",
        "    if signed and v >= (1 << (bits - 1)):",
        "        v -= (1 << bits)",
        "    return v",
        "",
    ],
    "_int_to_float_bits": [
        "def _int_to_float_bits(n):",
        '    return struct.unpack("<f", struct.pack("<I", int(n) & 0xFFFFFFFF))[0]',
        "",
    ],
    "_float_to_int_bits": [
        "def _float_to_int_bits(f):",
        '    return struct.unpack("<I", struct.pack("<f", float(f)))[0]',
        "",
    ],
    "_ascii_char_from_code": [
        "def _ascii_char_from_code(code):",
        "    if code < 0 or code > 255:",
        '        raise ValueError("character code out of range")',
        f"    return {txt_char_source('code')}",
        "",
    ],
    "_as_single_ascii_char": [
        "def _as_single_ascii_char(value):",
        "    if not isinstance(value, str):",
        '        raise ValueError("CHAR value must be a string")',
        f"    if not {holds_char_source('value')}:",
        '        raise ValueError("CHAR value must be blank or one TXT character")',
        '    return value if value != "" else "\\x00"',
        "",
    ],
    "_text_from_source_value": [
        "def _text_from_source_value(value):",
        "    if isinstance(value, str):",
        '        return value if value != "" else "\\x00"',
        '    raise ValueError("text conversion source must resolve to str")',
        "",
    ],
    "_store_numeric_text_digit": [
        "def _store_numeric_text_digit(char, mode):",
        "    _char = _as_single_ascii_char(char)",
        '    if mode == "value":',
        '        if _char == "\\x00":',
        "            return 0",
        '        if _char < "0" or _char > "9":',
        '            raise ValueError("Copy Character Value accepts only digits 0-9")',
        '        return ord(_char) - ord("0")',
        '    if mode == "ascii":',
        f"        return {txt_byte_source('_char')}",
        '    raise ValueError(f"Unsupported text->numeric mode: {mode}")',
        "",
    ],
    "_format_int_text": [
        "def _format_int_text(value, width, suppress_zero, signed=True):",
        "    if suppress_zero:",
        '        return str(value) if signed else f"{value:X}"',
        "    if not signed:",
        '        return f"{value:0{width}X}"',
        "    if value < 0:",
        '        return f"-{abs(value):0{width}d}"',
        '    return f"{value:0{width}d}"',
        "",
    ],
    "_render_text_from_numeric": [
        "def _render_text_from_numeric(",
        "    value,",
        "    *,",
        "    source_type=None,",
        "    suppress_zero=True,",
        "    pad=None,",
        "    exponential=False,",
        "):",
        '    if source_type == "REAL" or isinstance(value, float):',
        "        numeric = float(value)",
        "        if not math.isfinite(numeric):",
        '            return "nan" if numeric != numeric else ("inf" if numeric > 0 else "-inf")',
        '        return f"{numeric:.7E}" if exponential else f"{numeric:.7f}"',
        "",
        "    number = int(value)",
        "    effective_suppress_zero = suppress_zero if pad is None else False",
        "    signed_width = max(pad - 1, 0) if pad is not None and number < 0 else pad",
        "",
        '    if source_type == "WORD":',
        "        width = 4 if pad is None else pad",
        "        return _format_int_text(number & 0xFFFF, width, effective_suppress_zero, False)",
        '    if source_type == "DINT":',
        "        width = 10 if signed_width is None else signed_width",
        "        return _format_int_text(number, width, effective_suppress_zero)",
        '    if source_type == "INT":',
        "        width = 5 if signed_width is None else signed_width",
        "        return _format_int_text(number, width, effective_suppress_zero)",
        "",
        "    if pad is None:",
        '        return str(number) if suppress_zero else f"{number:05d}"',
        "    width = 5 if signed_width is None else signed_width",
        "    return _format_int_text(number, width, False)",
        "",
    ],
    "_termination_char": [
        "def _termination_char(termination_code):",
        "    if termination_code is None:",
        '        return ""',
        "    if isinstance(termination_code, str):",
        "        if len(termination_code) != 1:",
        '            raise ValueError("termination_code must be one character or int ASCII code")',
        "        return _as_single_ascii_char(termination_code)",
        "    if not isinstance(termination_code, int):",
        '        raise TypeError("termination_code must be int, str, or None")',
        "    return _ascii_char_from_code(termination_code)",
        "",
    ],
    "_parse_pack_text_value": [
        "def _parse_pack_text_value(text, dest_type):",
        '    if text == "":',
        '        raise ValueError("empty text cannot be parsed")',
        '    if dest_type in {"INT", "DINT"}:',
        '        _m = re.match(r"([+-]?\\d+)(?:\\.\\d*)?$", text)',
        "        if _m is None:",
        '            raise ValueError("integer parse failed")',
        "        return int(_m.group(1), 10)",
        '    if dest_type == "WORD":',
        # MicroPython's re has no fullmatch.
        '        if re.match(r"[0-9A-Fa-f]+$", text) is None:',
        '            raise ValueError("hex parse failed")',
        "        parsed = int(text, 16)",
        "        if parsed < 0 or parsed > 0xFFFF:",
        '            raise ValueError("hex out of WORD range")',
        "        return parsed",
        '    if dest_type == "REAL":',
        # A number past the REAL range is +/-Inf, and "inf" or "nan" is not a number.
        '        if re.match(r"[+-]?(?:\\d+\\.?\\d*|\\.\\d+)(?:[eE][+-]?\\d+)?$", text) is None:',
        '            raise ValueError("REAL parse failed")',
        "        return _store_real(float(text))",
        '    raise TypeError(f"Unsupported pack_text destination type: {dest_type}")',
        "",
    ],
    "_store_copy_value_to_type": [
        "def _store_copy_value_to_type(value, dest_type):",
        '    if dest_type == "REAL":',
        "        return _store_real(value)",
        '    if dest_type == "CHAR":',
        f"        if not {holds_char_source('value')}:",
        f"            raise RuntimeError({NOT_A_CHAR!r}.format(value))",
        '        return value if value != "" else "\\x00"',
        "    if isinstance(value, float) and not math.isfinite(value):",
        "        # A clamp pins +/-Inf at its bound; NaN, and anything that wraps, is 0.",
        '        if value == value and dest_type == "INT":',
        f"            return {_INT_MAX} if value > 0 else {_INT_MIN}",
        '        if value == value and dest_type == "DINT":',
        f"            return {_DINT_MAX} if value > 0 else {_DINT_MIN}",
        "        value = 0",
        '    if dest_type == "INT":',
        f"        return max({_INT_MIN}, min({_INT_MAX}, int(value)))",
        '    if dest_type == "DINT":',
        f"        return max({_DINT_MIN}, min({_DINT_MAX}, int(value)))",
        '    if dest_type == "WORD":',
        "        return int(value) & 0xFFFF",
        '    if dest_type == "BOOL":',
        "        return bool(value)",
        "    return value",
        "",
    ],
    "_store_int": [
        "def _store_int(value):",
        "    if type(value) is int:",
        f"        return {_INT_MAX} if value > {_INT_MAX} else ({_INT_MIN} if value < {_INT_MIN} else value)",
        "    if type(value) is float and not math.isfinite(value):",
        "        if value != value:",
        "            return 0",
        f"        return {_INT_MAX} if value > 0 else {_INT_MIN}",
        f"    return max({_INT_MIN}, min({_INT_MAX}, int(value)))",
        "",
    ],
    "_store_dint": [
        "def _store_dint(value):",
        "    if type(value) is int:",
        f"        return {_DINT_MAX} if value > {_DINT_MAX} else ({_DINT_MIN} if value < {_DINT_MIN} else value)",
        "    if type(value) is float and not math.isfinite(value):",
        "        if value != value:",
        "            return 0",
        f"        return {_DINT_MAX} if value > 0 else {_DINT_MIN}",
        f"    return max({_DINT_MIN}, min({_DINT_MAX}, int(value)))",
        "",
    ],
    # A Copy of a REAL into a DINT clamps.  A CLICK stores -2147483648 for a NaN.
    "_store_dint_from_real": [
        "def _store_dint_from_real(value):",
        "    if value != value:",
        f"        return {_DINT_MIN}",
        "    return _store_dint(value)",
        "",
    ],
    "_store_word": [
        "def _store_word(value):",
        "    if type(value) is int:",
        "        return value & 0xFFFF",
        "    if type(value) is float and not math.isfinite(value):",
        "        return 0",
        "    return int(value) & 0xFFFF",
        "",
    ],
    # A Copy into a Word from a register clamps a value past 65535.  A value below 0 is
    # first stopped at -32768, and the Word keeps its low 16 bits (storage.py's "word").
    "_store_word_clamped": [
        "def _store_word_clamped(value):",
        "    if type(value) is float and not math.isfinite(value):",
        "        if value != value:",
        "            return 0",
        f"        return 65535 if value > 0 else {WORD_STORE_FLOOR & 0xFFFF}",
        "    value = int(value)",
        "    if value > 65535:",
        "        return 65535",
        f"    if value < {WORD_STORE_FLOOR}:",
        f"        return {WORD_STORE_FLOOR & 0xFFFF}",
        "    return value & 0xFFFF",
        "",
    ],
    "_store_real": [
        "def _store_real(value):",
        "    if type(value) is not float:",
        "        try:",
        "            value = float(value)",
        "        except OverflowError:",
        '            return float("inf") if value > 0 else float("-inf")',
        f"    if value > {REAL_MAX!r}:",
        '        return float("inf")',
        f"    if value < {-REAL_MAX!r}:",
        '        return float("-inf")',
        "    return value",
        "",
    ],
    # A CLICK's Math stores one NaN, whatever made it.  It reads 0xFFFF:0xFFFF over Modbus.
    # Only the desktop kernel uses it (_BOARD_HELPER_DEFS).
    "_computed_real": [
        "_CLICK_NAN = struct.unpack('<f', struct.pack('<I', 0xFFFFFFFF))[0]",
        "",
        "def _computed_real(value):",
        "    if value != value:",
        "        return _CLICK_NAN",
        "    return value",
        "",
    ],
    "_math_func": [
        "class _MathDomainError(ValueError):",
        "    pass",
        "",
        "",
        "def _math_func(func, value):",
        "    try:",
        "        return func(value)",
        "    except ValueError:",
        "        if func in (math.sqrt, math.log, math.log10, math.asin, math.acos):",
        "            raise _MathDomainError()",
        '        return float("nan")',
        "",
    ],
    "_bit_int": [
        "def _bit_int(value):",
        "    if value != value:",
        '        raise OverflowError("cannot convert float NaN to integer")',
        "    return int(value)",
        "",
    ],
    "_shift_count": [
        "def _shift_count(value):",
        "    value = _bit_int(value)",
        "    if value < 0:",
        '        raise OverflowError("negative shift count")',
        "    return value",
        "",
    ],
    # A failing operation in a Math's formula is 0, and the rest of the formula still
    # runs (core CALC_FAULTS).  The operation appends its flag's code (40 SC40,
    # 43 SC43, 46 SC46) to the Math's *flags*.  The Math sets those flags after the
    # formula.  Outside a Math, *flags* is None.
    "_term_fail": [
        "def _term_fail(flags, code):",
        "    if flags is not None:",
        "        flags.append(code)",
        "    return 0",
        "",
    ],
    # A Math's pointer address that went through _dbl is -1 when it is +/-Inf or NaN.
    # Such a value is no address, and -1 is below every block (a block starts at 0 or
    # above).
    "_addr_int": [
        "def _addr_int(addr):",
        "    try:",
        "        return int(addr)",
        "    except (OverflowError, ValueError):",
        "        return -1",
        "",
    ],
    # A Math's division by a divisor that is not a bare tag gives 0 for a divisor of 0,
    # and sets SC40 (core _op_div).
    "_calc_div": [
        "def _calc_div(a, b, flags):",
        "    if b:",
        "        return a / b",
        "    return _term_fail(flags, 40)",
        "",
    ],
    "_calc_floordiv": [
        "def _calc_floordiv(a, b, flags):",
        "    if b:",
        "        return a // b",
        "    return _term_fail(flags, 40)",
        "",
    ],
    # A hex Math's / (core _op_hex_div) rounds the quotient down.  A division by 0 is 0 and
    # sets SC40.  The helper rounds a float with q // 1, because the jit's trace stops at a
    # call to math.floor.
    "_hex_div": [
        "def _hex_div(a, b, flags):",
        "    if b == 0:",
        "        return _term_fail(flags, 40)",
        "    if isinstance(a, int) and isinstance(b, int):",
        "        return a // b",
        "    q = a / b",
        "    return q // 1 if math.isfinite(q) else q",
        "",
    ],
    # A randint() site whose bounds are read gives 0 when the bounds are equal (46, SC46)
    # or are Inf or NaN (43, SC43) (RandIntExpr.evaluate).  The kernel reads the scan's
    # draw.  The board makes its own draw.
    "_rand_term": [
        "def _rand_term(flags, draw, lo, hi):",
        "    try:",
        "        lo = _bit_int(lo)",
        "        hi = _bit_int(hi)",
        "    except OverflowError:",
        "        return _term_fail(flags, 43)",
        "    if lo == hi:",
        "        return _term_fail(flags, 46)",
        "    return draw",
        "",
    ],
    "_rand_draw": [
        "def _rand_draw(flags, lo, hi):",
        "    try:",
        "        lo = _bit_int(lo)",
        "        hi = _bit_int(hi)",
        "    except OverflowError:",
        "        return _term_fail(flags, 43)",
        "    if lo == hi:",
        "        return _term_fail(flags, 46)",
        "    return random.randint(min(lo, hi), max(lo, hi))",
        "",
    ],
    # A Math's MOD (core _op_mod) truncates.  A MOD by 0 is 0 and sets SC46 in a Math.
    # A float 0 has the dividend's sign.  The jit does not trace math.copysign, so the
    # helper multiplies the dividend by 0.0.
    "_mod": [
        "def _mod(a, b, flags):",
        "    if b == 0:",
        "        return _term_fail(flags, 46)",
        "    r = abs(a) % abs(b)",
        "    if r == 0 and type(r) is float:",
        "        return a * 0.0",
        "    return -r if a < 0 else r",
        "",
    ],
    # A Math step past 2 ** 53 becomes the double that a CLICK's Math holds (to_double).
    "_dbl": [
        "def _dbl(value):",
        f"    if type(value) is int and not -{1 << 53} <= value <= {1 << 53}:",
        "        try:",
        "            return float(value)",
        "        except OverflowError:",
        '            return float("inf") if value > 0 else float("-inf")',
        "    return value",
        "",
    ],
    # ABS of an Int or Dint tag at the bottom of its range has no value there.  The ABS
    # is 0, and it sets SC43 in a Math (ABS_OF_TYPE).
    "_abs_int": [
        "def _abs_int(value, floor, flags=None):",
        "    if value == floor:",
        "        return _term_fail(flags, 43)",
        "    return abs(value)",
        "",
    ],
    # A math function that can fail, as _math_func, gives 0 for a domain error and sets
    # SC46 in a Math.  It also gives 0 for an integer too large for a float, and sets SC43
    # in a Math.
    "_permissive_math": [
        "def _permissive_math(func, value, flags=None):",
        "    try:",
        "        return func(value)",
        "    except ValueError:",
        "        if func in (math.sqrt, math.log, math.log10, math.asin, math.acos):",
        "            return _term_fail(flags, 46)",
        '        return float("nan")',
        "    except OverflowError:",
        "        return _term_fail(flags, 43)",
        "",
    ],
    # ** (core _op_pow).  A power of two ints past the double range is +/-Inf.  _pow does
    # not compute one with an exponent above POW_EXACT_MAX or a base past the range.  The
    # tests use only comparisons and %, so the jit can trace them.
    "_pow": [
        "def _pow(base, exp):",
        "    if type(base) is int and type(exp) is int and exp > 0 and (base > 1 or base < -1):",
        f"        if exp > {POW_EXACT_MAX} or not -{DOUBLE_INT_LIMIT} < base < {DOUBLE_INT_LIMIT}:",
        '            return float("-inf") if base < 0 and exp % 2 else float("inf")',
        "        result = base ** exp",
        f"        if -{DOUBLE_INT_LIMIT} < result < {DOUBLE_INT_LIMIT}:",
        "            return result",
        '        return float("-inf") if result < 0 else float("inf")',
        "    try:",
        "        result = base ** exp",
        "    except OverflowError:",
        "        if type(base) is not float and type(exp) is not float:",
        "            raise",
        "        if type(exp) is int:",
        "            odd = exp % 2 == 1",
        "        else:",
        "            odd = exp == int(exp) and int(exp) % 2 == 1",
        '        return float("-inf") if base < 0 and odd else float("inf")',
        "    except ValueError:",
        "        raise _MathDomainError()",
        "    # A negative base to a fractional power is complex on CPython (a",
        "    # board built without complex numbers may raise ValueError instead).",
        "    if type(result) is not float and type(result) is not int:",
        "        raise _MathDomainError()",
        "    return result",
        "",
    ],
    # ** in a Math (core _op_pow_calc): 0 ^ 0 is 0 with no flag.  0 to a negative power
    # is +Inf.  A complex result is 0, and it sets SC46 in a Math.  The helper returns
    # +/-Inf for an integer power past the double range.  It reads only a log and never
    # computes that power (core int_power_past_doubles).  An exponent too large for a
    # float makes the log raise OverflowError.  The power is then 0 with SC43, as in the
    # core.  The jit cannot trace math.log.  So an exponent from POW_EXACT_MAX + 1 to
    # 2 ** 31 - 1 gives Inf without the log, which keeps a literal exponent traceable.
    # In that range, ln|base| * exp is above POW_LOG_LIMIT for every |base| > 1, so the
    # core gives the same Inf.
    "_pow_calc": [
        "def _pow_calc(base, exp, flags):",
        "    if base == 0 and exp <= 0:",
        '        return 0 if exp == 0 else float("inf")',
        "    if type(base) is int and type(exp) is int and exp > 0 and abs(base) > 1:",
        f"        if {POW_EXACT_MAX} < exp <= {2**31 - 1}:",
        "            past = True",
        "        else:",
        "            try:",
        f"                past = math.log(abs(base)) * exp > {POW_LOG_LIMIT!r}",
        "            except OverflowError:",
        "                return _term_fail(flags, 43)",
        "        if past:",
        '            return float("-inf") if base < 0 and exp % 2 else float("inf")',
        "    try:",
        "        return _pow(base, exp)",
        "    except _MathDomainError:",
        "        return _term_fail(flags, 46)",
        "",
    ],
    # An operation that can fail gives 0.  In a Math (*flags*) it also sets its error's
    # flag (core _permissive).
    "_permissive_op": [
        "def _permissive_op(op, a, b, flags=None):",
        "    try:",
        '        if op == "+":',
        "            return a + b",
        '        if op == "-":',
        "            return a - b",
        '        if op == "*":',
        "            return a * b",
        '        if op == "/":',
        "            return a / b",
        '        if op == "//":',
        "            return a // b",
        '        if op == "%":',
        "            return a % b",
        '        if op == "**":',
        "            return _pow(a, b)",
        '        if op == "mod":',
        "            return _mod(a, b, flags)",
        '        if op == "pow0":',
        "            return _pow_calc(a, b, flags)",
        "        a = _bit_int(a)",
        "        b = _bit_int(b)",
        '        if op == "&":',
        "            return a & b",
        '        if op == "|":',
        "            return a | b",
        '        if op == "^":',
        "            return a ^ b",
        '        if op == "~":',
        "            return ~a",
        '        if op == "<<" or op == "lsh":',
        "            return a << _shift_count(b)",
        '        if op == ">>" or op == "rsh":',
        "            return a >> _shift_count(b)",
        '        if op == "lro":',
        "            return (((a & 0xFFFF) << (b % 16)) | ((a & 0xFFFF) >> (16 - (b % 16)))) & 0xFFFF",
        '        if op == "rro":',
        "            return (((a & 0xFFFF) >> (b % 16)) | ((a & 0xFFFF) << (16 - (b % 16)))) & 0xFFFF",
        "    except ZeroDivisionError:",
        "        return _term_fail(flags, 40)",
        "    except OverflowError:",
        "        return _term_fail(flags, 43)",
        "    except _MathDomainError:",
        "        return _term_fail(flags, 46)",
        "    except (ArithmeticError, ValueError):",
        "        return 0",
        "    raise ValueError(op)",
        "",
    ],
    # A read with no element there gets the type's zero.  ``_cond_index_*`` (a rung
    # condition) and ``_read_index_*`` (an instruction's source past its bank) give -1
    # for such an address.
    "_cond_elem": [
        "def _cond_elem(seq, i, default):",
        "    if i < 0:",
        "        return default",
        "    return seq[i]",
        "",
    ],
    "_cond_tag_elem": [
        "def _cond_tag_elem(tags, names, i, default):",
        "    if i < 0:",
        "        return default",
        "    return tags.get(names[i], default)",
        "",
    ],
    "_store_bool": [
        "def _store_bool(value):",
        "    if type(value) is float and not math.isfinite(value):",
        "        return False",
        "    return bool(value)",
        "",
    ],
}


def _with_helper_deps(used: Iterable[str]) -> set[str]:
    """Return *used* plus the helpers they call."""
    needed = set(used)
    if "_store_numeric_text_digit" in needed:
        needed.add("_as_single_ascii_char")
    if "_termination_char" in needed:
        needed.update({"_as_single_ascii_char", "_ascii_char_from_code"})
    if "_render_text_from_numeric" in needed:
        needed.add("_format_int_text")
    if "_store_copy_value_to_type" in needed:
        needed.add("_store_real")
    if "_permissive_op" in needed:
        needed.update({"_shift_count", "_math_func", "_pow", "_mod", "_pow_calc"})
    if needed & {"_rand_term", "_rand_draw", "_shift_count"}:
        needed.add("_bit_int")
    if needed & {"_rand_term", "_rand_draw", "_permissive_op", "_permissive_math"}:
        needed.add("_term_fail")
    if needed & {"_pow_calc", "_abs_int", "_calc_div", "_calc_floordiv", "_hex_div", "_mod"}:
        needed.add("_term_fail")
    if "_pow_calc" in needed:
        needed.add("_pow")
    if "_pow" in needed:
        needed.add("_math_func")
    return needed


def _render_index_helpers(
    ctx: Any, binding: Any, fault_symbol: str | None, fault_global: str | None
) -> list[str]:
    """Return the helpers that turn an address in *binding*'s block into an offset.

    ``_resolve_index_*`` (an instruction's destination): below the block or in a
    gap it sets the address-error flag and raises.  Past the block it raises with
    no flag, and the instruction's guard drops the write.

    ``_read_index_*`` (an instruction's source): as above, but -1 past the block,
    which ``_cond_elem`` reads as the type's zero.

    ``_window_addrs_*`` (the bounds of a dynamic window): the flag and a raise when
    a bound is outside the block, past it too, or when the start is past the end;
    otherwise the window's addresses, without the gaps of a sparse block.

    ``_cond_index_*`` (a rung condition): -1 anywhere outside the block, no flag.
    """
    helper_name = ctx.index_helper_name(binding.block_id)
    message = (
        f'f"Address {{addr}} out of range for {binding.logical_name}'
        f' ({binding.start}-{binding.end})"'
    )
    lines = [f"def {helper_name}(addr):"]
    if fault_global is not None:
        lines.append(f"    global {fault_global}")
    fault_line = [f"        {fault_symbol} = True"] if fault_symbol is not None else []
    lines.append(f"    if addr < {binding.start}:")
    lines.extend(fault_line)
    lines.append(f"        raise IndexError({message})")
    lines.append(f"    if addr > {binding.end}:")
    lines.append(f"        raise IndexError({message})")
    if binding.valid_addresses is not None:
        lines.append(f"    if addr not in {binding.valid_addresses!r}:")
        lines.extend(fault_line)
        lines.append(f"        raise IndexError({message})")
    lines.append(f"    return int(addr) - {binding.start}")
    lines.append("")
    if binding.block_id in ctx.used_read_index_blocks:
        lines.append(f"def {ctx.read_index_helper_name(binding.block_id)}(addr):")
        lines.append(f"    if addr > {binding.end}:")
        lines.append("        return -1")
        lines.append(f"    return {helper_name}(addr)")
        lines.append("")
    if binding.block_id in ctx.used_window_addrs_blocks:
        lines.append(f"def {ctx.window_addrs_helper_name(binding.block_id)}(lo, hi):")
        if fault_global is not None:
            lines.append(f"    global {fault_global}")
        lines.append(f"    if lo < {binding.start} or hi > {binding.end} or lo > hi:")
        lines.extend(fault_line)
        lines.append(
            f'        raise IndexError(f"Window {{lo}}..{{hi}} out of range for '
            f'{binding.logical_name} ({binding.start}-{binding.end})")'
        )
        if binding.valid_addresses is None:
            lines.append("    return range(lo, hi + 1)")
        else:
            lines.append(f"    valid = {binding.valid_addresses!r}")
            lines.append("    return [addr for addr in range(lo, hi + 1) if addr in valid]")
        lines.append("")
    if binding.block_id in ctx.used_condition_index_blocks:
        lines.append(f"def {ctx.condition_index_helper_name(binding.block_id)}(addr):")
        lines.append(f"    if addr < {binding.start} or addr > {binding.end}:")
        lines.append("        return -1")
        if binding.valid_addresses is not None:
            lines.append(f"    if addr not in {binding.valid_addresses!r}:")
            lines.append("        return -1")
        lines.append(f"    return int(addr) - {binding.start}")
        lines.append("")
    return lines


#: The P1AM's own versions of some helpers.  CircuitPython's floats are 30 bits, so a
#: float on the board can't hold a NaN's bits.  On the P1AM, every NaN unpacks to
#: 0xFFFFFFFF, the NaN that a CLICK's Math stores.
_BOARD_HELPER_DEFS: dict[str, list[str]] = {
    "_float_to_int_bits": [
        "def _float_to_int_bits(f):",
        "    f = float(f)",
        "    if f != f:",
        "        return 0xFFFFFFFF",
        '    return struct.unpack("<I", struct.pack("<f", f))[0]',
        "",
    ],
    # The P1AM sends every NaN as 0xFFFF:0xFFFF, so it has no _computed_real.
    "_computed_real": [],
}


def _render_helper_defs(needed: Iterable[str], *, kernel: bool) -> list[str]:
    """Return the definitions of the helpers in *needed*, in ``_HELPER_ORDER``.

    *kernel* is True for the desktop kernel and False for the P1AM's code.
    """
    needed = set(needed)
    defs = _HELPER_DEFS if kernel else {**_HELPER_DEFS, **_BOARD_HELPER_DEFS}
    lines: list[str] = []
    for name in _HELPER_ORDER:
        if name in needed:
            lines.extend(defs[name])
    return lines
