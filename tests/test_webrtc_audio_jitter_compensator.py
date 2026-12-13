"""Unit tests for webrtc_audio_jitter_compensator."""
import io
import json
import unittest
from contextlib import redirect_stdout

from webrtc_audio_jitter_compensator import (
    JitterConfig,
    PlayoutDecision,
    RtpAudioPacket,
    WebRtcJitterCompensator,
    seq_after,
)
from webrtc_audio_jitter_compensator.cli import main


class TestWebRtcJitterCompensator(unittest.TestCase):
    def test_seq_wraparound_ordering(self) -> None:
        self.assertTrue(seq_after(0, 65535))
        self.assertTrue(seq_after(10, 65530))
        self.assertFalse(seq_after(65535, 0))

    def test_reordering_and_plc_concealment_on_gap(self) -> None:
        comp = WebRtcJitterCompensator(JitterConfig(min_delay_ms=40, initial_delay_ms=40))
        comp.push_packet(RtpAudioPacket(seq=1, timestamp_ms=0, arrival_ms=10, payload_bytes=b"1111"))
        # seq 2 missing; seq 3 arrives out of order
        comp.push_packet(RtpAudioPacket(seq=3, timestamp_ms=40, arrival_ms=52, payload_bytes=b"3333"))

        # Before target delay (10 + 0 + 40 = 50ms), wait
        s_wait = comp.step_playout(30)
        self.assertEqual(s_wait.decision, PlayoutDecision.BUFFER_WAIT)

        # At 50ms, play seq 1
        s1 = comp.step_playout(50)
        self.assertEqual(s1.decision, PlayoutDecision.PLAY_FRAME)
        self.assertEqual(s1.seq, 1)

        # At 95ms, seq 3 is due, seq 2 never arrived -> PLC_CONCEAL seq 2
        s2 = comp.step_playout(95)
        self.assertEqual(s2.decision, PlayoutDecision.PLC_CONCEAL)
        self.assertEqual(s2.seq, 2)
        self.assertEqual(s2.plc_streak, 1)

        # Next step plays seq 3 and resets plc_streak
        s3 = comp.step_playout(95)
        self.assertEqual(s3.decision, PlayoutDecision.PLAY_FRAME)
        self.assertEqual(s3.seq, 3)
        self.assertEqual(s3.plc_streak, 0)

    def test_late_and_duplicate_packets_rejected(self) -> None:
        comp = WebRtcJitterCompensator(JitterConfig(min_delay_ms=40, initial_delay_ms=40))
        comp.push_packet(RtpAudioPacket(seq=10, timestamp_ms=0, arrival_ms=10))
        dup = comp.push_packet(RtpAudioPacket(seq=10, timestamp_ms=0, arrival_ms=12))
        self.assertEqual(dup, PlayoutDecision.DROP_DUPLICATE)

        comp.step_playout(60)  # advances _next_play_seq to 11
        late = comp.push_packet(RtpAudioPacket(seq=10, timestamp_ms=0, arrival_ms=70))
        self.assertEqual(late, PlayoutDecision.DROP_LATE)
        self.assertEqual(comp.stats().dropped_late, 1)

    def test_jitter_adapts_target_delay(self) -> None:
        comp = WebRtcJitterCompensator(JitterConfig(min_delay_ms=40, max_delay_ms=200, ewma_alpha=0.5))
        comp.push_packet(RtpAudioPacket(seq=1, timestamp_ms=0, arrival_ms=10))
        comp.push_packet(RtpAudioPacket(seq=2, timestamp_ms=20, arrival_ms=80))  # 50ms transit spike
        self.assertGreater(comp.target_delay_ms, 40)
        self.assertLessEqual(comp.target_delay_ms, 200)

    def test_cli_demo(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main([])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertGreaterEqual(data["stats"]["played"], 1)
        self.assertGreaterEqual(data["stats"]["plc_concealed"], 1)


if __name__ == "__main__":
    unittest.main()
