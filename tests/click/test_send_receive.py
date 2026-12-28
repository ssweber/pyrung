"""Tests for CLICK-specific send/receive DSL instructions."""

from __future__ import annotations

import socket
import time
from concurrent.futures import Future

import pytest

from pyrung.core import PLC, Block, Bool, Int, Program, TagType, rung
from pyrung.core.instruction.send_receive import ModbusTcpTarget, receive, send

_TARGET = ModbusTcpTarget("test", "127.0.0.1", port=502, device_id=1)
_TARGET_17 = ModbusTcpTarget("test17", "127.0.0.1", port=502, device_id=17)


def test_send_starts_reports_success_then_restarts(monkeypatch: pytest.MonkeyPatch):
    from pyrung.core.instruction.send_receive import _core as click_send_receive

    submissions: list[tuple[dict[str, object], Future[click_send_receive._RequestResult]]] = []

    def fake_submit(**kwargs: object) -> Future[click_send_receive._RequestResult]:
        fut: Future[click_send_receive._RequestResult] = Future()
        submissions.append((kwargs, fut))
        return fut

    monkeypatch.setattr(click_send_receive, "_submit_click_send_request", fake_submit)

    Enable = Bool("Enable")
    Source = Int("Source")
    Sending = Bool("Sending")
    Success = Bool("Success")
    Error = Bool("Error")
    ExCode = Int("ExCode")

    with Program() as logic:
        with rung(Enable):
            click_send_receive.send(
                target=_TARGET_17,
                remote_start="DS1",
                source=Source,
                sending=Sending,
                success=Success,
                error=Error,
                exception_response=ExCode,
            )

    runner = PLC(logic=logic)
    runner.patch({"Enable": True, "Source": 123})
    runner.step()

    assert len(submissions) == 1
    assert submissions[0][0]["device_id"] == 17
    assert runner.current_state.tags["Sending"] is True
    assert runner.current_state.tags["Success"] is False
    assert runner.current_state.tags["Error"] is False
    assert runner.current_state.tags["ExCode"] == 0

    submissions[0][1].set_result(click_send_receive._RequestResult(ok=True, exception_code=0))
    runner.patch({"Enable": True})
    runner.step()

    assert runner.current_state.tags["Sending"] is False
    assert runner.current_state.tags["Success"] is True
    assert runner.current_state.tags["Error"] is False
    assert runner.current_state.tags["ExCode"] == 0

    # Enabled rung auto-restarts request on following scan.
    runner.patch({"Enable": True})
    runner.step()
    assert len(submissions) == 2
    assert runner.current_state.tags["Sending"] is True
    assert runner.current_state.tags["Success"] is False


def test_send_enable_drop_lets_pending_complete_and_latches_success(
    monkeypatch: pytest.MonkeyPatch,
):
    """Click semantics: once submitted, a transaction runs to completion even
    if Enable drops. Success/Error then latch and persist across disable."""
    from pyrung.core.instruction.send_receive import _core as click_send_receive

    futures: list[Future[click_send_receive._RequestResult]] = []

    def fake_submit(**kwargs: object) -> Future[click_send_receive._RequestResult]:
        _ = kwargs
        fut: Future[click_send_receive._RequestResult] = Future()
        futures.append(fut)
        return fut

    monkeypatch.setattr(click_send_receive, "_submit_click_send_request", fake_submit)

    Enable = Bool("Enable")
    Source = Int("Source")
    Sending = Bool("Sending")
    Success = Bool("Success")
    Error = Bool("Error")
    ExCode = Int("ExCode")

    with Program() as logic:
        with rung(Enable):
            click_send_receive.send(
                target=_TARGET,
                remote_start="DS1",
                source=Source,
                sending=Sending,
                success=Success,
                error=Error,
                exception_response=ExCode,
            )

    runner = PLC(logic=logic)
    runner.patch({"Enable": True, "Source": 1})
    runner.step()
    assert runner.current_state.tags["Sending"] is True
    assert len(futures) == 1

    # Enable drops while request is in flight — busy stays True.
    runner.patch({"Enable": False})
    runner.step()
    assert runner.current_state.tags["Sending"] is True
    assert runner.current_state.tags["Success"] is False
    assert runner.current_state.tags["Error"] is False

    # Future resolves successfully — busy clears, success latches True.
    futures[0].set_result(click_send_receive._RequestResult(ok=True, exception_code=0))
    runner.patch({"Enable": False})
    runner.step()
    assert runner.current_state.tags["Sending"] is False
    assert runner.current_state.tags["Success"] is True
    assert runner.current_state.tags["Error"] is False
    assert runner.current_state.tags["ExCode"] == 0

    # Success stays latched across subsequent disabled scans.
    runner.patch({"Enable": False})
    runner.step()
    assert runner.current_state.tags["Sending"] is False
    assert runner.current_state.tags["Success"] is True
    assert runner.current_state.tags["Error"] is False


