"""Adaptive WebRTC jitter estimation, sequence ordering, and PLC scheduling."""
from dataclasses import dataclass
from enum import Enum
from typing import Dict, Optional


class PlayoutDecision(str, Enum):
    """Scheduling outcome for a packet push or playout tick."""

    PLAY_FRAME = "play_frame"
    PLC_CONCEAL = "plc_conceal"
    BUFFER_WAIT = "buffer_wait"
    DROP_LATE = "drop_late"
    DROP_DUPLICATE = "drop_duplicate"
    BUFFERED = "buffered"


def seq_after(seq_a: int, seq_b: int) -> bool:
    """Compare 16-bit RTP sequence numbers accounting for modulo-65536 wraparound."""
    diff = (seq_a - seq_b) & 0xFFFF
    return 0 < diff < 0x8000


@dataclass(frozen=True)
class JitterConfig:
    """Configuration bounds for the adaptive jitter buffer."""

    frame_ms: int = 20
    min_delay_ms: int = 40
    max_delay_ms: int = 240
    initial_delay_ms: int = 60
    ewma_alpha: float = 0.125
    jitter_multiplier: float = 2.0
    max_buffer_frames: int = 64

    def __post_init__(self) -> None:
        if self.frame_ms <= 0:
            raise ValueError("frame_ms must be positive.")
        if self.min_delay_ms < 0 or self.max_delay_ms < self.min_delay_ms:
            raise ValueError("Invalid min/max delay bounds.")
        if not (0.0 < self.ewma_alpha <= 1.0):
            raise ValueError("ewma_alpha must be in (0, 1].")


@dataclass(frozen=True)
class RtpAudioPacket:
    """Inbound RTP audio frame metadata and payload."""

    seq: int
    timestamp_ms: int
    arrival_ms: int
    payload_bytes: bytes = b""
    frame_ms: int = 20
    comfort_noise: bool = False

    def __post_init__(self) -> None:
        if not (0 <= self.seq <= 0xFFFF):
            raise ValueError("RTP seq must fit in uint16 (0..65535).")


@dataclass(frozen=True)
class PlayoutSlot:
    """Scheduled playout frame or packet-loss concealment directive."""

    seq: Optional[int]
    decision: PlayoutDecision
    playout_ms: int
    target_delay_ms: int
    plc_streak: int
    payload_len: int = 0
    comfort_noise: bool = False


@dataclass(frozen=True)
class BufferStats:
    """Telemetry snapshot balancing target playout delay and drop rate."""

    received: int
    played: int
    plc_concealed: int
    dropped_late: int
    dropped_duplicate: int
    jitter_ms: float
    target_delay_ms: int
    late_drop_rate: float
    buffered_frames: int


