"""WebRTC Audio Jitter Compensator: adaptive playout buffer & PLC metadata scheduler."""
from .core import (
    BufferStats,
    JitterConfig,
    PlayoutDecision,
    PlayoutSlot,
    RtpAudioPacket,
    WebRtcJitterCompensator,
    seq_after,
)

__version__ = "0.1.0"
__all__ = [
    "BufferStats",
    "JitterConfig",
    "PlayoutDecision",
    "PlayoutSlot",
    "RtpAudioPacket",
    "WebRtcJitterCompensator",
    "seq_after",
]
