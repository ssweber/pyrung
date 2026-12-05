"""The Send and Receive family: send() and receive().

laddercodec's Send, Receive, ModbusTcpTarget, ModbusRtuTarget and ModbusAddress check them.
Neither the target nor the remote start is a tag. An omitted status bit is replaced by a
hidden tag. So the family overrides ``operands`` and ``call_text``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from laddercodec import ModbusAddress, Receive, Send
from laddercodec import ModbusRtuTarget as RtuTarget
from laddercodec import ModbusTcpTarget as TcpTarget
from pyclickplc.addresses import format_address_display
from pyclickplc.banks import BANKS

from pyrung.core.instruction.operands import ConstArg, TagArg, operand_object
from pyrung.core.instruction.send_receive import (
    ModbusRtuTarget,
    ModbusTcpTarget,
    is_modbus_status_tag,
)
from pyrung.core.tag import Tag
from pyrung.core.validation.render import Call, call_of, operand_name

from ..fields import (
    Built,
    Family,
    Operand,
    Unbuildable,
    _address_text,
    build_cell,
    render_arg,
    render_operand,
)
from ..resolve import _ResolutionCache
from .copy import _not_a_range, _NotARange

_STATUS_BITS = ("success", "error", "exception_response")

# The argument of the pyrung call that holds each field of laddercodec's Send, Receive and
# target classes. The target holds its own fields, and the remote start holds the address
# and the function code.
_FIELD_ARGUMENTS: dict[str, int | str] = {
    **{
        f"{target}.{name}": "target"
        for target, names in {
            "ModbusTcpTarget": ("name", "ip", "port", "device_id", "com_port"),
            "ModbusRtuTarget": ("name", "com_port", "device_id"),
        }.items()
        for name in names
    },
    "ModbusAddress.address": "remote_start",
    "ModbusAddress.register_type": "remote_start",
    **{
        f"{cls}.{name}": argument
        for cls, local, busy in (("Send", "source", "sending"), ("Receive", "dest", "receiving"))
        for name, argument in {
            "target": "target",
            "remote_start": "remote_start",
            local: local,
            "quantity": local,
            busy: busy,
            "success": "success",
            "error": "error",
            "exception_response": "exception_response",
            "word_swap": "word_swap",
            "function_code": "remote_start",
        }.items()
    },
}

# pyrung's advice for a refusal of a field, where the advice names pyrung's own calls or
# arguments.
_ADVICE: dict[tuple[str, str], str] = {}


def _advice(code: str, field: str, instruction: Any, resolver: _ResolutionCache) -> str | None:
    return _ADVICE.get((code, field))


class _SendRefusal:
    """A laddercodec refusal of a Send or Receive, as validation reports it.

    The remote start is an address on the remote device. A local tag that is mapped to the
    same CLICK address must not name it, so a refusal of the remote start leaves out that
    name. *export_refuses* is True when laddercodec won't build the cell even with the
    codes allowed.
    """

    def __init__(self, refusal: Any, *, remote: str | None, export_refuses: bool) -> None:
        self._refusal = refusal
        self._remote = remote
        self.export_refuses = export_refuses

    def __getattr__(self, name: str) -> Any:
        return getattr(self._refusal, name)

    def _bare(self, names: Any) -> dict[str, str]:
        if self._remote is None:
            return dict(names)
        return {key: value for key, value in names.items() if key != self._remote}

    def message(self, names: Any) -> str:
        return self._refusal.message(self._bare(names))

    def short(self, names: Any) -> str:
        return self._refusal.short(self._bare(names))

    def detail(self, names: Any) -> str:
        return self._refusal.detail(self._bare(names))


def _names(instruction: Any) -> tuple[str, str]:
    """Return the keyword of the local operand and of the busy flag of the call."""
    if type(instruction).__name__ == "ModbusSendInstruction":
        return "source", "sending"
    return "dest", "receiving"


def _operands(instruction: Any) -> list[Operand]:
    """Return each argument of the call that holds a tag the author wrote."""
    local, busy = _names(instruction)
    word = "source" if local == "source" else "destination"
    operands = [Operand(local, word, ((local, getattr(instruction, local)),))]
    device_id = instruction.device_id
    if isinstance(device_id, TagArg):
        operands.append(Operand("target", "device id", (("device_id", device_id),)))
    for name in (busy, *_STATUS_BITS):
        bit = getattr(instruction, name)
        # A status bit that the author left off holds a hidden tag, which CLICK never sees.
        if not is_modbus_status_tag(bit.tag.name):
            operands.append(Operand(name, f"{name.replace('_', ' ')} flag", ((name, bit),)))
    return operands


def _target_text(instruction: Any) -> str:
    """Return the target as the author wrote it."""
    target = instruction.raw_target
    if target is None:
        return repr(instruction.target_name)
    extras: list[str] = []
    if isinstance(target, ModbusTcpTarget):
        text = f"ModbusTcpTarget({target.name!r}, {target.ip!r}"
        if target.port != 502:
            extras.append(f"port={target.port}")
    else:
        text = f"ModbusRtuTarget({target.name!r}"
    if isinstance(target.device_id, Tag):
        extras.append(f"device_id={operand_name(target.device_id)}")
    elif target.device_id != 1:
        extras.append(f"device_id={target.device_id}")
    default_port = "ethernet" if isinstance(target, ModbusTcpTarget) else "cpu2"
    if target.com_port != default_port:
        extras.append(f"com_port={target.com_port!r}")
    return "".join([text, *(f", {extra}" for extra in extras), ")"])


def _remote_start_text(instruction: Any) -> str:
    """Return the remote start as the author wrote it."""
    address = instruction.remote_address
    if address is None:
        return repr(f"{instruction.bank}{instruction.start}")
    number = f"{address.address:X}h" if address.notation == "hex" else address.address
    return f"ModbusAddress({number!r}, RegisterType.{address.register_type.name})"


def _call(instruction: Any) -> Call:
    """Return the call as the author wrote it."""
    arguments = [
        ("target", _target_text(instruction), "keyword"),
        ("remote_start", _remote_start_text(instruction), "keyword"),
    ]
    for operand in _operands(instruction):
        if operand.argument == "target":
            continue
        ((_attribute, value),) = operand.values
        arguments.append((str(operand.argument), operand_name(operand_object(value)), "keyword"))
    if instruction.word_swap:
        arguments.append(("word_swap", "True", "keyword"))
    verb = "send" if _names(instruction)[0] == "source" else "receive"
    return call_of(verb, arguments)


#: The first MODBUS 984 number of each register type. A remote start that is not in hex
#: is written as its 984 number.
_984_BASES = {
    "holding": 400001,
    "input": 300001,
    "discrete_input": 100001,
    "coil": 1,
}


def _quoted(text: str) -> str:
    return '"{}"'.format(text.replace('"', '""'))


def _target_parts(target: ModbusTcpTarget | ModbusRtuTarget, device_id: int | str) -> list[Any]:
    """Return the fields of laddercodec's target, in the order that the CSV writes them."""
    if isinstance(target, ModbusRtuTarget):
        return [target.name, target.com_port, device_id]
    return [target.name, target.ip, target.port, device_id, target.com_port]


