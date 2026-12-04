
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
import logging
import pathlib
import re
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager

from pyvisa import constants as visa_constants
from pyvisa.errors import VisaIOError
from pyvisa.resources import MessageBasedResource

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

from pymeasure.instruments import Instrument, IEEE4882Mixin
# from pymeasure.instruments.validators import strict_range, strict_discrete_set
# from pymeasure.instruments.values import BOOLEAN_TO_INT, BINARY, BOOLEAN_TO_ON_OFF

from .tektronix_common_base_acquisition import Acquisition
from .tektronix_common_base_channel import ScopeChannel, MathChannel, MemoryChannel
from .tektronix_common_base_cursor import Cursor
from .tektronix_common_base_display import Display
from .tektronix_common_base_filesystem import FileSystem
from .tektronix_common_base_horizontal import Horizontal
from .tektronix_common_base_math import Math
from .tektronix_common_base_measurement import Measurement
from .tektronix_common_base_save import Save
from .tektronix_common_base_trigger import Trigger
from .tektronix_common_base_waveform_transfer import Waveform, WaveformTransfer


MFG = "Tektronix"
MODEL = "Base Scope"

def hook(msg, payload):
    print(msg, " : ", payload)


# A message that echoes the offending command ends with that command's line terminator:
# a real CR, and the two characters backslash and n for the LF.
TRAILING_TERMINATOR = re.compile(r"(?:\s|\\[nr])+$")

# Event code of EVMsg?'s "new events pending *ESR?" reply (not an error).
EVENTS_PENDING = 1

FILE_SAVE_DIR_PATH = pathlib.Path.home() / r"Pictures\scope_capture"