class WebRtcJitterCompensator:
    """Adaptive playout jitter buffer with RFC 3550 EWMA jitter tracking and PLC."""

    def __init__(self, config: Optional[JitterConfig] = None) -> None:
        self.config = config or JitterConfig()
        self._buffer: Dict[int, RtpAudioPacket] = {}
        self._base_origin_ms: Optional[int] = None
        self._next_play_seq: Optional[int] = None
        self._last_transit_ms: Optional[float] = None
        self._jitter_ms: float = 0.0
        self._target_delay_ms: int = max(
            self.config.min_delay_ms,
            min(self.config.max_delay_ms, self.config.initial_delay_ms),
        )
        self._plc_streak: int = 0
        self._received: int = 0
        self._played: int = 0
        self._plc_concealed: int = 0
        self._dropped_late: int = 0
        self._dropped_duplicate: int = 0

    @property
    def target_delay_ms(self) -> int:
        return self._target_delay_ms

    @property
    def jitter_ms(self) -> float:
        return round(self._jitter_ms, 3)

    def _update_jitter(self, pkt: RtpAudioPacket) -> None:
        transit = float(pkt.arrival_ms - pkt.timestamp_ms)
        if self._last_transit_ms is not None:
            delta = abs(transit - self._last_transit_ms)
            alpha = self.config.ewma_alpha
            self._jitter_ms = (1.0 - alpha) * self._jitter_ms + alpha * delta
            raw_target = int(round(self.config.min_delay_ms + self.config.jitter_multiplier * self._jitter_ms))
            # Quantize up to frame_ms multiples for smooth playout alignment
            step = self.config.frame_ms
            aligned = ((raw_target + step - 1) // step) * step
            self._target_delay_ms = max(
                self.config.min_delay_ms,
                min(self.config.max_delay_ms, aligned),
            )
        self._last_transit_ms = transit

    def push_packet(self, pkt: RtpAudioPacket) -> PlayoutDecision:
        """Ingest an RTP audio packet into the jitter buffer."""
        self._received += 1
        self._update_jitter(pkt)

        if self._base_origin_ms is None:
            self._base_origin_ms = pkt.arrival_ms - pkt.timestamp_ms

        if self._next_play_seq is None:
            self._next_play_seq = pkt.seq
        elif pkt.seq == self._next_play_seq or seq_after(pkt.seq, self._next_play_seq):
            pass
        else:
            self._dropped_late += 1
            return PlayoutDecision.DROP_LATE

        if pkt.seq in self._buffer:
            self._dropped_duplicate += 1
            return PlayoutDecision.DROP_DUPLICATE

        self._buffer[pkt.seq] = pkt
        # Trim oldest buffered packet only if overflowing hard limit
        while len(self._buffer) > self.config.max_buffer_frames:
            assert self._next_play_seq is not None
            if self._next_play_seq in self._buffer:
                del self._buffer[self._next_play_seq]
            self._next_play_seq = (self._next_play_seq + 1) & 0xFFFF
            self._dropped_late += 1

        return PlayoutDecision.BUFFERED

    def step_playout(self, now_ms: int) -> PlayoutSlot:
        """Evaluate playout at `now_ms`, returning a frame or PLC concealment slot."""
        if self._next_play_seq is None or self._base_origin_ms is None:
            return PlayoutSlot(
                seq=None,
                decision=PlayoutDecision.BUFFER_WAIT,
                playout_ms=now_ms,
                target_delay_ms=self._target_delay_ms,
                plc_streak=self._plc_streak,
            )

        seq = self._next_play_seq
        pkt = self._buffer.get(seq)

        # Wait until initial target playout delay has elapsed for the earliest queued packet
        if pkt is not None:
            due_ms = pkt.timestamp_ms + self._base_origin_ms + self._target_delay_ms
            if now_ms < due_ms and self._played == 0:
                return PlayoutSlot(
                    seq=seq,
                    decision=PlayoutDecision.BUFFER_WAIT,
                    playout_ms=now_ms,
                    target_delay_ms=self._target_delay_ms,
                    plc_streak=self._plc_streak,
                )
            del self._buffer[seq]
            self._next_play_seq = (seq + 1) & 0xFFFF
            self._played += 1
            self._plc_streak = 0
            return PlayoutSlot(
                seq=seq,
                decision=PlayoutDecision.PLAY_FRAME,
                playout_ms=now_ms,
                target_delay_ms=self._target_delay_ms,
                plc_streak=0,
                payload_len=len(pkt.payload_bytes),
                comfort_noise=pkt.comfort_noise,
            )

        # Check if any future packet is already past its due playout time
        future_due = [
            p.timestamp_ms + self._base_origin_ms + self._target_delay_ms
            for p in self._buffer.values()
        ]
        if future_due and min(future_due) <= now_ms:
            self._next_play_seq = (seq + 1) & 0xFFFF
            self._plc_concealed += 1
            self._plc_streak += 1
            return PlayoutSlot(
                seq=seq,
                decision=PlayoutDecision.PLC_CONCEAL,
                playout_ms=now_ms,
                target_delay_ms=self._target_delay_ms,
                plc_streak=self._plc_streak,
                comfort_noise=self._plc_streak >= 4,
            )

        return PlayoutSlot(
            seq=seq,
            decision=PlayoutDecision.BUFFER_WAIT,
            playout_ms=now_ms,
            target_delay_ms=self._target_delay_ms,
            plc_streak=self._plc_streak,
        )

    def stats(self) -> BufferStats:
        """Return current jitter, target delay, and drop-rate telemetry."""
        drop_rate = (self._dropped_late / self._received) if self._received > 0 else 0.0
        return BufferStats(
            received=self._received,
            played=self._played,
            plc_concealed=self._plc_concealed,
            dropped_late=self._dropped_late,
            dropped_duplicate=self._dropped_duplicate,
            jitter_ms=round(self._jitter_ms, 3),
            target_delay_ms=self._target_delay_ms,
            late_drop_rate=round(drop_rate, 4),
            buffered_frames=len(self._buffer),
        )
