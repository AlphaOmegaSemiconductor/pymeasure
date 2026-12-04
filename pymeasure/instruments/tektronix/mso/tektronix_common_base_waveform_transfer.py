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
"""Waveform transfer (``DATa``, ``WFMOutpre`` and ``CURVe?``) for 4/5/6 Series MSOs.

Validated on the MSO58B, FW 2.0.3.950: channels, MATH, a REF recalled from a channel
and a REF recalled from a MATH waveform. Other models are untested.
"""

import logging
from dataclasses import dataclass, field

import numpy as np

from pymeasure.instruments import Instrument, sub_system
from pymeasure.instruments.validators import strict_discrete_set, strict_range

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

# Every preamble field needed to decode and scale a record, in one round trip. The
# field order here is the order WaveformPreamble.from_reply parses.
PREAMBLE_QUERY = (
    "WFMOutpre:BYT_Nr?;BN_Fmt?;BYT_Or?;NR_Pt?;"
    "XINcr?;XZEro?;PT_Off?;XUNit?;"
    "YMUlt?;YZEro?;YOFf?;YUNit?"
)

# WFMOutpre:BN_Fmt -> numpy kind: signed integer, unsigned integer, floating point.
_NUMPY_KIND = {"RI": "i", "RP": "u", "FP": "f"}

# Sources the scope only sends as floating point. With an integer encoding, CURVe?
# raises error 221 ("Encoding for this source must be ASCII or a binary floating
# point encoding") and sends nothing. A REF recalled from an analog channel is the
# opposite: it rejects floating point (error 221, "Data width for this source must
# be 1 or 2"). A REF recalled from a MATH waveform is float again: with 2-byte
# integer encoding CURVe? raises error 221 ("Data width must be 4 or 8 bytes for
# this source") and sends nothing. All verified on an MSO58B (FW 2.0.3.950).
# MATH is float by name. A REF is not: which one it holds is not in its name, and
# the WFMOutpre:BN_Fmt? and BYT_Nr? replies cannot be used to choose, because for a
# REF they echo the encoding that was requested (a REF recalled from CH1 answers FP
# to a float request). WFMOutpre:YMUlt? can: float data carries no integer scaling,
# so it is exactly 1 whatever encoding or width was requested, while an integer
# record has the volts-per-level of its channel (e.g. 15.625E-6 at 2 bytes, 4E-3 at
# 1 byte). An integer record would need 1 unit per digitizer level to be mistaken
# for float.
_FLOAT_SOURCE_PREFIXES = ("MATH",)
_REF_PREFIX = "REF"
_FLOAT_Y_MULTIPLIER = 1.0
_FLOAT_WIDTH = 4  # float32. With no width set, the scope may pick 8 (float64).


@dataclass(frozen=True)
class WaveformPreamble:
    """Format and scaling of the record that ``CURVe?`` will send (``WFMOutpre``).

    Read it *after* configuring the source, range and encoding: the preamble
    describes the next transfer, not the acquisition in general.
    """

    byte_width: int
    binary_format: str
    byte_order: str
    num_points: int
    x_increment: float
    x_zero: float
    point_offset: int
    x_unit: str
    y_multiplier: float
    y_zero: float
    y_offset: float
    y_unit: str

    @classmethod
    def from_reply(cls, reply: str) -> "WaveformPreamble":
        """Parse the reply to :data:`PREAMBLE_QUERY`.

        Args:
            reply: Semicolon-separated values, e.g.
                ``'2;RI;LSB;2500;160.00E-12;155.000E-12;1250;"s";15.6250E-6;0.0E+0;0.0E+0;"V"'``.

        Raises:
            ValueError: If the reply does not have the expected twelve fields.
        """
        fields = reply.strip().split(";")
        if len(fields) != 12:
            raise ValueError(f"Expected 12 preamble fields, got {len(fields)}: {reply!r}")
        return cls(
            byte_width=int(fields[0]),
            binary_format=fields[1],
            byte_order=fields[2],
            num_points=int(fields[3]),
            x_increment=float(fields[4]),
            x_zero=float(fields[5]),
            point_offset=int(fields[6]),
            x_unit=fields[7].strip('"'),
            y_multiplier=float(fields[8]),
            y_zero=float(fields[9]),
            y_offset=float(fields[10]),
            y_unit=fields[11].strip('"'),
        )

    @property
    def dtype(self) -> np.dtype:
        """The numpy dtype of one transferred point.

        Raises:
            ValueError: If the binary format is not one of ``RI``, ``RP`` or ``FP``.
        """
        kind = _NUMPY_KIND.get(self.binary_format)
        if kind is None:
            raise ValueError(f"Unsupported binary format {self.binary_format!r}")
        order = "<" if self.byte_order == "LSB" else ">"
        return np.dtype(f"{order}{kind}{self.byte_width}")

    def scale(self, raw: np.ndarray) -> np.ndarray:
        """Convert raw digitizer values to vertical units: ``(raw - YOFf) * YMUlt + YZEro``."""
        return (raw.astype(np.float64) - self.y_offset) * self.y_multiplier + self.y_zero

    def time_axis(self, num_points: int) -> np.ndarray:
        """Time of each point relative to the trigger: ``XZEro + XINcr * (i - PT_Off)``.

        ``PT_Off`` and ``XZEro`` describe the transferred slice, so a partial record
        (``DATa:STARt > 1``) lands at the same times as that slice of the full record.
        """
        return self.x_zero + self.x_increment * (np.arange(num_points) - self.point_offset)


