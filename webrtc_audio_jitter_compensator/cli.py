"""CLI entrypoint for webrtc-audio-jitter-compensator."""
import argparse
import json
import sys
from typing import Any, Dict, List, Optional

from .core import JitterConfig, RtpAudioPacket, WebRtcJitterCompensator


def _default_packets() -> List[Dict[str, Any]]:
    # Out-of-order + missing seq 3 + jitter spike
    return [
        {"seq": 1, "timestamp_ms": 0, "arrival_ms": 20, "size": 320},
        {"seq": 2, "timestamp_ms": 20, "arrival_ms": 54, "size": 320},
        {"seq": 4, "timestamp_ms": 60, "arrival_ms": 88, "size": 320},
        {"seq": 5, "timestamp_ms": 80, "arrival_ms": 115, "size": 320},
    ]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="webrtc-audio-jitter-compensator",
        description="Simulate adaptive WebRTC jitter buffering and PLC slot scheduling.",
    )
    parser.add_argument("--packets-json", default=None, help="Path to JSON list of RTP packet dicts")
    parser.add_argument("--min-delay-ms", type=int, default=40, help="Minimum playout delay")
    parser.add_argument("--max-delay-ms", type=int, default=200, help="Maximum playout delay")
    args = parser.parse_args(argv)

    if args.packets_json:
        with open(args.packets_json, "r", encoding="utf-8") as fh:
            raw_packets = json.load(fh)
    else:
        raw_packets = _default_packets()

    comp = WebRtcJitterCompensator(
        JitterConfig(min_delay_ms=args.min_delay_ms, max_delay_ms=args.max_delay_ms)
    )
    ingest_log = []
    for item in raw_packets:
        pkt = RtpAudioPacket(
            seq=int(item["seq"]),
            timestamp_ms=int(item["timestamp_ms"]),
            arrival_ms=int(item["arrival_ms"]),
            payload_bytes=b"x" * int(item.get("size", 320)),
        )
        decision = comp.push_packet(pkt)
        ingest_log.append({"seq": pkt.seq, "decision": decision.value})

    slots = []
    for t in range(80, 220, 20):
        slot = comp.step_playout(t)
        slots.append(
            {
                "now_ms": t,
                "seq": slot.seq,
                "decision": slot.decision.value,
                "target_delay_ms": slot.target_delay_ms,
                "plc_streak": slot.plc_streak,
            }
        )

    st = comp.stats()
    print(
        json.dumps(
            {
                "ingest": ingest_log,
                "playout": slots,
                "stats": {
                    "received": st.received,
                    "played": st.played,
                    "plc_concealed": st.plc_concealed,
                    "dropped_late": st.dropped_late,
                    "jitter_ms": st.jitter_ms,
                    "target_delay_ms": st.target_delay_ms,
                    "late_drop_rate": st.late_drop_rate,
                },
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