def test_send_re_enable_after_success_clears_latch_and_restarts(
    monkeypatch: pytest.MonkeyPatch,
):
    """Re-enabling after a latched success clears success and starts a new request."""
    from pyrung.core.instruction.send_receive import _core as click_send_receive

    futures: list[Future[click_send_receive._RequestResult]] = []

    def fake_submit(**kwargs: object) -> Future[click_send_receive._RequestResult]:
        _ = kwargs
        fut: Future[click_send_receive._RequestResult] = Future()
        futures.append(fut)
        return fut

    monkeypatch.setattr(click_send_receive, "_submit_click_send_request", fake_submit)

    Enable = Bool("Enable")
    Source = Int("Source")
    Sending = Bool("Sending")
    Success = Bool("Success")
    Error = Bool("Error")
    ExCode = Int("ExCode")

    with Program() as logic:
        with rung(Enable):
            click_send_receive.send(
                target=_TARGET,
                remote_start="DS1",
                source=Source,
                sending=Sending,
                success=Success,
                error=Error,
                exception_response=ExCode,
            )

    runner = PLC(logic=logic)
    runner.patch({"Enable": True, "Source": 1})
    runner.step()
    futures[0].set_result(click_send_receive._RequestResult(ok=True, exception_code=0))
    runner.patch({"Enable": True})
    runner.step()
    assert runner.current_state.tags["Success"] is True

    # Drop enable — success stays latched.
    runner.patch({"Enable": False})
    runner.step()
    assert runner.current_state.tags["Success"] is True
    assert len(futures) == 1

    # Re-enable — submit fires and success clears on the same scan.
    runner.patch({"Enable": True, "Source": 2})
    runner.step()
    assert runner.current_state.tags["Sending"] is True
    assert runner.current_state.tags["Success"] is False
    assert len(futures) == 2


def test_receive_applies_values_and_sets_success(monkeypatch: pytest.MonkeyPatch):
    from pyrung.core.instruction.send_receive import _core as click_send_receive

    future: Future[click_send_receive._RequestResult] = Future()

    def fake_submit(**kwargs: object) -> Future[click_send_receive._RequestResult]:
        _ = kwargs
        return future

    monkeypatch.setattr(click_send_receive, "_submit_click_receive_request", fake_submit)

    Enable = Bool("Enable")
    Receiving = Bool("Receiving")
    Success = Bool("Success")
    Error = Bool("Error")
    ExCode = Int("ExCode")
    Local = Block("Local", TagType.INT, 1, 2)

    with Program() as logic:
        with rung(Enable):
            click_send_receive.receive(
                target=ModbusTcpTarget("test3", "127.0.0.1", port=502, device_id=3),
                remote_start="DS1",
                dest=Local.select(1, 2),
                receiving=Receiving,
                success=Success,
                error=Error,
                exception_response=ExCode,
            )

    runner = PLC(logic=logic)
    runner.patch({"Enable": True})
    runner.step()
    assert runner.current_state.tags["Receiving"] is True

    future.set_result(click_send_receive._RequestResult(ok=True, exception_code=0, values=(11, 22)))
    runner.patch({"Enable": True})
    runner.step()

    assert runner.current_state.tags["Receiving"] is False
    assert runner.current_state.tags["Success"] is True
    assert runner.current_state.tags["Error"] is False
    assert runner.current_state.tags["ExCode"] == 0
    assert runner.current_state.tags["Local1"] == 11
    assert runner.current_state.tags["Local2"] == 22


