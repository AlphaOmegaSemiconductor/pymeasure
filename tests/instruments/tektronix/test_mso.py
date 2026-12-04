#
# This file is part of the PyMeasure package.
#
# Copyright (c) 2013-2024 PyMeasure Developers
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
# THE SOFTWARE.
#
"""Protocol tests for the Tektronix 4/5/6 Series MSO base driver."""

from contextlib import AbstractContextManager
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
from pyvisa import constants as visa_constants
from pyvisa.errors import VisaIOError
from pyvisa.resources import MessageBasedResource

from pymeasure.instruments.tektronix import MSO44, MSO54, MSO58
from pymeasure.instruments.tektronix.mso import TektronixBaseScope, WaveformPreamble
from pymeasure.instruments.tektronix.mso.tektronix_common_base_waveform_transfer import (
    PREAMBLE_QUERY,
)
from pymeasure.test import expected_protocol

# FILESystem:LDIR? replies captured from an MSO58B (FW 2.0.3.950), trimmed.
LDIR_WITH_TEMP = (
    '"Tek000.png;FILE;208344;2024-04-11;11:29:04",'
    '"temp;DIR;4096;2026-11-12;17:43:52"'
)
LDIR_WITHOUT_TEMP = '"Tek000.png;FILE;208344;2024-04-11;11:29:04"'

# Commands the constructor sends while preparing the screenshot temp directory,
# when the directory already exists.
INIT = [
    ('FILESystem:CWD "C:/"', None),
    ("FILESystem:LDIR?", LDIR_WITH_TEMP),
    ('FILESystem:CWD "C:/temp"', None),
    ("FILESystem:DIR?", '""'),
]


def _scope(comm_pairs: list[tuple]) -> AbstractContextManager[TektronixBaseScope]:
    """``expected_protocol`` for :class:`TektronixBaseScope` with the init traffic prepended."""
    return expected_protocol(TektronixBaseScope, INIT + comm_pairs)


# --- Class docstrings -------------------------------------------------------------


@pytest.mark.parametrize("cls, text", [
    (TektronixBaseScope, "Tektronix"),
    (MSO44, "MSO44"),
    (MSO54, "MSO54"),
    (MSO58, "MSO58"),
])
def test_class_has_a_docstring_naming_the_model(cls, text):
    # An f-string in the docstring position is an expression, so __doc__ is None.
    assert cls.__doc__
    assert text in cls.__doc__


# --- Construction: screenshot temp directory ------------------------------------


def test_init_does_not_mkdir_existing_temp_dir():
    with _scope([]):
        pass  # INIT holds no MKDir; any extra write would fail the protocol


@pytest.mark.parametrize("listing", [
    LDIR_WITHOUT_TEMP,
    '"temp;FILE;12;2026-11-12;17:43:52"',  # a file named temp is not a directory
    '""',  # empty root
])
def test_init_creates_missing_temp_dir(listing):
    pairs = [
        ('FILESystem:CWD "C:/"', None),
        ("FILESystem:LDIR?", listing),
        ('FILESystem:MKDir "C:/temp"', None),
        ('FILESystem:CWD "C:/temp"', None),
        ("FILESystem:DIR?", '""'),
    ]
    with expected_protocol(TektronixBaseScope, pairs):
        pass


def test_init_survives_an_unreadable_directory_listing():
    # Mirrors tests/instruments/test_all_instruments.py, which builds every instrument
    # with a MagicMock adapter: the LDIR? reply is then not a string.
    scope = TektronixBaseScope(adapter=MagicMock())
    assert not any(
        "MKDir" in str(call) for call in scope.adapter.write.call_args_list
    ), "MKDir must not be sent when the directory listing could not be read"


def test_directory_exists_is_case_insensitive():
    pairs = [('FILESystem:CWD "C:/"', None), ("FILESystem:LDIR?", '"TEMP;DIR;4096;x;y"')]
    with _scope(pairs) as scope:
        assert scope._directory_exists("C:/temp")


# --- Acquisition --------------------------------------------------------------


def test_acquisition_settings_returns_whole_reply():
    reply = "SAMPLE;16;0;1;RUNSTOP;0;1"
    with _scope([("ACQuire?", reply)]) as scope:
        assert scope.acquisition.settings == reply


