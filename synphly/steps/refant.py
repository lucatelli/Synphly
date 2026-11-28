"""
Reference antenna selection (ported from v0.5 ``helper_functions.find_refant``).
"""
from __future__ import annotations

import logging

import numpy as np

from ..calib import tables as reg
from ..calib.flagmap import spw_ranges
from ..casa import gaincal, open_table
from . import _plots

log = logging.getLogger(__name__)


def find_refant(ctx, msfile, field, tablename):
    """
    This function comes from the e-MERLIN CASA Pipeline.
    https://github.com/e-merlin/eMERLIN_CASA_pipeline/blob/master/functions/eMCP_functions.py#L1501

    It finds the best reference antenna for calibration: solve per-scan phases on ``field`` and rank the
    antennas by their worst baseband x polarization (rank_refants). Returns a comma-separated antenna list.
    """
    # Find phase solutions per scan (reuse follows cfg.pipeline.reuse_tables):
    kw = dict(vis=msfile, caltable=tablename, field=field, refantmode='flex', solint='inf', minblperant=3,
              gaintype='G', calmode='p')
    rec = reg.new_record(ctx, tablename, 'refant', dict(task='gaincal', **{k: v for k, v in kw.items()
                                                                           if k != 'caltable'}),
                         stage='find_refant', solint='inf', fields=field, vis=msfile)
    if not reg.prepare(ctx, rec):
        gaincal(**kw)
    reg.check_solutions(ctx, rec)
    reg.write_record(ctx, rec)

    _plots.snr(ctx, tablename, cut_off=3.0)

    with open_table(tablename + '/ANTENNA') as tb:
        antenna_names = np.asarray(tb.getcol('NAME'))
    with open_table(tablename + '/SPECTRAL_WINDOW') as tb:
        spw_names = list(tb.getcol('NAME'))
    with open_table(tablename) as tb:
        antenna_ids = np.asarray(tb.getcol('ANTENNA1'))
        spw_ids = np.asarray(tb.getcol('SPECTRAL_WINDOW_ID'))
        field_ids = np.asarray(tb.getcol('FIELD_ID'))
        times = np.asarray(tb.getcol('TIME'))
        flags = np.asarray(tb.getcol('FLAG'))[:, 0, :]
        snrs = np.asarray(tb.getcol('SNR'))[:, 0, :]
    groups = spw_groups(spw_names)
    corr_names = _corr_labels(msfile, flags.shape[0])
    order, info = rank_refants(antenna_ids, spw_ids, field_ids, times, flags, snrs, groups)

    log.info(' ++==>> Antennas ranked by their worst baseband x polarization '
             '(% good solutions, then normalised SNR):')
    for a in order:
        d = info[a]
        g, c = d['worst']
        log.info(f" ++==>> {antenna_names[a]:5}: worst {d['good_frac'] * 100:5.1f}% good, "
                 f"norm. SNR {d['norm_snr']:4.2f} ({g}, {corr_names[c]}); "
                 f"all: {d['good_frac_all'] * 100:5.1f}% good")
    dead = [a for a in order if info[a]['good_frac'] < DEAD_GOOD_FRAC and info[a]['good_frac_all'] > 0.5]
    for a in dead:
        g, c = info[a]['worst']
        spws = sorted(int(s) for s in np.unique(spw_ids) if groups[int(s)] == g)
        sel = spw_ranges(spws).replace('-', '~')
        corr = corr_names[c] * 2 if len(corr_names[c]) == 1 else corr_names[c]     # 'L' -> 'LL'
        msg = (f"Refant search: {antenna_names[a]} {corr} has {info[a]['good_frac'] * 100:.0f}% good "
               f"solutions in baseband {g} (spw {sel}) while the rest of the antenna is fine; "
               f"it is ranked at the bottom of the refant list. Consider flagging it: "
               f"flagdata(antenna='{antenna_names[a]}', spw='{sel}', correlation='{corr}')")
        log.warning(msg)
        if msg not in ctx.warnings:
            ctx.warnings.append(msg)
    if info[order[0]]['good_frac'] < 0.9:
        log.info(' ++==>> Small fraction of good solutions with selected refant!')
        log.info(' ++==>> Please inspect antennas to select optimal refant')
    return ','.join(antenna_names[order])


# an antenna whose worst baseband x polarization has fewer good solutions than this is reported as dead there
DEAD_GOOD_FRAC = 0.1


