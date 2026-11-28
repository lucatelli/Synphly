"""
Flag-cascade diagnostic (``[flagging] report_flag_cascade``): after each step that flags the bandpass calibrator
(bandpass applycal, calibrator applycal, calibrator autoflag, clip), find the antenna x spw combinations of the
bandpass calibrator that have just become (almost) fully flagged. The delay and bandpass are solved on that
calibrator only, so these combinations get no solution in the next pass, and applymode='calflagstrict' flags them
on every target for the whole observation (23A-324, K band: 124 antenna x spw lost between the passes, +10.7 % of
the target flagged in applycal_science_2).

Read-only: one chunked read of FLAG for the bandpass-calibrator rows per snapshot. A failure is a warning.
State: ctx.flag_cascade = {'last': [[ant, spw], ...], 'events': [{'step', 'iteration', 'lost', 'by_antenna'}]}.
"""
from __future__ import annotations

import logging
import os

from ..calib import flagmap
from ..casa import open_ms, open_msmd, open_table

log = logging.getLogger(__name__)

THRESHOLD = 0.95
CHUNK_ROWS = 200000


def bandpass_cal_flagmap(vis, field_ids):
    """FlagMap of the given fields, per (antenna, spw)."""
    with open_table(os.path.join(vis, 'DATA_DESCRIPTION')) as tb:
        dd_spw = list(tb.getcol('SPECTRAL_WINDOW_ID'))
    fm = flagmap.FlagMap()
    sel = ', '.join(str(int(f)) for f in field_ids)
    with open_ms(vis) as ms:
        for dd, spw in enumerate(dd_spw):
            ms.selectinit(reset=True)
            try:
                ms.selecttaql(f'DATA_DESC_ID=={dd} && FIELD_ID IN [{sel}]')
            except RuntimeError:          # no rows for this spw
                continue
            ms.selectinit(datadescid=int(dd))
            ms.iterinit(maxrows=CHUNK_ROWS)
            more = ms.iterorigin()
            while more:
                d = ms.getdata(['flag', 'antenna1', 'antenna2'])
                if d.get('flag') is not None and d['flag'].size:
                    fm.add(d['flag'], d['antenna1'], d['antenna2'], spw)
                more = ms.iternext()
    return fm


def snapshot(ctx, step, i):
    """Compare the fully flagged antenna x spw of the bandpass calibrator with the previous snapshot; warn about
    the new ones. ``step`` is a label such as 'cal_rflag_1'."""
    if not ctx.cfg.flagging.report_flag_cascade:
        return
    try:
        from .ms_info import field_model
        fm = field_model(ctx)
        bp = fm.ids('bandpass')
        if not bp:
            return
        fr = bandpass_cal_flagmap(ctx.vis_for_cal, bp).fractions()
        now = flagmap.lost(fr, THRESHOLD)
        state = ctx.flag_cascade
        prev = {tuple(x) for x in state.get('last', [])}
        new = sorted(now - prev) if 'last' in state else []
        state['last'] = [list(x) for x in sorted(now)]
        if new:
            with open_msmd(ctx.vis_for_cal) as msmd:
                names = list(msmd.antennanames())
            by_ant = flagmap.summarize(new, names)
            nspw = len({s for _, s in fr})
            state.setdefault('events', []).append({'step': step, 'iteration': i, 'lost': len(new),
                                                   'by_antenna': by_ant})
            detail = '; '.join(f"{a} spw {flagmap.spw_ranges(s)}" for a, s in by_ant.items())
            msg = (f"{step}: {len(new)} antenna x spw of the bandpass calibrator became >= {THRESHOLD:.0%} flagged "
                   f"({detail}; {nspw} spws in total). The next delay/bandpass solve has no solution for them, and "
                   f"calflagstrict will flag them on every target.")
            log.warning(msg)
            ctx.warnings.append(msg)
        else:
            log.info(f"{step}: no antenna x spw of the bandpass calibrator newly fully flagged "
                     f"({len(now)} in total).")
    except Exception as e:
        log.warning(f"Flag-cascade diagnostic not done after {step}: {e}")