def test_acquisition_state_reads_run_stop_flag():
    with _scope([("ACQuire:STATE?", "1")]) as scope:
        assert scope.acquisition.state == 1


def test_acquisition_state_setter():
    with _scope([("ACQuire:STATE STOP", None)]) as scope:
        scope.acquisition.state = "STOP"


STOP_WHEN_RUNNING = [("ACQuire:STATE?", "1"), ("ACQuire:STATE STOP", None), ("*OPC?", "1")]


def test_acquisition_stopped_restarts_a_running_scope():
    with _scope(STOP_WHEN_RUNNING + [("ACQuire:STATE RUN", None)]) as scope:
        with scope.acquisition.stopped():
            pass


def test_acquisition_stopped_leaves_a_stopped_scope_stopped():
    pairs = [("ACQuire:STATE?", "0"), ("ACQuire:STATE STOP", None), ("*OPC?", "1")]
    with _scope(pairs) as scope:
        with scope.acquisition.stopped():
            pass


def test_acquisition_stopped_restarts_when_the_block_raises():
    with _scope(STOP_WHEN_RUNNING + [("ACQuire:STATE RUN", None)]) as scope:
        with pytest.raises(RuntimeError):
            with scope.acquisition.stopped():
                raise RuntimeError


# --- Command-only actions -----------------------------------------------------------

# Headers checked against an MSO58B (FW 2.0.3.950): each is accepted with *ESR? == 0.
# TRIGger:FORCe, MEASUrement:DELete ALL and MEASUrement:STATIstics CLEar are rejected
# (errors 113, 104, 113), as is TRIGger:B:RESET (109, it takes arguments).


@pytest.mark.parametrize("subsystem, method, command", [
    ("acquisition", "run", "ACQuire:STATE RUN"),
    ("acquisition", "stop", "ACQuire:STATE STOP"),
    ("display", "persistence_reset", "DISplay:PERSistence:RESET"),
    ("measure", "delete_all", "MEASUrement:DELETEALL"),
    ("trigger", "force", "TRIGger FORCe"),
    ("trigger", "set_level", "TRIGger:A SETLevel"),
    ("trigger", "b_set_level", "TRIGger:B SETLevel"),
])
def test_command_only_action_writes_its_command(subsystem, method, command):
    with _scope([(command, None)]) as scope:
        assert getattr(getattr(scope, subsystem), method)() is None


# --- Math: add and delete ---------------------------------------------------------------

# MSO58B (FW 2.0.3.950): a bare MATH:ADDNew is rejected with event 109 (missing
# parameter) and creates nothing, so the name is required. MATH:ADDNew is a command,
# not a query: asking it would wait out the VISA timeout.


def test_add_math_writes_the_named_command():
    with _scope([('MATH:ADDNew "MATH1"', None)]) as scope:
        assert scope.math.add_math("MATH1") is None


def test_add_math_requires_a_name():
    with _scope([]) as scope:
        with pytest.raises(TypeError):
            scope.math.add_math()


def test_delete_math_writes_the_named_command():
    with _scope([('MATH:DELete "MATH1"', None)]) as scope:
        scope.math.delete_math("MATH1")


@pytest.mark.parametrize("listing, name", [
    ("NONE", "MATH1"),
    ("MATH1", "MATH2"),
    ("MATH1,MATH3", "MATH2"),
    ("MATH2,MATH1", "MATH3"),
])
def test_create_multiply_adds_the_lowest_free_name(listing, name):
    pairs = [
        ("MATH:LIST?", listing),
        (f'MATH:ADDNew "{name}"', None),
        (f'MATH:{name}:DEFine "CH1*CH2"', None),
    ]
    with _scope(pairs) as scope:
        assert scope.math.create_multiply("CH1", "CH2") == name


def test_create_add_labels_the_new_waveform():
    pairs = [
        ("MATH:LIST?", "NONE"),
        ('MATH:ADDNew "MATH1"', None),
        ('MATH:MATH1:DEFine "CH1+CH2"', None),
        ('MATH:MATH1:LABel:NAMe "sum"', None),
    ]
    with _scope(pairs) as scope:
        assert scope.math.create_add("CH1", "CH2", label="sum") == "MATH1"


# --- Horizontal -----------------------------------------------------------------


