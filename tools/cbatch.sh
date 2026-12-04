#!/bin/bash
# usage: tools/cbatch.sh OUT [cmodel args after cap...]  (cycle cap MAXCYC, default 18e9 = 200 s @ 90 MHz)
OUT=$1; shift
ls /tmp/inst/*.cnf | xargs -P 3 -I{} /tmp/cmodel {} 100000000 "$@" > $OUT
sort -o $OUT $OUT