def test_receive_error_sets_exception_code(monkeypatch: pytest.MonkeyPatch):
    from pyrung.core.instruction.send_receive import _core as click_send_receive

    future: Future[click_send_receive._RequestResult] = Future()

    def fake_submit(**kwargs: object) -> Future[click_send_receive._RequestResult]:
        _ = kwargs
        return future

    monkeypatch.setattr(click_send_receive, "_submit_click_receive_request", fake_submit)

    Enable = Bool("Enable")
    Receiving = Bool("Receiving")
    Success = Bool("Success")
    Error = Bool("Error")
    ExCode = Int("ExCode")
    Dest = Int("Dest")

    with Program() as logic:
        with rung(Enable):
            click_send_receive.receive(
                target=_TARGET,
                remote_start="DS1",
                dest=Dest,
                receiving=Receiving,
                success=Success,
                error=Error,
                exception_response=ExCode,
            )

    runner = PLC(logic=logic)
    runner.patch({"Enable": True})
    runner.step()

    future.set_result(click_send_receive._RequestResult(ok=False, exception_code=6))
    runner.patch({"Enable": True})
    runner.step()

    assert runner.current_state.tags["Receiving"] is False
    assert runner.current_state.tags["Success"] is False
    assert runner.current_state.tags["Error"] is True
    assert runner.current_state.tags["ExCode"] == 6


def test_send_count_mismatch_raises():
    from pyrung.core.instruction.send_receive import _core as click_send_receive

    Enable = Bool("Enable")
    Source = Int("Source")
    Sending = Bool("Sending")
    Success = Bool("Success")
    Error = Bool("Error")
    ExCode = Int("ExCode")

    with pytest.raises(ValueError, match="does not match the 1 tag"):
        with Program():
            with rung(Enable):
                click_send_receive.send(
                    target=_TARGET,
                    remote_start="DS1",
                    source=Source,
                    sending=Sending,
                    success=Success,
                    error=Error,
                    exception_response=ExCode,
                    count=2,
                )


def test_receive_count_mismatch_raises():
    from pyrung.core.instruction.send_receive import _core as click_send_receive

    Enable = Bool("Enable")
    Dest = Int("Dest")
    Receiving = Bool("Receiving")
    Success = Bool("Success")
    Error = Bool("Error")
    ExCode = Int("ExCode")

    with pytest.raises(ValueError, match="does not match the 1 tag"):
        with Program():
            with rung(Enable):
                click_send_receive.receive(
                    target=_TARGET,
                    remote_start="DS1",
                    dest=Dest,
                    receiving=Receiving,
                    success=Success,
                    error=Error,
                    exception_response=ExCode,
                    count=2,
                )


def test_receive_validates_status_tag_types():
    from pyrung.core.instruction.send_receive import _core as click_send_receive

    Enable = Bool("Enable")
    Dest = Int("Dest")
    BadReceiving = Int("BadReceiving")
    Success = Bool("Success")
    Error = Bool("Error")
    ExCode = Int("ExCode")

    with Program():
        with rung(Enable):
            with pytest.raises(TypeError, match="must be BOOL"):
                click_send_receive.receive(
                    target=_TARGET,
                    remote_start="DS1",
                    dest=Dest,
                    receiving=BadReceiving,
                    success=Success,
                    error=Error,
                    exception_response=ExCode,
                )


def test_receive_validates_exception_response_type():
    from pyrung.core.instruction.send_receive import _core as click_send_receive

    Enable = Bool("Enable")
    Dest = Int("Dest")
    Receiving = Bool("Receiving")
    Success = Bool("Success")
    Error = Bool("Error")
    BadExCode = Bool("BadExCode")

    with Program():
        with rung(Enable):
            with pytest.raises(TypeError, match="must be INT or DINT"):
                click_send_receive.receive(
                    target=_TARGET,
                    remote_start="DS1",
                    dest=Dest,
                    receiving=Receiving,
                    success=Success,
                    error=Error,
                    exception_response=BadExCode,
                )