@pytest.mark.parametrize("reply, expected", [("2500", 2500), ("1.25E+6", 1_250_000)])
def test_horizontal_record_length_getter(reply, expected):
    with _scope([("HORizontal:RECOrdlength?", reply)]) as scope:
        length = scope.horizontal.record_length
        assert length == expected
        assert isinstance(length, int)


def test_horizontal_record_length_setter():
    with _scope([("HORizontal:RECOrdlength 5000", None)]) as scope:
        scope.horizontal.record_length = 5000


# --- Waveform transfer: fixtures --------------------------------------------------

# Captured from an MSO58B (FW 2.0.3.950): CH1, HiRes mode, points 1..8, SRIBINARY 2 bytes.
HIRES_PREAMBLE = '2;RI;LSB;8;320.00E-12;155.000E-12;625;"s";15.6250E-6;0.0E+0;0.0E+0;"V"'
HIRES_PAYLOAD = b"\xd6\x02p\x00p\xfc\x17\xfd\x7f\x01\xb0\x02\xa8\xfe\xcc\xfb"
# Captured: MATH1 = Ch1*2 with SFPBINARY and DATa:WIDth 4 (NR_Pt edited from 4 to 8;
# the captured values were all zero, so the payload is synthetic).
MATH_PREAMBLE = '4;FP;LSB;8;160.00E-12;155.000E-12;1250;"s";1.0000;0.0E+0;0.0E+0;"V"'
MATH_VALUES = np.array([0.5, -0.25, 1.0, 0.0, 2.5, -1.0, 0.125, 3.0], dtype="<f4")


def _block(payload: bytes) -> bytes:
    """Wrap ``payload`` as the IEEE 488.2 definite-length block ``CURVe?`` returns."""
    length = str(len(payload)).encode()
    return b"#" + str(len(length)).encode() + length + payload + b"\n"


def _configure_pairs(source: str, encoding: str, width: int, start: int, stop: int,
                     available: str = "CH1,MATH1,REF1") -> list[tuple]:
    return [
        ("DATa:SOUrce:AVAILable?", available),
        (f"DATa:SOUrce {source}", None),
        (f"DATa:ENCdg {encoding}", None),
        (f"DATa:WIDth {width}", None),
        (f"DATa:STARt {start}", None),
        (f"DATa:STOP {stop}", None),
    ]


CH1_FETCH = _configure_pairs("CH1", "SRIBINARY", 2, 1, 8) + [
    (PREAMBLE_QUERY, HIRES_PREAMBLE),
    ("CURVe?", _block(HIRES_PAYLOAD)),
]
MATH1_FETCH = _configure_pairs("MATH1", "SFPBINARY", 4, 1, 8) + [
    (PREAMBLE_QUERY, MATH_PREAMBLE),
    ("CURVe?", _block(MATH_VALUES.tobytes())),
]


# --- Waveform transfer: preamble ---------------------------------------------------


def test_preamble_from_reply():
    p = WaveformPreamble.from_reply(HIRES_PREAMBLE)
    assert p == WaveformPreamble(
        byte_width=2, binary_format="RI", byte_order="LSB", num_points=8,
        x_increment=320e-12, x_zero=155e-12, point_offset=625, x_unit="s",
        y_multiplier=15.625e-6, y_zero=0.0, y_offset=0.0, y_unit="V",
    )


def test_preamble_from_reply_rejects_wrong_field_count():
    with pytest.raises(ValueError, match="12 preamble fields"):
        WaveformPreamble.from_reply("2;RI;LSB")


@pytest.mark.parametrize("width, fmt, order, dtype", [
    (1, "RI", "LSB", "i1"),
    (2, "RI", "LSB", "<i2"),
    (2, "RI", "MSB", ">i2"),
    (2, "RP", "LSB", "<u2"),
    (4, "FP", "LSB", "<f4"),
    (8, "FP", "MSB", ">f8"),
])
def test_preamble_dtype(width, fmt, order, dtype):
    p = WaveformPreamble.from_reply(f'{width};{fmt};{order};1;1;0;0;"s";1;0;0;"V"')
    assert p.dtype == np.dtype(dtype)


def test_preamble_dtype_rejects_unknown_format():
    p = WaveformPreamble.from_reply('2;XX;LSB;1;1;0;0;"s";1;0;0;"V"')
    with pytest.raises(ValueError, match="Unsupported binary format"):
        p.dtype