@dataclass(frozen=True, eq=False)
class Waveform:
    """One transferred record, scaled to physical units.

    Attributes:
        source: The source it was read from, e.g. ``"CH1"``.
        time: Time of each point in :attr:`x_unit`, 0 at the trigger.
        values: Each point in :attr:`y_unit` (volts for a voltage channel).
        raw: The unscaled values as sent by the scope.
        preamble: The ``WFMOutpre`` settings that describe this record.
        start: First record point transferred, 1-based.
    """

    source: str
    time: np.ndarray = field(repr=False)
    values: np.ndarray = field(repr=False)
    raw: np.ndarray = field(repr=False)
    preamble: WaveformPreamble = field(repr=False)
    start: int

    def __len__(self) -> int:
        return len(self.values)

    @property
    def stop(self) -> int:
        """Last record point transferred, 1-based."""
        return self.start + len(self) - 1

    @property
    def sample_rate(self) -> float:
        """Sample rate in points per :attr:`x_unit` (1 / ``XINcr``)."""
        return 1.0 / self.preamble.x_increment

    @property
    def x_unit(self) -> str:
        """Horizontal unit, normally ``"s"``."""
        return self.preamble.x_unit

    @property
    def y_unit(self) -> str:
        """Vertical unit, e.g. ``"V"`` or ``"A"``."""
        return self.preamble.y_unit