def _target_csv(target: ModbusTcpTarget | ModbusRtuTarget, device_id: int | str) -> str:
    """Return pyrung's own text of the target, such as ``ModbusTcpTarget(name="plc",...)``."""
    if isinstance(target, ModbusRtuTarget):
        name, com_port, device = _target_parts(target, device_id)
        return (
            f"ModbusRtuTarget(name={_quoted(name)},com_port={_quoted(com_port)},device_id={device})"
        )
    name, ip, port, device, com_port = _target_parts(target, device_id)
    # Ethernet is CLICK's default port, so only WLAN is written.
    port_text = "" if com_port == "ethernet" else f",com_port={_quoted(com_port)}"
    return (
        f"ModbusTcpTarget(name={_quoted(name)},ip={_quoted(ip)},port={port},"
        f"device_id={device}{port_text})"
    )


def _remote_parts(instruction: Any) -> str | tuple[str, str | None]:
    """Return the remote start.

    A CLICK address comes back as text. A ``ModbusAddress`` comes back as its address and
    register type. A hex address stays hex. Any other ``ModbusAddress`` is a MODBUS 984
    number, written as CLICK writes it. A coil is ``17``, not ``000017``.
    """
    address = instruction.remote_address
    if address is None:
        # The instruction keeps pyclickplc's index, and XD1 is index 2, so print the
        # address the way CLICK shows it.
        return format_address_display(instruction.bank, instruction.start)
    register_type = address.register_type.value
    if address.notation == "hex":
        return f"{address.address:X}h", register_type
    return str(_984_BASES[register_type] + address.address), None


