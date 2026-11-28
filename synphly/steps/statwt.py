"""
Visibility re-weighting with statwt, on the split target MSs (pass-1 ``*_1`` and final).

Why it is on by default (v0.8): calwt sets WEIGHT = |g_i g_j|^2 / SIGMA^2. That is a noise weight only if the raw
visibilities are normalised (switched power); otherwise every spw keeps its own raw amplitude scale k (requantizer
/ baseband gains), the gains absorb it and the weights are wrong by k^2. On GJ3323 (22B-220, L/S/C) this made the
continuum noise 1.56x (L) and 1.38x (S) worse than 1/sigma^2 weights, and RFI that is only on the target raised the
weight of the noisiest spws. statwt sets the weights from the measured scatter and does not depend on the input
weights (it is idempotent).

statwt runs on the split target MSs (DATA column), not on the calibrated MS: the calibration MS keeps its applycal
weights (nominal 1/SIGMA^2 since calwt is off by default in v0.9.0), so a run with ``do_run_statwt = false`` and a
fresh split gives back those weights, and the pass-1
statwt does not interact with pass 2. Calibrators are not re-weighted (on a bright source the scatter across the
channels includes its spectrum and the residual bandpass). Without split MSs (``do_split = false``) statwt falls back
to the target fields of the calibrated MS (CORRECTED column).
"""
from __future__ import annotations

import logging
import os

from ..casa import statwt

log = logging.getLogger(__name__)


def target_split_mss(ctx, split_result) -> list:
    """The split MSs (``[(field_id, outputvis)]``, as split_fields returns) of the target fields."""
    targets = {str(t) for t in ctx.target_fields_arr}
    return [ms for fid, ms in split_result if str(fid) in targets]


def _statwt(ctx, vis, **kw):
    statwt(vis=vis, preview=False, timebin=ctx.cfg.calibrate.statwt_timebin,
           statalg=ctx.cfg.calibrate.statwt_statalg, **kw)


def run_statwt(ctx, mss, datacolumn='data'):
    """statwt on each MS of ``mss``."""
    cal = ctx.cfg.calibrate
    log.info(f" ++==> Running statwt (timebin {cal.statwt_timebin}, statalg {cal.statwt_statalg}) "
             f"on {len(mss)} target MS(s).")
    for ms in mss:
        log.info(f"     - statwt {ms}")
        _statwt(ctx, ms, datacolumn=datacolumn)


def run_statwt_on_calibrated_ms(ctx, vis):
    """Fallback without split MSs: statwt on the target fields of the calibrated MS (CORRECTED). Its WEIGHT column
    then holds the statwt weights; a later applycal with calwt=False does not reset them."""
    fields = ','.join(str(t) for t in ctx.target_fields_arr)
    msg = (f"statwt: no split target MSs; re-weighting the targets ({fields}) in {os.path.basename(vis)} "
           f"(CORRECTED). To undo it, re-apply the calibration with calwt=True or run initweights.")
    log.warning(msg)
    ctx.warnings.append(msg)
    _statwt(ctx, vis, field=fields, datacolumn='corrected')


def existing_split_mss(ctx, iter=''):
    """[(field_id, ms)] of the split MSs of ``iter`` on disk, for a split made in an earlier run.

    With the field names of the saved field model: every ``fields/<field>/<field>*.calibrated<iter>.ms``, i.e. the
    per-band MSs and the all-band MS of older runs (before the per-band split). This needs no calibrated MS, which
    is often deleted once a run is finished. Without names: the split plan of the calibrated MS, or, for a field
    without any of its names, the all-band name."""
    import glob
    fields = (ctx.field_model or {}).get('fields', []) if isinstance(getattr(ctx, 'field_model', None), dict) else []
    if fields:
        rec = []
        for f in fields:
            name = str(f.get('name', '')).replace(' ', '').replace('/', '')
            if not name:
                continue
            pattern = os.path.join(ctx.paths.fields, glob.escape(name), f'{glob.escape(name)}*.calibrated{iter}.ms')
            rec += [(str(f['id']), ms) for ms in sorted(glob.glob(pattern))]
        return rec
    from .split import split_plan
    by_field = {}
    for f, _, _, _, ms in split_plan(ctx, ctx.vis_for_cal, iter):
        by_field.setdefault(str(f), []).append(ms)
    rec = []
    for f, planned in by_field.items():
        found = [ms for ms in planned if os.path.exists(ms)]
        if not found:
            d = os.path.dirname(planned[0])
            legacy = os.path.join(d, f'{os.path.basename(d)}.calibrated{iter}.ms')
            found = [legacy] if os.path.exists(legacy) else []
        rec += [(f, ms) for ms in found]
    return rec


def statwt_split_targets(ctx, iter=''):
    """statwt on the target MSs of the split ``iter`` ('_1' pass 1, '' final), as recorded by split_fields; for a
    split made in an earlier run, the existing split MSs (existing_split_mss). Returns the MSs re-weighted."""
    rec = ctx.split_mss.get(iter)
    if rec is None:
        rec = existing_split_mss(ctx, iter)
    mss = target_split_mss(ctx, rec)
    if mss:
        run_statwt(ctx, mss)
    return mss