def test_preamble_scale_applies_offset_multiplier_and_zero():
    p = WaveformPreamble.from_reply('1;RI;LSB;3;1;0;0;"s";0.5;1.0;10;"V"')
    assert np.allclose(p.scale(np.array([10, 12, 8], dtype="i1")), [1.0, 2.0, 0.0])


def test_preamble_time_axis_is_zero_at_point_offset():
    p = WaveformPreamble.from_reply(HIRES_PREAMBLE)
    t = p.time_axis(1250)
    assert t[625] == pytest.approx(155e-12)
    assert np.allclose(np.diff(t), 320e-12)


# --- Waveform transfer: fetch -------------------------------------------------------


def test_fetch_channel_slice():
    with _scope(CH1_FETCH) as scope:
        w = scope.waveforms.fetch("ch1", start=1, stop=8)
    raw = np.frombuffer(HIRES_PAYLOAD, dtype="<i2")
    assert w.source == "CH1"
    assert (w.start, w.stop, len(w)) == (1, 8, 8)
    assert np.array_equal(w.raw, raw)
    assert np.allclose(w.values, raw * 15.625e-6)
    assert w.time[0] == pytest.approx(155e-12 - 625 * 320e-12)
    assert w.sample_rate == pytest.approx(3.125e9)
    assert (w.x_unit, w.y_unit) == ("s", "V")


def test_fetch_defaults_stop_to_record_length():
    pairs = [("DATa:SOUrce:AVAILable?", "CH1"), ("HORizontal:RECOrdlength?", "8")]
    pairs += CH1_FETCH[1:]
    with _scope(pairs) as scope:
        assert len(scope.waveforms.fetch("CH1")) == 8


def test_fetch_one_byte_width():
    payload = np.array([-3, 0, 4, 127], dtype="i1").tobytes()
    preamble = '1;RI;LSB;4;160.00E-12;155.000E-12;1250;"s";4.0000E-3;0.0E+0;0.0E+0;"V"'
    pairs = _configure_pairs("CH1", "SRIBINARY", 1, 1, 4) + [
        (PREAMBLE_QUERY, preamble),
        ("CURVe?", _block(payload)),
    ]
    with _scope(pairs) as scope:
        w = scope.waveforms.fetch("CH1", stop=4, byte_width=1)
    assert np.allclose(w.values, [-0.012, 0.0, 0.016, 0.508])


def test_fetch_math_uses_float32():
    with _scope(MATH1_FETCH) as scope:
        w = scope.waveforms.fetch("MATH1", stop=8)
    assert w.raw.dtype == np.dtype("<f4")
    assert np.array_equal(w.values, MATH_VALUES)


def _ref_fetch_pairs(ymult: str, encoding: str, width: int, preamble: str, payload: bytes):
    """Protocol of ``fetch("REF1", stop=8)``: the REF's YMUlt? decides the encoding."""
    available = "CH1,MATH1,REF1"
    return [
        ("DATa:SOUrce:AVAILable?", available),
        ("DATa:SOUrce REF1", None),
        ("WFMOutpre:YMUlt?", ymult),
        (f"DATa:ENCdg {encoding}", None),
        (f"DATa:WIDth {width}", None),
        ("DATa:STARt 1", None),
        ("DATa:STOP 8", None),
        (PREAMBLE_QUERY, preamble),
        ("CURVe?", _block(payload)),
    ]


def test_fetch_ref_from_a_channel_uses_integer_encoding():
    # YMUlt? of a REF recalled from CH1 is the channel's volts per level (MSO58B).
    pairs = _ref_fetch_pairs("15.6250E-6", "SRIBINARY", 2, HIRES_PREAMBLE, HIRES_PAYLOAD)
    with _scope(pairs) as scope:
        assert scope.waveforms.fetch("REF1", stop=8).raw.dtype == np.dtype("<i2")


def test_fetch_ref_from_math_uses_float32():
    # YMUlt? of a REF recalled from MATH1 is exactly 1, whatever encoding was
    # requested (MSO58B). With integer encoding CURVe? fails with event 221.
    pairs = _ref_fetch_pairs("1.0000", "SFPBINARY", 4, MATH_PREAMBLE, MATH_VALUES.tobytes())
    with _scope(pairs) as scope:
        w = scope.waveforms.fetch("REF1", stop=8)
    assert w.raw.dtype == np.dtype("<f4")
    assert np.array_equal(w.values, MATH_VALUES)


