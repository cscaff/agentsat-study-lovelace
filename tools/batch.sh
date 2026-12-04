#!/bin/bash
# usage: tools/batch.sh CAP OUT [key=val ...]   runs model on all instances, 3 parallel
CAP=$1; OUT=$2; shift 2
source ~/venv/bin/activate
ls /tmp/inst/*.cnf | xargs -P 3 -I{} timeout 1800 python tools/model.py {} $CAP arena_size=65536 "$@" > $OUT
