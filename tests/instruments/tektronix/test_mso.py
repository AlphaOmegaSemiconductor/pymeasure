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

from pymeasure.instruments.tektronix.mso import TektronixBaseScope
from pymeasure.test import expected_protocol

# Commands the constructor sends while preparing the screenshot temp directory.
INIT = [
    ('FILESystem:MKDir "C:/temp"', None),
    ('FILESystem:CWD "C:/temp"', None),
    ("FILESystem:DIR?", '""'),
]


def _scope(comm_pairs: list[tuple]) -> AbstractContextManager[TektronixBaseScope]:
    """``expected_protocol`` for :class:`TektronixBaseScope` with the init traffic prepended."""
    return expected_protocol(TektronixBaseScope, INIT + comm_pairs)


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