def test_fetch_rejects_unavailable_source_before_selecting_it():
    # The scope keeps the previous source when given one that is off, so CURVe?
    # would silently return the wrong channel. Nothing past the check is sent.
    with _scope([("DATa:SOUrce:AVAILable?", "CH1")]) as scope:
        with pytest.raises(ValueError, match="CH2 is not available"):
            scope.waveforms.fetch("CH2")


@pytest.mark.parametrize("kwargs, message", [
    ({"byte_width": 3}, "byte_width"),
    ({"start": 9, "stop": 8}, "after stop"),
])
def test_fetch_rejects_bad_arguments(kwargs, message):
    with _scope([("DATa:SOUrce:AVAILable?", "CH1")]) as scope:
        with pytest.raises(ValueError, match=message):
            scope.waveforms.fetch("CH1", **{"stop": 8, **kwargs})


@pytest.mark.parametrize("reply, expected", [("CH1", ["CH1"]), ("CH1,MATH1", ["CH1", "MATH1"])])
def test_data_source_available_is_a_list(reply, expected):
    with _scope([("DATa:SOUrce:AVAILable?", reply)]) as scope:
        assert scope.waveforms.data_source_available == expected


def test_wfm_units_strip_quotes():
    with _scope([("WFMOutpre:XUNit?", '"s"'), ("WFMOutpre:YUNit?", '"V"')]) as scope:
        assert scope.waveforms.wfm_x_unit == "s"
        assert scope.waveforms.wfm_y_unit == "V"


def test_wfm_point_format_is_a_string():
    with _scope([("WFMOutpre:PT_Fmt?", "Y")]) as scope:
        assert scope.waveforms.wfm_point_format == "Y"


# --- Waveform transfer: failures and session recovery -------------------------------


def _read_curve_with(reply: bytes, recovery: list[tuple]) -> TektronixBaseScope:
    """Run read_curve against ``reply`` and return the scope for inspection."""
    preamble = WaveformPreamble.from_reply(HIRES_PREAMBLE)
    with _scope([("CURVe?", reply)] + recovery) as scope:
        with pytest.raises(ValueError):
            scope.waveforms.read_curve(preamble)
    return scope


def test_read_curve_rejects_stale_text_and_resyncs():
    scope = _read_curve_with(b"1\n", [("*OPC?", "1")])
    assert scope.adapter.connection.clear.called


def test_read_curve_rejects_short_block_and_resyncs():
    scope = _read_curve_with(b"#216" + HIRES_PAYLOAD[:4], [("*OPC?", "1")])
    assert scope.adapter.connection.clear.called


def test_read_curve_rejects_missing_terminator_and_resyncs():
    scope = _read_curve_with(b"#216" + HIRES_PAYLOAD + b"X", [("*OPC?", "1")])
    assert scope.adapter.connection.clear.called


def test_read_curve_rejects_block_that_disagrees_with_preamble():
    # A complete block was read, so the session is in sync and is not cleared.
    scope = _read_curve_with(_block(HIRES_PAYLOAD[:8]), [])
    assert not scope.adapter.connection.clear.called


def test_resync_tolerates_the_lost_reply(monkeypatch):
    with _scope([]) as scope:
        def lost_reply(command):
            raise VisaIOError(visa_constants.StatusCode.error_timeout)

        monkeypatch.setattr(scope, "ask", lost_reply)
        scope.resync()
        assert scope.adapter.connection.clear.called


def _visa_connection(termchar_enabled: int) -> MagicMock:
    connection = MagicMock(spec=MessageBasedResource)
    connection.get_visa_attribute.return_value = termchar_enabled
    return connection


def test_binary_transfer_disables_and_restores_termchar():
    with _scope([]) as scope:
        connection = _visa_connection(visa_constants.VI_TRUE)
        scope.adapter.connection = connection
        with scope.binary_transfer():
            connection.set_visa_attribute.assert_called_once_with(
                visa_constants.VI_ATTR_TERMCHAR_EN, visa_constants.VI_FALSE)
        connection.set_visa_attribute.assert_called_with(
            visa_constants.VI_ATTR_TERMCHAR_EN, visa_constants.VI_TRUE)


