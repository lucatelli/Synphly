"""
Path-consistent phase interpolation for the targets (``[calibrate] do_phase_path_interp``).

applycal interpolates the scan-averaged phases of the phase calibrator (allcal_p_inf) linearly in time, each spw
along the shortest arc. A path change between two visits of more than half a wavelength at the top of the band is
then interpolated the wrong way round in the upper spws (synphly.calib.phasepath). When that happens, a dense copy
of the table ``<...>_pathinterp.tb`` is written, with solutions inserted between the two visits along the
path-consistent phase, and the targets get that copy. The calibrators are not affected (they use their own
solutions at the solution times).

Nothing is written when no solution is aliased. A failure is a warning and the targets get the original table.

Output: ctx.phase_path[i] = {'table', 'events': [...]}, a warning listing the pairs of visits and antennas.
"""
from __future__ import annotations

import logging
import os
import shutil

import numpy as np

from ..bands import bands_from_spws
from ..calib import phasepath
from ..calib import tables as reg
from ..casa import open_msmd, open_table

log = logging.getLogger(__name__)

SUFFIX = '_pathinterp'


def dense_table_path(table: str) -> str:
    root, ext = os.path.splitext(table.rstrip('/'))
    return root + SUFFIX + ext


def _write_dense(table, out, new):
    """Copy ``table`` to ``out`` and insert the ``new`` rows, all rows sorted by time."""
    if os.path.exists(out):
        shutil.rmtree(out)
    shutil.copytree(table, out)
    n_new = new['time'].size
    with open_table(out, nomodify=False) as tb:
        n0 = tb.nrows()
        cols = {}
        for name in tb.colnames():
            if n0 and not tb.iscelldefined(name, 0):      # a column without values (WEIGHT): left as it is
                continue
            cols[name] = tb.getcol(name)
        tpl = new['template']
        full = {}
        for name, v in cols.items():
            add = v[..., tpl]
            if name == 'TIME':
                add = new['time']
            elif name == 'CPARAM':
                add = new['cparam'].astype(v.dtype)
            elif name == 'FLAG':
                add = new['flag']
            full[name] = np.concatenate([v, add], axis=-1)
        order = np.argsort(full['TIME'], kind='stable')
        tb.addrows(n_new)
        for name, v in full.items():
            tb.putcol(name, v[..., order])
    return n0, n_new


def densify_phase_table(ctx, table, vis, i):
    """Returns the table the targets should get: the dense copy when solutions are aliased, else ``table``."""
    if not ctx.cfg.calibrate.do_phase_path_interp:
        return table
    try:
        from .ms_info import field_model
        from .setjy_fluxcal import spw_mean_freqs
        fm = field_model(ctx)
        with open_table(table) as tb:
            cols = {c: tb.getcol(c) for c in ('TIME', 'FIELD_ID', 'SCAN_NUMBER', 'ANTENNA1', 'SPECTRAL_WINDOW_ID',
                                              'CPARAM', 'FLAG')}
        with open_msmd(vis) as msmd:
            names = list(msmd.namesforspws())
            ant_names = list(msmd.antennanames())
        freqs = np.asarray(spw_mean_freqs(vis), dtype=float)
        new, events = phasepath.densify(cols['TIME'], cols['FIELD_ID'], cols['SCAN_NUMBER'], cols['ANTENNA1'],
                                        cols['SPECTRAL_WINDOW_ID'], cols['CPARAM'], cols['FLAG'], freqs,
                                        fields=[int(f) for f in fm.ids('phase')],
                                        groups=bands_from_spws(names, freqs))
        if not events:
            log.info(f"Phase interpolation, pass {i}: no phase change between phase-calibrator visits is beyond "
                     f"180 deg in a spw (or none could be fitted uniquely); the targets get {os.path.basename(table)}.")
            ctx.phase_path[str(i)] = {'table': '', 'events': []}
            return table
        out = dense_table_path(table)
        rec = reg.new_record(ctx, out, 'G', {'derived_from': os.path.basename(table),
                                             'max_step_deg': phasepath.MAX_STEP_DEG},
                             gaintables=[table], stage='_allcal_p_inf_pathinterp_', iteration=i,
                             fields=','.join(str(f) for f in fm.ids('phase')), vis='', flag_fp='')
        n0, n_new = _write_dense(table, out, new)
        reg.write_record(ctx, rec)
        for e in events:
            e['field_name'] = fm.records[e['field']].name
            e['antennas'] = {ant_names[a] if a < len(ant_names) else str(a): v for a, v in e['antennas'].items()}
            e['not_unique'] = [ant_names[a] if a < len(ant_names) else str(a) for a in e['not_unique']]
        ctx.phase_path[str(i)] = {'table': os.path.basename(out), 'events': events}
        parts = []
        for e in events:
            worst = sorted(e['antennas'].items(), key=lambda kv: -abs(kv[1]['path_mm']))[:4]
            parts.append(f"{e['field_name']} scans {e['scans'][0]}->{e['scans'][1]}"
                         + (f" [{e['group']}]" if len({x['group'] for x in events}) > 1 else '')
                         + f": {e['n_aliased']} antenna x spw x pol ("
                         + ', '.join(f"{a} {v['path_mm']:+.0f} mm" for a, v in worst)
                         + (', ...' if len(e['antennas']) > 4 else '') + ')')
        msg = (f"Phase interpolation, pass {i}: the path change between phase-calibrator visits exceeds half a "
               f"wavelength in part of the band; per-spw linear interpolation would go the wrong way round there. "
               f"The targets get {os.path.basename(out)} ({n_new} solutions inserted along the path-consistent "
               f"phase). " + '; '.join(parts) + '.')
        log.warning(msg)
        ctx.warnings.append(msg)
        return out
    except Exception as e:
        log.warning(f"Path-consistent phase interpolation not done for pass {i} ({e}); the targets get "
                    f"{os.path.basename(table)}.")
        return table
