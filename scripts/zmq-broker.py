#!/usr/bin/env python3
"""ZMQ broker: relay one srsRAN gNB to a configurable set of srsUEs (simulated radio).

Which UEs to relay is set by BROKER_UES (comma-separated UE indices, default all 7):
    BROKER_UES=1,2,3,4,5,6,7   # full 7-slice cell
    BROKER_UES=1,2             # just UE1 + UE2 (victim + sink)

UE i uses rx port 2000+100*i and tx port 2001+100*i (UE1 -> 2100/2101, ... UE7 -> 2700/2701).

Fewer UEs at a time is the reliable way to exercise the USER PLANE: summing many UEs'
full-band uplinks into the single gNB receiver degrades the data bearer (control plane
still attaches, but iperf/ping fail). 2-3 UEs pass data cleanly. The broker blocks via
signal.pause(), so it survives a detached (no-stdin) launch -- do NOT end on input().
"""
import os
import signal
from gnuradio import gr, blocks, zeromq

SRATE = 23.04e6
GNB_TX, GNB_RX = 2000, 2001
UE_IDX = [int(x) for x in os.environ.get("BROKER_UES", "1,2,3,4,5,6,7").split(",") if x.strip()]
UE_PORTS = [2000 + 100 * i for i in UE_IDX]
# gentle per-UE uplink taper (approximates uplink power control in the summed stream)
UE_UL_GAINS = [max(0.5, 1.0 - 0.07 * n) for n in range(len(UE_IDX))]


class Broker(gr.top_block):
    def __init__(self):
        gr.top_block.__init__(self, "multi-ue-broker")
        c = gr.sizeof_gr_complex

        # Downlink: gNB -> every UE
        dl_in = zeromq.req_source(c, 1, f"tcp://127.0.0.1:{GNB_TX}", 100, False, -1)
        dl = blocks.throttle(c, SRATE, True)
        self.connect(dl_in, dl)

        # Uplink: sum of all UEs -> gNB
        ul_sum = blocks.add_vcc(1)
        ul_out = zeromq.rep_sink(c, 1, f"tcp://127.0.0.1:{GNB_RX}", 100, False, -1)
        self.connect(ul_sum, ul_out)

        for n, (port, gain) in enumerate(zip(UE_PORTS, UE_UL_GAINS)):
            ue_rx = zeromq.rep_sink(c, 1, f"tcp://127.0.0.1:{port}", 100, False, -1)
            self.connect(dl, ue_rx)
            ue_tx = zeromq.req_source(c, 1, f"tcp://127.0.0.1:{port + 1}", 100, False, -1)
            self.connect(ue_tx, blocks.multiply_const_cc(gain), (ul_sum, n))


if __name__ == "__main__":
    print(f"broker relaying UEs {UE_IDX} (rx ports {UE_PORTS})", flush=True)
    tb = Broker()
    tb.start()
    try:
        signal.pause()            # block forever; survives a no-stdin / detached launch
    except KeyboardInterrupt:
        pass
    tb.stop()
    tb.wait()