class WaveformTransfer(sub_system.CommandGroupSubSystem):
    """The waveform transfer command group (``DATa``, ``WFMOutpre`` and ``CURVe?``).

    :meth:`fetch` reads one source and returns a scaled :class:`Waveform`. To read
    several sources from the same acquisition, use
    :meth:`~pymeasure.instruments.tektronix.mso.TektronixBaseScope.get_waveforms`.

    Analog channels and REF waveforms recalled from them transfer as signed
    integers (1 or 2 bytes per point). In Sample acquisition mode the digitizer is
    8-bit, so 2-byte transfers carry the same information padded to 16 bits. In
    HiRes or Average mode the 2-byte transfer carries the extra resolution. MATH
    sources, and REF waveforms recalled from a MATH waveform, transfer as 32-bit
    floats. :meth:`configure` tells the two kinds of REF apart by ``WFMOutpre:YMUlt?``.
    """

    data_encoding = Instrument.control(
        'DATa:ENCdg?', 'DATa:ENCdg %s',
        """Control the waveform transfer encoding.

        ``SRIBINARY``/``RIBINARY``: signed integer, LSB/MSB first.
        ``SRPBINARY``/``RPBINARY``: unsigned integer, LSB/MSB first.
        ``SFPBINARY``/``FPBINARY``: floating point, LSB/MSB first (required for MATH).
        ``ASCII``: comma-separated text.

        ``FASTEST`` is listed in some programmer manuals, but FW 2.0.3.950 rejects it.
        """,
        validator=strict_discrete_set,
        values=["ASCII", "ASCI",
                "RIBINARY", "RIB", "RPBINARY", "RPB", "FPBINARY", "FPB",
                "SRIBINARY", "SRI", "SRPBINARY", "SRP", "SFPBINARY", "SFP"],
        cast=str,
    )

    data_source = Instrument.control(
        'DATa:SOUrce?', 'DATa:SOUrce %s',
        """Control the source of the next transfer, e.g. ``CH1``, ``MATH1``, ``REF1``.

        The scope rejects a source that is not displayed (error 141) and keeps the
        previous one, so check :attr:`data_source_available` first. :meth:`fetch`
        does this for you.
        """,
        cast=str,
    )

    data_source_available = Instrument.measurement(
        'DATa:SOUrce:AVAILable?',
        """Get the sources that can be transferred now, as a list (e.g. ``['CH1', 'MATH1']``).""",
        cast=str,
        get_process=lambda v: v if isinstance(v, list) else [v],
    )

    data_start = Instrument.control(
        'DATa:STARt?', 'DATa:STARt %d',
        """Control the first record point to transfer, 1-based.""",
        validator=strict_range,
        values=(1, 2147483647),
        get_process=int,
    )

    data_stop = Instrument.control(
        'DATa:STOP?', 'DATa:STOP %d',
        """Control the last record point to transfer, 1-based.

        Values past the end of the record are accepted; the transfer then ends at
        the last point (see ``WFMOutpre:NR_Pt?``).
        """,
        validator=strict_range,
        values=(1, 2147483647),
        get_process=int,
    )

    data_width = Instrument.control(
        'DATa:WIDth?', 'DATa:WIDth %d',
        """Control the bytes per point: 1 or 2 for integer encodings, 4 or 8 for float.

        Set it after :attr:`data_source` and :attr:`data_encoding`.
        """,
        validator=strict_discrete_set,
        values=[1, 2, 4, 8],
        get_process=int,
    )

    # Individual preamble queries, for inspection. read_preamble() gets them all at once.
    wfm_byte_num = Instrument.measurement(
        'WFMOutpre:BYT_Nr?',
        """Get the number of bytes per point of the next transfer.""",
        cast=int,
    )

    wfm_bit_num = Instrument.measurement(
        'WFMOutpre:BIT_Nr?',
        """Get the number of bits per point of the next transfer.""",
        cast=int,
    )

    wfm_encoding = Instrument.measurement(
        'WFMOutpre:ENCdg?',
        """Get the encoding of the next transfer (``BINARY`` or ``ASCII``).""",
        cast=str,
    )

    wfm_binary_format = Instrument.measurement(
        'WFMOutpre:BN_Fmt?',
        """Get the binary number format: ``RI`` (signed), ``RP`` (unsigned) or ``FP`` (float).""",
        cast=str,
    )

    wfm_byte_order = Instrument.measurement(
        'WFMOutpre:BYT_Or?',
        """Get the byte order of the next transfer (``LSB`` or ``MSB`` first).""",
        cast=str,
    )

    wfm_num_points = Instrument.measurement(
        'WFMOutpre:NR_Pt?',
        """Get the number of points the next ``CURVe?`` will send.""",
        cast=int,
    )

    wfm_point_format = Instrument.measurement(
        'WFMOutpre:PT_Fmt?',
        """Get the point format: ``Y`` (normal) or ``ENV`` (envelope min/max pairs).""",
        cast=str,
    )

    wfm_x_increment = Instrument.measurement(
        'WFMOutpre:XINcr?',
        """Get the time between points, in :attr:`wfm_x_unit`.""",
    )

    wfm_x_zero = Instrument.measurement(
        'WFMOutpre:XZEro?',
        """Get the horizontal zero, used with :attr:`wfm_point_offset` to place the trigger.""",
    )

    wfm_point_offset = Instrument.measurement(
        'WFMOutpre:PT_Off?',
        """Get the trigger point offset, in points, within the transferred slice.""",
        cast=int,
    )

    wfm_y_multiplier = Instrument.measurement(
        'WFMOutpre:YMUlt?',
        """Get the vertical scale factor, in :attr:`wfm_y_unit` per digitizer level.""",
    )

    wfm_y_zero = Instrument.measurement(
        'WFMOutpre:YZEro?',
        """Get the vertical offset, in :attr:`wfm_y_unit`.""",
    )

    wfm_y_offset = Instrument.measurement(
        'WFMOutpre:YOFf?',
        """Get the vertical position, in digitizer levels.""",
    )

    wfm_x_unit = Instrument.measurement(
        'WFMOutpre:XUNit?',
        """Get the horizontal unit, normally ``s``.""",
        cast=str,
        get_process=lambda v: v.strip('"'),
    )

    wfm_y_unit = Instrument.measurement(
        'WFMOutpre:YUNit?',
        """Get the vertical unit, e.g. ``V``.""",
        cast=str,
        get_process=lambda v: v.strip('"'),
    )

    def configure(
        self, source: str, start: int = 1, stop: int | None = None, byte_width: int = 2
    ) -> None:
        """Select the source, point range and encoding for the next transfer.

        Args:
            source: ``"CH1"``..``"CH8"``, ``"MATH1"``, ``"REF1"``, ... Case-insensitive.
            start: First record point, 1-based.
            stop: Last record point, inclusive. Defaults to the whole record
                (:attr:`Horizontal.record_length`).
            byte_width: 1 or 2 bytes per point for channels and REF waveforms
                recalled from them. Ignored for MATH sources and REF waveforms
                recalled from MATH, which transfer as 32-bit floats.

        Raises:
            ValueError: If the source is not available (not displayed), the range is
                empty, or ``byte_width`` is not 1 or 2.
        """
        source = source.upper()
        available = self.data_source_available
        if source not in available:
            raise ValueError(
                f"{source} is not available for transfer; available: {', '.join(available)}. "
                "Turn the source on before transferring it."
            )
        if byte_width not in (1, 2):
            raise ValueError(f"byte_width must be 1 or 2, got {byte_width}")
        if stop is None:
            stop = self.parent.horizontal.record_length
        if start > stop:
            raise ValueError(f"start ({start}) is after stop ({stop})")

        self.data_source = source
        if source.startswith(_FLOAT_SOURCE_PREFIXES) or self._ref_holds_float(source):
            self.data_encoding = "SFPBINARY"
            self.data_width = _FLOAT_WIDTH
        else:
            self.data_encoding = "SRIBINARY"
            self.data_width = byte_width
        self.data_start = start
        self.data_stop = stop

    def _ref_holds_float(self, source: str) -> bool:
        """Whether ``source``, already selected as :attr:`data_source`, is a REF holding float data.

        A REF recalled from a MATH waveform does; one recalled from a channel does
        not. See the note at ``_FLOAT_SOURCE_PREFIXES`` for why ``YMUlt?`` is the query used.
        """
        return (
            source.startswith(_REF_PREFIX)
            and self.wfm_y_multiplier == _FLOAT_Y_MULTIPLIER
        )

    def read_preamble(self) -> WaveformPreamble:
        """Read the preamble of the next transfer in a single query."""
        return WaveformPreamble.from_reply(self.ask(PREAMBLE_QUERY))

    def read_curve(self, preamble: WaveformPreamble) -> np.ndarray:
        """Send ``CURVe?`` and decode the binary block it returns.

        Use the preamble read after the last :meth:`configure`. The VISA
        termination character is disabled for the read (binary data contains
        ``0x0A`` bytes). If the read fails partway, the session is resynchronised
        before the exception propagates, so the next text query does not read
        leftover binary.

        Args:
            preamble: Describes the format of the record about to be sent.

        Returns:
            The raw values, in the dtype given by ``preamble.dtype``.

        Raises:
            ValueError: If the reply is not a definite-length block, or its size does
                not match the preamble.
        """
        try:
            with self.parent.binary_transfer():
                self.write("CURVe?")
                payload = self._read_block()
        except BaseException:  # includes KeyboardInterrupt during a long transfer
            self.parent.resync()
            raise
        expected = preamble.num_points * preamble.byte_width
        if len(payload) != expected:
            raise ValueError(
                f"CURVe? sent {len(payload)} bytes; the preamble describes {expected} "
                f"({preamble.num_points} points x {preamble.byte_width} bytes)"
            )
        return np.frombuffer(payload, dtype=preamble.dtype)

    def _read_block(self) -> bytes:
        """Read one IEEE 488.2 definite-length block ``#<n><length><payload>\\n``."""
        header = self.read_bytes(2)
        if header[:1] != b"#":
            raise ValueError(f"Expected a binary block header, got {header!r}")
        num_bytes = int(self.read_bytes(int(header[1:2])))
        payload = self.read_bytes(num_bytes)
        if len(payload) != num_bytes:
            raise ValueError(f"Block declared {num_bytes} bytes, received {len(payload)}")
        terminator = self.read_bytes(1)
        if terminator != b"\n":
            raise ValueError(f"Expected a newline after the block, got {terminator!r}")
        return payload

    def fetch(
        self, source: str = "CH1", start: int = 1, stop: int | None = None, byte_width: int = 2
    ) -> Waveform:
        """Transfer one source and return it scaled to physical units.

        Does not stop acquisition. While the scope runs, consecutive fetches come
        from different triggers; use
        :meth:`~pymeasure.instruments.tektronix.mso.TektronixBaseScope.get_waveforms`
        to read several sources from one acquisition.

        Args:
            source: ``"CH1"``..``"CH8"``, ``"MATH1"``, ``"REF1"``, ... Case-insensitive.
            start: First record point, 1-based.
            stop: Last record point, inclusive. Defaults to the whole record.
            byte_width: 1 or 2 bytes per point for channels and REF waveforms.

        Returns:
            The record, with a time axis that is 0 at the trigger.
        """
        self.configure(source, start, stop, byte_width)
        preamble = self.read_preamble()
        raw = self.read_curve(preamble)
        return Waveform(
            source=source.upper(),
            time=preamble.time_axis(len(raw)),
            values=preamble.scale(raw),
            raw=raw,
            preamble=preamble,
            start=start,
        )
