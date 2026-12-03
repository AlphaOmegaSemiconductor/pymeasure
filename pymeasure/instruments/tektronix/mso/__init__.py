'''
base for all:
4 Series MSO (MSO44, MSO46, MSO44B, MSO46B)
5 Series MSO (MSO54, MSO56, MSO58, MSO54B, MSO56B,
MSO58B, MSO58LP)
6 Series MSO (MSO64, MSO64B, MSO66B, MSO68B)
6 Series Low Profile Digitizer (LPD64)
'''

from .tektronix_common_base_scope import TektronixBaseScope
from .tektronix_common_base_waveform_transfer import Waveform, WaveformPreamble