def test_binary_transfer_restores_termchar_when_the_read_fails():
    with _scope([]) as scope:
        connection = _visa_connection(visa_constants.VI_TRUE)
        scope.adapter.connection = connection
        with pytest.raises(RuntimeError):
            with scope.binary_transfer():
                raise RuntimeError
        connection.set_visa_attribute.assert_called_with(
            visa_constants.VI_ATTR_TERMCHAR_EN, visa_constants.VI_TRUE)


def test_binary_transfer_ignores_non_visa_connections():
    with _scope([]) as scope:
        with scope.binary_transfer():
            pass
        assert not scope.adapter.connection.set_visa_attribute.called


# --- Scope: multi-source capture ------------------------------------------------------


def test_get_waveforms_reads_all_sources_from_one_stopped_acquisition():
    pairs = STOP_WHEN_RUNNING + CH1_FETCH + MATH1_FETCH + [("ACQuire:STATE RUN", None)]
    with _scope(pairs) as scope:
        waves = scope.get_waveforms(["CH1", "math1"], stop=8)
    assert list(waves) == ["CH1", "MATH1"]
    assert np.array_equal(waves["MATH1"].values, MATH_VALUES)
    assert len(waves["CH1"]) == 8


def test_get_waveforms_restarts_acquisition_when_a_source_fails():
    pairs = STOP_WHEN_RUNNING + [("DATa:SOUrce:AVAILable?", "CH1"), ("ACQuire:STATE RUN", None)]
    with _scope(pairs) as scope:
        with pytest.raises(ValueError):
            scope.get_waveforms(["CH2"], stop=8)


# --- Error queue ------------------------------------------------------------------------

# EVMsg? replies captured from an MSO58B (FW 2.0.3.950). A message that echoes the
# offending command ends with the command's line terminator (a real CR, and the two
# characters backslash and n for the LF). Messages contain `;` and doubled quotes.
EMPTY_QUEUE = '0,"No events to report - queue empty"'
EVENTS_PENDING_REPLY = '1,"No events to report - new events pending *ESR?"'
ENUM_ERROR = '141,"Invalid character data; Invalid enumeration; DATa:SOUrce CH2\r\\n"'
MKDIR_ERROR = (
    '257,"File name error; The destination already contains a folder named; '
    'FILESystem:MKDir ""C:/temp""\\n"'
)
HEADER_ERROR = '113,"Undefined header; Command not found; NOTAHEADER\r"'


def test_next_error_on_an_empty_queue():
    with _scope([("EVMsg?", EMPTY_QUEUE)]) as scope:
        assert scope.next_error == (0, "No events to report - queue empty")


def test_next_error_returns_code_and_message_without_outer_quotes():
    with _scope([("EVMsg?", ENUM_ERROR)]) as scope:
        assert scope.next_error == (
            141, "Invalid character data; Invalid enumeration; DATa:SOUrce CH2")


def test_next_error_keeps_semicolons_and_doubled_quotes_in_the_message():
    with _scope([("EVMsg?", MKDIR_ERROR)]) as scope:
        code, message = scope.next_error
    assert code == 257
    assert message == (
        'File name error; The destination already contains a folder named; '
        'FILESystem:MKDir ""C:/temp""')


def test_next_error_strips_a_trailing_carriage_return():
    with _scope([("EVMsg?", HEADER_ERROR)]) as scope:
        assert scope.next_error == (113, "Undefined header; Command not found; NOTAHEADER")


def test_next_error_reads_esr_when_new_events_are_pending():
    pairs = [("EVMsg?", EVENTS_PENDING_REPLY), ("*ESR?", "48"), ("EVMsg?", ENUM_ERROR)]
    with _scope(pairs) as scope:
        assert scope.next_error[0] == 141


def test_next_error_does_not_read_esr_while_older_events_are_queued():
    # Reading *ESR? with events still queued discards them (probed on the MSO58B).
    with _scope([("EVMsg?", ENUM_ERROR), ("EVMsg?", HEADER_ERROR)]) as scope:
        assert scope.next_error[0] == 141
        assert scope.next_error[0] == 113


def test_check_errors_on_an_empty_queue():
    with _scope([("EVMsg?", EMPTY_QUEUE)]) as scope:
        assert scope.check_errors() == []