def test_run_click_send_request_sparse_writes_are_split_by_gap(monkeypatch: pytest.MonkeyPatch):
    from pyrung.core.instruction.send_receive import _core as click_send_receive

    writes: list[tuple[str, object]] = []

    class _FakeAddr:
        async def write(self, address: str, payload: object) -> None:
            writes.append((address, payload))

    class _FakeClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            _ = args, kwargs
            self.addr = _FakeAddr()

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
            _ = exc_type, exc, tb

    # The wrapper copies ClickClient into backends and never puts it back.
    # Setting the attribute here records its current value, so monkeypatch restores it.
    monkeypatch.setattr(click_send_receive._backends, "ClickClient", click_send_receive.ClickClient)
    monkeypatch.setattr(click_send_receive, "ClickClient", _FakeClient)

    addresses = click_send_receive._addresses_for_count("X", 1, 17)
    values = tuple(range(17))
    result = click_send_receive._run_click_send_request(
        "127.0.0.1",
        502,
        1.0,
        1,
        "X",
        addresses,
        values,
    )

    assert result.ok is True
    assert writes == [("X001", list(range(16))), ("X021", 16)]


@pytest.mark.parametrize("instruction", ["send", "receive"])
def test_a_request_to_a_silent_click_gives_up_after_timeout_ms(instruction: str):
    # A request tries four times, so the default of 1000 ms takes 4 seconds.
    status = {"success": Bool("Ok"), "error": Bool("Error"), "exception_response": Int("Code")}
    with socket.create_server(("127.0.0.1", 0)) as silent:
        peer = ModbusTcpTarget("peer", "127.0.0.1", port=silent.getsockname()[1], timeout_ms=50)
        shared = {"target": peer, "remote_start": "DS1", **status}
        with Program(strict=False) as logic:
            with rung():
                if instruction == "send":
                    send(sending=Bool("Busy"), source=Int("Data"), **shared)
                else:
                    receive(receiving=Bool("Busy"), dest=Int("Data"), **shared)
        plc = PLC(logic, dt=0.010)
        deadline = time.monotonic() + 3
        while not plc.current_state.tags.get("Error") and time.monotonic() < deadline:
            plc.step()
            time.sleep(0.01)
    assert plc.current_state.tags["Error"] is True


@pytest.mark.parametrize("instruction", ["send", "receive"])
def test_device_id_from_a_ds_tag_is_read_as_each_request_starts(
    monkeypatch: pytest.MonkeyPatch, instruction: str
):
    """A DS device ID is read when a request starts, not when the program is built."""
    from pyrung.core.instruction.send_receive import _core as click_send_receive

    submissions: list[tuple[dict[str, object], Future[click_send_receive._RequestResult]]] = []

    def fake_submit(**kwargs: object) -> Future[click_send_receive._RequestResult]:
        fut: Future[click_send_receive._RequestResult] = Future()
        submissions.append((kwargs, fut))
        return fut

    monkeypatch.setattr(click_send_receive, f"_submit_click_{instruction}_request", fake_submit)

    Enable = Bool("Enable")
    Slave = Int("Slave")
    Value = Int("Value")
    target = ModbusTcpTarget("peer", "127.0.0.1", device_id=Slave)

    operand = {"source": Value} if instruction == "send" else {"dest": Value}
    build = getattr(click_send_receive, instruction)
    with Program() as logic:
        with rung(Enable):
            build(target=target, remote_start="DS1", **operand)

    runner = PLC(logic=logic)
    runner.patch({"Enable": True, "Slave": 7})
    runner.step()
    submissions[0][1].set_result(
        click_send_receive._RequestResult(ok=True, exception_code=0, values=(5,))
    )
    runner.patch({"Slave": 9})
    runner.step()  # drains the first request
    runner.step()  # starts the next

    assert [kwargs["device_id"] for kwargs, _ in submissions] == [7, 9]
