"""
synphly.calib.syspower
======================
Diagnostic of the VLA requantizer (rq) and switched-power (swpow) gains, which Synphly does not apply by default.

The rq/swpow gains are set or measured per scan. If they differ between the flux calibrator and a phase calibrator,
the flux bootstrapped to the phase calibrator (and transferred to its targets) is biased by the gain ratio when
they are not applied. This module only analyses the gencal tables (read with the CASA table tool by the caller);
it applies nothing. Pure numpy.

Gain tables from ``gencal(caltype='rq'|'swpow')`` (EVLASWPOW): FPARAM = [gain pol0, Tsys pol0, gain pol1,
Tsys pol1]. The bias expected on the flux of field B relative to field A, for one antenna and spw, is
(g_A / g_B)^2 (the correction scales a baseline by 1/(g_i g_j)); the median over antennas and spws per baseband is
reported. Checked on 23A-324 (K band): the rq ratios 1.22-1.30 between 3C286 and J1638+5720 account for the
1.14-1.35 flux difference between Synphly (rq off) and the EVLA pipeline (rq applied).

field_gains(field_id, antenna, spw, fparam, flag) -> {(field, antenna, spw): median gain}
bias_per_baseband(gains, field_a, field_b, baseband_of_spw) -> {baseband: {'ratio', 'n'}}
spw_shape(gains, field_a, field_b) -> {spw: fractional factor relative to the median over spws}
"""
from __future__ import annotations

import numpy as np


def field_gains(field_id, antenna, spw, fparam, flag):
    """Median gain (mean of the two polarisations) per (field, antenna, spw). fparam/flag: (4, nrow) or
    (4, 1, nrow) as read from FPARAM/FLAG."""
    p = np.asarray(fparam, dtype=float)
    f = np.asarray(flag, dtype=bool)
    if p.ndim == 3:
        p, f = p[:, 0, :], f[:, 0, :]
    g = np.where(f[[0, 2]], np.nan, p[[0, 2]])
    ok = np.isfinite(g).any(axis=0)
    g = np.where(ok, np.nansum(g, axis=0) / np.maximum(np.isfinite(g).sum(axis=0), 1), np.nan)
    keys = np.vstack([np.asarray(field_id), np.asarray(antenna), np.asarray(spw)]).astype(np.int64)
    keys, g = keys[:, ok], g[ok]
    if g.size == 0:
        return {}
    order = np.lexsort(keys[::-1])
    k, v = keys[:, order], g[order]
    brk = np.r_[True, np.any(k[:, 1:] != k[:, :-1], axis=0)]
    starts = np.flatnonzero(brk)
    ends = np.r_[starts[1:], len(v)]
    return {tuple(int(x) for x in k[:, s]): float(np.median(v[s:e])) for s, e in zip(starts, ends)}


def bias_per_baseband(gains, field_a, field_b, baseband_of_spw=None):
    """
    Expected flux bias of field_b relative to field_a when the gains are not applied: the median over antennas
    and spws of (g_a / g_b)^2, per baseband (all spws in one group 'all' without baseband names).
    A ratio > 1 means that applying the gains would make field_b brighter relative to field_a.
    """
    groups = {}
    for (fid, ant, spw), ga in gains.items():
        if fid != int(field_a):
            continue
        gb = gains.get((int(field_b), ant, spw))
        if gb is None or not (ga > 0 and gb > 0):
            continue
        bb = (baseband_of_spw or {}).get(spw, 'all') if baseband_of_spw else 'all'
        groups.setdefault(bb, []).append((ga / gb) ** 2)
    return {bb: {'ratio': float(np.median(r)), 'n': len(r)} for bb, r in sorted(groups.items())}


def max_deviation(bias):
    """Largest |ratio - 1| over the basebands of a bias_per_baseband result (0 if empty)."""
    return max((abs(v['ratio'] - 1) for v in bias.values()), default=0.0)


def spw_shape(gains, field_a, field_b, band_of_spw=None):
    """
    Per-spw flux factor of field_b relative to field_a that applying the gains would give (median over antennas of
    (g_a / g_b)^2), divided by its median over spws, minus 1: the spectral SHAPE of the correction, without the
    overall level. With the swpow gains it follows the system-temperature excess of one field over the other per
    spw (22A-426 S band: +12.5 % in spw 15 at J2246-1206, from geostationary satellites ~6.5 deg away).
    band_of_spw {spw: band}: normalise within each receiver band (several bands in one MS), so that a level
    difference between bands is not taken as a Tsys excess.
    """
    per = {}
    for (fid, ant, spw), ga in gains.items():
        if fid != int(field_a):
            continue
        gb = gains.get((int(field_b), ant, spw))
        if gb is not None and ga > 0 and gb > 0:
            per.setdefault(spw, []).append((ga / gb) ** 2)
    if not per:
        return {}
    fac = {s: float(np.median(v)) for s, v in per.items()}
    groups = {}
    for s in fac:
        groups.setdefault((band_of_spw or {}).get(int(s), ''), []).append(s)
    out = {}
    for spws in groups.values():
        med = float(np.median([fac[s] for s in spws]))
        out.update({int(s): fac[s] / med - 1 for s in spws})
    return dict(sorted(out.items()))
