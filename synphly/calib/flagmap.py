"""
synphly.calib.flagmap
=====================
Flag fractions per (antenna, spw), for the flag-cascade diagnostic (steps/flagcascade.py). Pure numpy.

The delay and bandpass are solved on the bandpass calibrator only. When a flagging step leaves an antenna x spw of
that calibrator (almost) completely flagged, the next delay/bandpass solve has no solution for it, and
applymode='calflagstrict' then flags that antenna x spw on every target for the whole observation.

FlagMap.add(flag, antenna1, antenna2, spw)    accumulate one chunk (flag: npol x nchan x nrow)
FlagMap.fractions() -> {(antenna, spw): flagged fraction}
lost(fractions, threshold) -> set of (antenna, spw) flagged at least ``threshold``
summarize(pairs, antenna_names) -> {antenna name: [spws]}
"""
from __future__ import annotations

import numpy as np


class FlagMap:
    def __init__(self):
        self.flagged = {}
        self.total = {}

    def add(self, flag, antenna1, antenna2, spw):
        f = np.asarray(flag, dtype=bool)
        per_row_flagged = f.reshape(-1, f.shape[-1]).sum(axis=0)
        per_row_total = f.shape[0] * f.shape[1]
        for ants in (np.asarray(antenna1, dtype=np.int64), np.asarray(antenna2, dtype=np.int64)):
            nf = np.bincount(ants, weights=per_row_flagged)
            nr = np.bincount(ants)
            for a in np.flatnonzero(nr):
                key = (int(a), int(spw))
                self.flagged[key] = self.flagged.get(key, 0) + int(nf[a])
                self.total[key] = self.total.get(key, 0) + per_row_total * int(nr[a])

    def fractions(self):
        return {k: self.flagged[k] / self.total[k] for k in self.total if self.total[k] > 0}


def lost(fractions, threshold=0.95):
    return {k for k, v in fractions.items() if v >= threshold}


def summarize(pairs, antenna_names=None):
    """{antenna name: sorted spws} for a set of (antenna, spw)."""
    out = {}
    for a, s in sorted(pairs):
        name = str(antenna_names[a]) if antenna_names is not None and a < len(antenna_names) else str(a)
        out.setdefault(name, []).append(int(s))
    return out


def spw_ranges(spws):
    """[0,1,2,5,7,8] -> '0-2,5,7-8'."""
    spws = sorted(set(int(s) for s in spws))
    out, start = [], None
    for k, s in enumerate(spws):
        if start is None:
            start = s
        if k == len(spws) - 1 or spws[k + 1] != s + 1:
            out.append(f'{start}-{s}' if s != start else f'{s}')
            start = None
    return ','.join(out)