def test_check_errors_returns_every_event_then_stops():
    pairs = [
        ("EVMsg?", EVENTS_PENDING_REPLY),
        ("*ESR?", "48"),
        ("EVMsg?", ENUM_ERROR),
        ("EVMsg?", MKDIR_ERROR),
        ("EVMsg?", EMPTY_QUEUE),
    ]
    with _scope(pairs) as scope:
        errors = scope.check_errors()
    assert [code for code, _ in errors] == [141, 257]


# --- Screenshot ------------------------------------------------------------------------

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32  # the signature holds a 0x0A byte
SCREENSHOT_MODULE = "pymeasure.instruments.tektronix.mso.tektronix_common_base_scope"


def _screenshot_attempt(n: int, *, delete: bool) -> list[tuple]:
    """Protocol of one screenshot attempt for the file named from ``time_ns() == n``."""
    name = f"C:/temp/{n}.png"
    pairs = [
        (f'SAVE:IMAGe "{name}"', None),
        ("*OPC?", "1"),
        (f'FILESystem:READFile "{name}"', None),
    ]
    return pairs + ([(f'FILESystem:DELEte "{name}"', None)] if delete else [])


def _screenshot_scope(monkeypatch, pairs: list[tuple], reads: list) -> tuple:
    """Return the ``expected_protocol`` context and the VISA connection mock.

    ``reads`` holds, in order, the value or exception each ``read_raw`` call gives.
    ``time_ns`` counts up from 1, so attempt ``n`` writes ``C:/temp/<n>.png``.
    """
    ticks = iter(range(1, 100))
    # Replace the module's `time`, not time.time_ns: logging also calls the latter.
    fake_time = SimpleNamespace(time_ns=lambda: next(ticks), sleep=lambda seconds: None)
    monkeypatch.setattr(f"{SCREENSHOT_MODULE}.time", fake_time)
    connection = _visa_connection(visa_constants.VI_TRUE)
    termchar_during_read: list[int] = []

    def read_raw(size: int) -> bytes:
        termchar_during_read.append(
            connection.set_visa_attribute.call_args.args[1])
        item = reads.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    connection.read_raw.side_effect = read_raw
    connection.termchar_during_read = termchar_during_read
    return _scope(pairs), connection


def test_screenshot_is_read_with_the_termchar_disabled(monkeypatch):
    ctx, connection = _screenshot_scope(
        monkeypatch, _screenshot_attempt(1, delete=True), [PNG_BYTES])
    with ctx as scope:
        scope.adapter.connection = connection
        assert scope.capture_screenshot(hook_log=None) == PNG_BYTES
    assert connection.termchar_during_read == [visa_constants.VI_FALSE]
    connection.set_visa_attribute.assert_called_with(
        visa_constants.VI_ATTR_TERMCHAR_EN, visa_constants.VI_TRUE)


def test_screenshot_resyncs_then_retries_once_after_a_failed_read(monkeypatch, caplog):
    pairs = (_screenshot_attempt(1, delete=False) + [("*OPC?", "1")]
             + _screenshot_attempt(2, delete=True))
    failure = VisaIOError(visa_constants.StatusCode.error_timeout)
    ctx, connection = _screenshot_scope(monkeypatch, pairs, [failure, PNG_BYTES])
    with ctx as scope:
        scope.adapter.connection = connection
        with caplog.at_level("WARNING", logger=SCREENSHOT_MODULE):
            assert scope.capture_screenshot(hook_log=None) == PNG_BYTES
    assert connection.clear.called
    assert [r.levelname for r in caplog.records] == ["WARNING"]
    assert "VI_ERROR_TMO" in caplog.records[0].getMessage()


def test_screenshot_raises_when_the_retry_fails_too(monkeypatch):
    pairs = (_screenshot_attempt(1, delete=False) + [("*OPC?", "1")]
             + _screenshot_attempt(2, delete=False))
    failure = VisaIOError(visa_constants.StatusCode.error_timeout)
    ctx, connection = _screenshot_scope(monkeypatch, pairs, [failure, failure])
    with ctx as scope:
        scope.adapter.connection = connection
        with pytest.raises(VisaIOError):
            scope.capture_screenshot(hook_log=None)
    assert connection.clear.call_count == 1