def spw_groups(spw_names) -> dict:
    """
    spw id -> group label. VLA spw names look like ``EVLA_KA#B2D2#48``: the group is receiver + baseband
    (``EVLA_KA#B2D2``), so bands of a multi-band MS stay separate. Names without '#' are their own group.
    """
    out = {}
    for i, n in enumerate(spw_names):
        parts = str(n).split('#')
        out[i] = '#'.join(parts[:2]) if len(parts) >= 3 else f'spw{i}'
    return out


def _corr_labels(vis, ncorr):
    """Receptor labels of the caltable polarization axis (e.g. ['R', 'L']); 'pol0', 'pol1' if unknown."""
    try:
        with open_table(vis + '/FEED') as tb:
            pt = tb.getcol('POLARIZATION_TYPE')
        labels = [str(x) for x in np.asarray(pt)[:, 0]]
        if len(labels) == ncorr:
            return labels
    except Exception:  # noqa: BLE001 - labels are cosmetic
        pass
    return [f'pol{c}' for c in range(ncorr)]


def rank_refants(ant, spw, field, time, flags, snr, groups):
    """
    Rank the antennas of a per-scan phase table as reference antenna.

    ``flags``/``snr``: (ncorr, nrow) for one channel; ``ant``/``spw``/``field``/``time``: (nrow,);
    ``groups``: spw id -> baseband label (spw_groups).

    For every antenna and every (baseband, polarization):
      * the fraction of unflagged solutions, and
      * the median normalised SNR (SNR / median SNR of all antennas in the same spw, field, time and
        polarization; flagged solutions count as 0).
    The score of an antenna is its *worst* (baseband, polarization): the refant must be usable everywhere, as
    with refantmode='strict' one dead polarization of the refant in one baseband flags every antenna there.
    Sorted by worst good fraction, then worst normalised SNR (ties are common: most antennas have 100% good
    solutions), then antenna id.

    Returns (ordered antenna ids, {ant: {'good_frac', 'norm_snr', 'worst': (group, corr), 'good_frac_all'}}).
    """
    ant, spw = np.asarray(ant), np.asarray(spw)
    flags, snr = np.asarray(flags, bool), np.asarray(snr, float)
    ncorr = flags.shape[0]
    norm = np.zeros_like(snr)
    key = np.stack([spw, np.asarray(field), np.round(np.asarray(time, float), 1)]).T
    _, inv = np.unique(key, axis=0, return_inverse=True)
    inv = np.ravel(inv)
    for g in np.unique(inv):
        m = inv == g
        for c in range(ncorr):
            good = ~flags[c, m]
            if not good.any():
                continue
            med = np.median(snr[c, m][good])
            if med > 0:
                norm[c, m] = np.where(good, snr[c, m] / med, 0.0)
    grp = np.array([groups.get(int(s), f'spw{int(s)}') for s in spw])
    info = {}
    for a in np.unique(ant):
        ma = ant == a
        best = None
        for g in np.unique(grp[ma]):
            m = ma & (grp == g)
            for c in range(ncorr):
                gf = float(np.mean(~flags[c, m]))
                ns = float(np.median(norm[c, m]))
                cand = (gf, ns, (str(g), c))
                if best is None or (cand[0], cand[1]) < (best[0], best[1]):
                    best = cand
        info[int(a)] = {'good_frac': best[0], 'norm_snr': best[1], 'worst': best[2],
                        'good_frac_all': float(np.mean(~flags[:, ma]))}
    order = sorted(info, key=lambda a: (-round(info[a]['good_frac'], 3), -info[a]['norm_snr'], a))
    return order, info


def select_refant(ctx):
    """
    The v0.5 main.py ``do_refant`` block. ``cfg.calibrate.refant`` 'None' (or empty) -> automatic
    selection with find_refant; otherwise the configured list is used.
    Fixes 03 bug 1 (v0.5 left ``refant`` undefined when a refant was configured).
    """
    _refant = ctx.cfg.calibrate.refant
    refant = None if _refant in ('None', '') else _refant
    log.info("Selecting ref antenna.")
    if refant is None:
        log.info("No refant specified. Finding refant by fraction of good solutions.")
        tablename_refant = f"{ctx.paths.calibration}/find_refant.phase"
        ref_antenna = find_refant(ctx, msfile=ctx.vis_for_cal, field=ctx.calibrators_all,
                                  tablename=tablename_refant)
    else:
        log.info("Using refant specified in the config file.")
        ref_antenna = refant
    ctx.ref_antenna = ref_antenna
    ctx.ref_antenna_list = ref_antenna.split(',')
    log.info(f"Reference antenna(s): {ref_antenna}")
    return ref_antenna
