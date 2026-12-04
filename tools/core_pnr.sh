#!/bin/bash
# Core-only synth + PnR of the Entry design (no SoC), for critical-path analysis.
# usage: tools/core_pnr.sh [MHZ]   -> /tmp/core/{nextpnr.log,yosys.log}
MHZ=${1:-87.5}
IMG=ghcr.io/manhattanreasoning/mrg-sandbox@sha256:63d944155353a114e736cc6f73c03c4a6bdce96e38a29a24d24398729aa51fcd
mkdir -p /tmp/core
cp design.py solver.py /tmp/core/
cat > /tmp/core/gen.py <<'PY'
import sys; sys.path.insert(0, '/core')
from amaranth.back import verilog
from design import Entry
e = Entry()
open('/core/top.v', 'w').write(verilog.convert(e, name='top', ports=[e.wb_cyc, e.wb_stb, e.wb_we, e.wb_adr, e.wb_dat_w, e.wb_sel, e.wb_dat_r, e.wb_ack]))
PY
docker run --rm --network=none -v /tmp/core:/core $IMG bash -c "
cd /core && /opt/venv/bin/python gen.py && yosys -q -l yosys.log -p 'synth_ecp5 -top top -json top.json' top.v && \
nextpnr-ecp5 --um5g-85k --speed 8 --package CABGA381 --json top.json --freq $MHZ --out-of-context --report report.json -l nextpnr.log --seed 1 >/dev/null 2>&1; \
grep -E 'Max frequency|LUT4|TRELLIS_FF|DP16KD' nextpnr.log | tail -6"