class TektronixBaseScope(IEEE4882Mixin, Instrument):
    """ Represents a Tektronix 4/5/6 Series MSO Oscilloscope
    and provides a high-level interface for interacting with the instrument.
    
    This base should apply to:
        4 Series MSO (MSO44, MSO46, MSO44B, MSO46B)
        5 Series MSO (MSO54, MSO56, MSO58, MSO54B, MSO56B, MSO58B, MSO58LP)
        6 Series MSO (MSO64, MSO64B, MSO66B, MSO68B)
        6 Series Low Profile Digitizer (LPD64)
    
    """
    analog_channels_count:int = 8
    math_channels_count:int = 4
    memory_channels_count:int = 8
    
    PIXELS_PER_VERTICAL_DIVISION = 94 # pretty sure this is right
    
    def __init__(self, adapter, name=f"{MFG} {MODEL} Oscilloscope", **kwargs):
        super().__init__(
            adapter,
            name,
            **kwargs
        )

        ## Setup Channels

        self.channels:tuple[ScopeChannel, ...] = tuple(ScopeChannel(self, i+1) for i in range(self.analog_channels_count))  # analog channels
        for channel in self.channels:
            setattr(self, channel.name.lower(), channel)

        self.math_channels:tuple[MathChannel, ...] = tuple(MathChannel(self, i+1) for i in range(self.math_channels_count))  # math channels
        for math_channel in self.math_channels:
            setattr(self, math_channel.name.lower(), math_channel)

        self.memory_channels:tuple[MemoryChannel, ...] = tuple(MemoryChannel(self, i+1) for i in range(self.memory_channels_count))  # memory channels
        for memory_channel in self.memory_channels:
            setattr(self, memory_channel.name.lower(), memory_channel)

        ## Setup command groups

        self.acquisition = Acquisition(self)
        self.cursor = Cursor(self)
        self.display = Display(self)
        self.file_system = FileSystem(self)
        self.horizontal = Horizontal(self)
        self.math = Math(self)
        self.measure = Measurement(self)
        self.save = Save(self)
        self.trigger = Trigger(self)
        self.waveforms = WaveformTransfer(self)

        self._setup_screenshot_dir()

    def auto_mode(self):
        ''' Alias and easier access to set Auto mode'''
        self.trigger.a_mode = 'AUTO'

    def normal_mode(self):
        '''Alias and easier access to set Normal mode'''
        self.trigger.a_mode = 'NORMAL'

    def get_waveforms(
        self,
        sources: Sequence[str],
        start: int = 1,
        stop: int | None = None,
        byte_width: int = 2,
    ) -> dict[str, Waveform]:
        """Read several sources from one acquisition.

        Stops acquisition, transfers each source from the stopped record, then puts
        the scope back in the run state it was in. Reading while the scope runs
        would give each source a different trigger.

        Args:
            sources: e.g. ``["CH1", "CH2", "MATH1"]``. Each must be displayed.
            start: First record point, 1-based.
            stop: Last record point, inclusive. Defaults to the whole record.
            byte_width: 1 or 2 bytes per point for analog channels.

        Returns:
            Waveforms keyed by upper-case source name, in the order given.
        """
        with self.acquisition.stopped():
            return {
                source.upper(): self.waveforms.fetch(source, start, stop, byte_width)
                for source in sources
            }

    @contextmanager
    def binary_transfer(self) -> Iterator[None]:
        """Disable the VISA termination character for the duration of a binary read.

        With a read termination set, VISA ends a read at the first ``0x0A`` byte,
        which binary waveform and image data contain. A 16-bit HiRes ``CURVe?`` then
        times out mid-block. Restores the previous setting on exit. Has no effect on
        connections that are not VISA message-based resources.
        """
        connection = self.adapter.connection
        if not isinstance(connection, MessageBasedResource):
            yield
            return
        enabled = connection.get_visa_attribute(visa_constants.VI_ATTR_TERMCHAR_EN)
        connection.set_visa_attribute(visa_constants.VI_ATTR_TERMCHAR_EN, visa_constants.VI_FALSE)
        try:
            yield
        finally:
            connection.set_visa_attribute(visa_constants.VI_ATTR_TERMCHAR_EN, enabled)

    def resync(self) -> None:
        """Clear the session after an aborted transfer, so text queries work again.

        A transfer that fails after ``CURVe?`` leaves the rest of the record in the
        scope's output buffer, and the next text query would read binary. This
        sends a device clear and then a throwaway ``*OPC?``. On an MSO58B
        (FW 2.0.3.950), the first reply after a device clear is consistently lost
        and the throwaway query times out. That timeout is tolerated, and the queries
        after it are answered normally. Expect one VISA timeout per resync.
        """
        self.adapter.connection.clear()
        try:
            self.ask("*OPC?")
        except VisaIOError:
            pass

    def _setup_screenshot_dir(self, 
                            dir_path: str = "C:/temp", 
                            hook_log: Callable|None = hook, 
                            ) -> None:
        """Create the scope-side temp directory if it is missing, then clear its files.

        ``FILESystem:MKDir`` on an existing directory leaves error 257 in the event
        queue, so the directory is only created after checking it does not exist.

        Best-effort, like the rest of the constructor's side effects: if the listing
        cannot be read, the failure is reported through ``hook_log`` and the setup is
        skipped. Construction never fails because of it.
        """
        try:
            exists = self._directory_exists(dir_path)
        except Exception as e:
            if hook_log: hook_log('error', f"Could not check scope temp directory {dir_path}: {e}")
            return
        if exists:
            if hook_log: hook_log('info', f"Scope temp directory exists: {dir_path}")
        else:
            self.write(f'FILESystem:MKDir "{dir_path}"')
            if hook_log: hook_log('info', f"Scope temp directory created: {dir_path}")
        self._clear_temp_directory(dir_path)

    def _directory_exists(self, dir_path: str) -> bool:
        """Return True if ``dir_path`` exists on the scope's filesystem as a directory.

        Lists the parent with ``FILESystem:LDIR?``, whose entries read
        ``"name;DIR;size;date;time"``. A *file* of the same name does not count.
        Leaves the scope's working directory at the parent.
        """
        parent, _, name = dir_path.rstrip("/").rpartition("/")
        self.write(f'FILESystem:CWD "{parent}/"')
        listing = self.ask("FILESystem:LDIR?")
        for entry in re.findall(r'"([^"]*)"', listing):
            entry_name, _, rest = entry.partition(";")
            if entry_name.casefold() == name.casefold() and rest.startswith("DIR;"):
                return True
        return False


    def _clear_temp_directory(self, 
                            scope_temp_dir: str="C:/temp", 
                            hook_log: Callable|None = hook, 
                            ) -> None:
        """
        Delete all files in the scope's temp directory.
        
        Args:
            scope: PyVISA instrument object
            scope_temp_dir: Path to temp directory on scope filesystem
        """
        try:
            # Get directory listing
            self.write(f'FILESystem:CWD "{scope_temp_dir}"')
            dir_contents = self.ask('FILESystem:DIR?').strip()
            
            if dir_contents and dir_contents != '""':
                # Parse the directory listing (format may vary by scope model)
                # Typically returns comma-separated list of files
                files = [f.strip('"') for f in dir_contents.split(',') if f.strip()]
                
                for filename in files:
                    if filename and filename not in ['.', '..']:
                        file_path = f"{scope_temp_dir}/{filename}"
                        self.write(f'FILESystem:DELEte "{file_path}"')
                        if hook_log: hook_log('info', f"Deleted from scope: {file_path}")
            else:
                if hook_log: hook_log('info', f"Scope temp directory is empty: {scope_temp_dir}")
                
        except Exception as e:
            if hook_log: hook_log('error', f"Error clearing scope temp directory: {e}")


    def save_screenshot(self, filename, 
                        save_dir:str | pathlib.Path | None = None, 
                        suffix:str='.png',
                        #, bg_color="white", save_waveform=False, metadata=None):
                        hook_log: Callable|None = hook,
                        ) -> dict[str, any]:
        """
        Capture a screenshot from the connected oscilloscope and save it
        
        Args:
            save_dir (str or Path): Directory to save the screenshot
            filename (str): Filename for the screenshot (with suffix)
            bg_color (str): Background color ("white" or "black")
            save_waveform (bool): Whether to save waveform data
            metadata (dict): Optional metadata to save
            
        Returns:
            str: Path to the saved file
        """
        if not(suffix.startswith('.')):
            suffix = f".{suffix}"
        
        # Create full path and ensure directory exists
        # save_path:str|pathlib.Path = save_dir or FILE_SAVE_DIR_PATH
        save_path:pathlib.Path = pathlib.Path(save_dir or FILE_SAVE_DIR_PATH)
        save_path.mkdir(parents=True, exist_ok=True)
        file_path = save_path / f"{filename}{suffix}"
        
        try:
            img_data = self.capture_screenshot()
            
            # Wait a moment for the scope to generate the image
            with open(file_path, "wb") as file:
                # file = open(fileName, "wb") # Save image data to local disk
                file.write(img_data)
                file.close()
            
            return {"file_path":file_path, "img_data":img_data}
            
        except Exception as e:
            logger.error(f"Error capturing screenshot: {str(e)}")
            raise


    def capture_screenshot(self, hook_log: Callable|None = hook, 
                           *args, **kwargs): #, save_dir=None, filename=None, suffix='.png', bg_color="white", save_waveform=False, metadata=None):
        ''' Returns an image of the scope screen, does not save it to disk. use save_screenshot() for that

        If the read fails, the session is resynchronised (a failed read can leave
        image bytes in the scope's output buffer, which a plain retry would read
        back as the reply) and the screenshot is taken once more. A second failure
        propagates.
        '''
        try:
            return self._get_screenshot_hack()
        except Exception as e:
            msg = f"Screenshot read failed ({type(e).__name__}: {e}); resyncing and retrying once"
            logger.warning(msg)
            if hook_log: hook_log("error", msg)
            self.resync()
            return self._get_screenshot_hack()
                


    def _get_screenshot_hack(self):
        ''' This is based on tektronix's own provided example code, wild
        https://www.tek.com/en/support/faqs/how-save-and-transfer-screenshot-4-5-or-6-series-mso

        now use a unique filename to prevent accidental read errors, setup will mk temp dir and clean up on connect

        The PNG is read with the VISA termination character disabled
        (:meth:`binary_transfer`): the PNG signature itself contains a ``0x0A`` byte,
        which would otherwise end the read after six bytes.
        '''
        #Screen Capture on Tektronix Windows Scope
        filename = f"C:/temp/{time.time_ns()}.png" 
        write_str =f'SAVE:IMAGe "{filename}"' # Take a scope shot
        self.write(write_str) # Take a scope shot
        
        self.ask('*OPC?') # Wait for instrument to finish writing image to disk
        # self.adapter.connection.query('*OPC?') # Wait for instrument to finish writing image to disk
        # time.sleep(0.1)
        
        write_str = f'FILESystem:READFile "{filename}"'
        with self.binary_transfer():
            self.write(write_str) # Read temp image file from instrument
            img_data = self.adapter.connection.read_raw(1024*1024) # return that read...
        # time.sleep(0.05)
        write_str = f'FILESystem:DELEte "{filename}"'
        self.write(write_str) # Remove the Temp.png file
        # time.sleep(0.05)
        
        return img_data
    
    
    @property
    def next_error(self) -> tuple[int, str]:
        """Get the oldest event in the scope's event queue, removing it from the queue.

        Reads ``EVMsg?``, whose reply is ``<code>,"<message>"``. The scope holds new
        events back until ``*ESR?`` is read: while any are pending, ``EVMsg?`` answers
        ``1,"No events to report - new events pending *ESR?"``. That reply is
        handled here by reading ``*ESR?`` once and asking again. ``*ESR?`` is not
        read otherwise, because reading it while older events are still queued
        discards them.

        If you want to read and log all errors, use :meth:`check_errors` instead.

        Returns:
            ``(code, message)`` with the outer quotes of the message removed, and the
            line terminator of an echoed command removed from its end. The rest is
            left as the scope sent it, including ``;`` and doubled quotes.
            ``(0, "No events to report - queue empty")`` when the queue is empty.
        """
        code, message = self._read_event()
        if code == EVENTS_PENDING:
            self.ask("*ESR?")
            code, message = self._read_event()
        return code, message

    def check_errors(self) -> list[tuple[int, str]]:
        """Read and log every event in the queue, until it is empty.

        Overrides :meth:`Instrument.check_errors` only because that one raises
        ``NotImplementedError`` unless ``self.SCPI`` is true, and :class:`IEEE4882Mixin`
        sets it false. The loop is the same.

        Returns:
            The ``(code, message)`` entries read, oldest first.
        """
        errors = []
        while (error := self.next_error)[0] != 0:
            logger.error(f"{self.name}: {error[0]}, {error[1]}")
            errors.append(error)
        return errors

    def _read_event(self) -> tuple[int, str]:
        """Query ``EVMsg?`` once and split the reply at its first comma."""
        code, _, message = self.ask("EVMsg?").strip().partition(",")
        if len(message) >= 2 and message.startswith('"') and message.endswith('"'):
            message = TRAILING_TERMINATOR.sub("", message[1:-1])
        return int(code), message