def _remote_csv(remote: str | tuple[str, str | None]) -> str:
    """Return pyrung's own text of the remote start that :func:`_remote_parts` returned."""
    if isinstance(remote, str):
        return _quoted(remote)
    address, register_type = remote
    if register_type is None:
        return f"ModbusAddress(address={address})"
    return f"ModbusAddress(address={address},register_type={register_type})"


def _span(text: str) -> tuple[str, int] | None:
    """Return the first address and the count of the range *text* that the export wrote.

    A single address counts 1. The count uses the numbers that CLICK shows, so
    ``XD0..XD2`` counts 3. An X or Y range counts only the points of its slots, so
    ``X001..X021`` counts 17. Return None if *text* is not a range of one bank.
    """
    start, sep, end = text.partition("..")
    if not sep:
        return text, 1
    first_match = _DISPLAY_ADDRESS.fullmatch(start)
    last_match = _DISPLAY_ADDRESS.fullmatch(end)
    if first_match is None or last_match is None:
        return None
    bank, first, last = first_match[1], int(first_match[2]), int(last_match[2])
    if bank != last_match[1] or bank not in BANKS or last < first:
        return None
    slots = BANKS[bank].valid_ranges if bank in ("X", "Y") else None
    if slots is None:
        return start, last - first + 1
    return start, sum(max(0, min(last, hi) - max(first, lo) + 1) for lo, hi in slots)


#: A CLICK address as CLICK shows it, such as ``XD1`` or ``X001``. ``XD0u`` does not
#: match, so a range that ends in it is not counted.
_DISPLAY_ADDRESS = re.compile(r"([A-Z]+)(\d+)")


def send_receive_cell(
    instruction: Any, *, device_id: int | str, local: str, bits: Mapping[str, str]
) -> Built:
    """Build laddercodec's Send or Receive for *instruction* from the operands that the
    export wrote.

    *device_id* is the target's Slave ID, a number or a DS address. *local* is the source
    of a Send or the destination of a Receive. *bits* holds each status bit that the author
    passed, by keyword.
    """
    local_name, busy = _names(instruction)
    verb = "send" if local_name == "source" else "receive"
    target = instruction.raw_target
    remote = _remote_parts(instruction)
    word_swap = bool(instruction.word_swap)

    def rough() -> str:
        parts = [
            f"target={_target_csv(target, device_id)}",
            f"remote_start={_remote_csv(remote)}",
            f"{local_name}={local}",
            *(f"{name}={bits[name]}" for name in (busy, *_STATUS_BITS) if name in bits),
        ]
        if word_swap:
            parts.append("word_swap=1")
        return f"{verb}({','.join(parts)})"

    span = _span(local)
    if span is None:
        return _not_a_range(local, rough)
    start, quantity = span

    def make(**allow: Any) -> Any:
        if isinstance(target, ModbusRtuTarget):
            name, com_port, device = _target_parts(target, device_id)
            built_target: Any = RtuTarget(name=name, com_port=com_port, device_id=device, **allow)
        else:
            name, ip, port, device, com_port = _target_parts(target, device_id)
            built_target = TcpTarget(
                name=name, ip=ip, port=port, device_id=device, com_port=com_port, **allow
            )
        remote_start: Any = remote
        if not isinstance(remote, str):
            address, register_type = remote
            remote_start = ModbusAddress(
                address=address,
                register_type=register_type,  # ty: ignore[invalid-argument-type]
                **allow,
            )
        success = bits.get("success", "")
        error = bits.get("error", "")
        exception_response = bits.get("exception_response", "")
        if verb == "send":
            return Send(
                target=built_target,
                remote_start=remote_start,
                source=start,
                quantity=quantity,
                sending=bits.get("sending", ""),
                success=success,
                error=error,
                exception_response=exception_response,
                word_swap=word_swap,
                **allow,
            )
        return Receive(
            target=built_target,
            remote_start=remote_start,
            dest=start,
            quantity=quantity,
            receiving=bits.get("receiving", ""),
            success=success,
            error=error,
            exception_response=exception_response,
            word_swap=word_swap,
            **allow,
        )

    return build_cell(make, rough)


def _device_id(instruction: Any, render: Callable[[Any], str]) -> int | str:
    """Return the Slave ID of *instruction*: the number, or the DS address that *render*
    gives for its tag."""
    match instruction.device_id:
        case TagArg(tag=tag):
            return render(tag)
        case ConstArg(value=value):
            return value
        case other:
            raise AssertionError(other)


def _build(instruction: Any, exporter: Any) -> list[Any]:
    """Return laddercodec's refusals of the Send or Receive that the export writes."""
    if instruction.raw_target is None:
        # A target that is only a name is a placeholder for code generation. The export
        # has no CLICK target to write for it.
        raise Unbuildable
    local, busy = _names(instruction)
    bits = {
        name: render_arg(exporter, bit, name, instruction)
        for name in (busy, *_STATUS_BITS)
        if not is_modbus_status_tag((bit := getattr(instruction, name)).tag.name)
    }
    built = send_receive_cell(
        instruction,
        device_id=_device_id(
            instruction, lambda tag: render_operand(exporter, tag, "device_id", instruction)
        ),
        local=render_arg(exporter, getattr(instruction, local), local, instruction),
        bits=bits,
    )
    if isinstance(built.error, _NotARange):
        # An operand that is not a range of addresses has a finding of its own.
        raise Unbuildable
    refusals = built.checked_refusals()
    remote = _remote_parts(instruction)
    address = _address_text(remote) if isinstance(remote, str) else None
    return [
        _SendRefusal(
            refusal,
            remote=address if str(refusal.field).endswith(".remote_start") else None,
            export_refuses=built.cell is None,
        )
        for refusal in refusals
    ]


def _export_ignores_allow(refusal: Any, instruction: Any) -> bool:
    """Return True if laddercodec won't build the cell of *refusal* even when its code is
    allowed.

    laddercodec refuses some forms under ``allow=``, such as a Send from X005 to a remote
    DS1. The export then has nothing to write.
    """
    return bool(getattr(refusal, "export_refuses", False))


FAMILY = Family(
    name="send_receive",
    classes={
        "ModbusSendInstruction": {
            "source": "source",
            "device_id": "device id",
            "sending": "sending flag",
            "success": "success flag",
            "error": "error flag",
            "exception_response": "exception response flag",
        },
        "ModbusReceiveInstruction": {
            "dest": "destination",
            "device_id": "device id",
            "receiving": "receiving flag",
            "success": "success flag",
            "error": "error flag",
            "exception_response": "exception response flag",
        },
    },
    build=_build,
    arguments=_FIELD_ARGUMENTS,
    advice=_advice,
    ranges={"ModbusSendInstruction": ("source",), "ModbusReceiveInstruction": ("dest",)},
    operands=_operands,
    call_text=_call,
    export_ignores_allow=_export_ignores_allow,
)
