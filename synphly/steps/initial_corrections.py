"""
A-priori calibration tables: antenna positions, gain curve, opacity (ported from v0.5
``calibrate.initial_corrections``), and the requantizer gains when ``[calibrate] do_rq_correction`` (off by default,
as in v0.5). Switched power (swpow) is never applied.

With ``do_syspower_diagnostic`` (default) the rq and swpow gain tables are also made and analysed, without applying
them: the flux bias they imply between the flux calibrator and each phase calibrator, and between each phase
calibrator and its targets, is logged per baseband, stored in ``ctx.syspower_diag`` and in
``calibration/syspower_diagnostic.json``, and a warning is issued above ``syspower_warn_frac``.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import time

import numpy as np

from ..calib import syspower
from ..calib import tables as reg
from ..calib.spectral import vla_baseband_of_spw
from ..casa import gencal, open_msmd, open_table, plotweather

log = logging.getLogger(__name__)


def _gencal(ctx, vis, caltable, stage, **kw):
    """gencal through the table registry (reuse policy cfg.pipeline.reuse_tables). gencal does not depend on
    the flags, so the input hash has no flag fingerprint."""
    params = dict(task='gencal', vis=vis, **kw)
    rec = reg.new_record(ctx, caltable, 'init', params, stage=stage, vis=vis, flag_fp='')
    if not reg.prepare(ctx, rec):
        gencal(vis=vis, caltable=caltable, **kw)
    if os.path.exists(caltable):
        reg.write_record(ctx, rec)


def _require_table(caltable, what):
    if not os.path.exists(caltable):
        raise RuntimeError(f"gencal did not produce the {what} table {caltable}")


def initial_corrections(ctx, vis):
    """Returns (init_tables, init_tables_dict). Table reuse follows cfg.pipeline.reuse_tables (v0.5: reuse
    whenever the file exists)."""
    initial_corrections_starttime = time.time()

    calibration_dir = ctx.paths.calibration
    plots_dir = ctx.paths.plots

    if not os.path.exists(calibration_dir):
        log.warning("Calibration dir must be specified")

    init_tables = []
    init_tables_dict = {}

    # antenna positions (appended only if gencal produced a table)
    caltable = f"{calibration_dir}/{os.path.basename(vis.replace('.ms', '_antpos.tb'))}"
    # Optional (as v0.5): gencal produces no table when there are no corrections, and it needs the online
    # antenna-position database. A failure is a warning in the run report, not an error.
    try:
        log.info("Generating cal solutions for antenna positions")
        _gencal(ctx, vis, caltable, 'antpos', caltype='antpos')
        if os.path.exists(caltable):
            init_tables.append(caltable)
            init_tables_dict['antpos'] = caltable
        else:
            log.info("No antenna position corrections (gencal produced no table).")
    except Exception as e:
        msg = f"Antenna position corrections not applied: gencal(caltype='antpos') failed ({e})."
        log.warning(msg)
        ctx.warnings.append(msg)

    # gain curves (required: a failure stops the step; v0.5 logged it and calibrated without the gain curve)
    caltable = f"{calibration_dir}/{os.path.basename(vis.replace('.ms', '_gaincurve.tb'))}"
    log.info("Generating cal solutions for gaincurves")
    try:
        _gencal(ctx, vis, caltable, 'gaincurve', caltype='gc')
        _require_table(caltable, 'gaincurve')
    except Exception as e:
        log.critical(f"Exception {e} while generating {caltable}")
        raise
    init_tables.append(caltable)
    init_tables_dict['gaincurve'] = caltable

    # NB: Implement tec corrections -- for low frequencies
    with open_msmd(vis) as msmd:
        bandwidth = msmd.bandwidths()
        nspw = len(bandwidth)
    spws = []
    for i in range(0, nspw):
        spws.append(str(i))
    all_spw = ', '.join(spws)

    # opacities (required: a failure stops the step; v0.5 logged it and calibrated without the opacity table)
    log.info("Generating cal tables for opacities")
    weather_plot = vis + '_weather.pdf'
    try:
        myTau = plotweather(vis=vis, seasonal_weight=0.5, doPlot=True, plotName=weather_plot)
    except Exception as e:
        log.critical(f"Exception {e} while running plotweather")
        raise
    # v0.5: os.system(f'mv {weather_plot} {plots_dir}') (a failure never stopped the step)
    try:
        if os.path.exists(weather_plot):
            shutil.move(weather_plot, os.path.join(plots_dir, os.path.basename(weather_plot)))
    except OSError as e:
        log.warning(f"Could not move {weather_plot} to {plots_dir}: {e}")
    caltable = f"{calibration_dir}/{os.path.basename(vis.replace('.ms', '_opacity.tb'))}"
    log.info(f"Generating weather caltable {caltable}")
    try:
        _gencal(ctx, vis, caltable, 'opacity', caltype='opac', spw=all_spw, parameter=myTau)
        _require_table(caltable, 'opacity')
    except Exception as e:
        log.critical(f"Exception {e} while generating cal for opacity")
        raise
    init_tables.append(caltable)
    init_tables_dict['opacity'] = caltable

    c = ctx.cfg.calibrate
    rq_table = f"{calibration_dir}/{os.path.basename(vis.replace('.ms', '_rq.tb'))}"
    if c.do_rq_correction:
        log.info("Generating the requantizer gain table (do_rq_correction = true)")
        try:
            _gencal(ctx, vis, rq_table, 'rq', caltype='rq')
            _require_table(rq_table, 'requantizer')
        except Exception as e:
            log.critical(f"Exception {e} while generating {rq_table}")
            raise
        init_tables.append(rq_table)
        init_tables_dict['rq'] = rq_table

    if c.do_syspower_diagnostic:
        try:
            syspower_diagnostic(ctx, vis, rq_table)
        except Exception as e:
            msg = f"rq/swpow diagnostic not done: {e}"
            log.warning(msg)
            ctx.warnings.append(msg)

    initial_corrections_time = time.time() - initial_corrections_starttime
    log.info(f"Initial calibrations took {initial_corrections_time / 60:.2f} minutes")
    return init_tables, init_tables_dict


def syspower_diagnostic(ctx, vis, rq_table):
    """
    Make the rq and swpow gain tables (not applied) and log the flux bias they imply per baseband between the
    flux calibrator and each phase calibrator, and between each phase calibrator and its targets.
    Stores {'rq': {...}, 'swpow': {...}} in ctx.syspower_diag and calibration/syspower_diagnostic.json.
    """
    from .ms_info import field_model
    fm = field_model(ctx)
    names = {fid: fm.records[fid].name for fid in fm.records}
    pairs = [(f, p, 'flux->phase') for f in fm.ids('flux') for p in fm.ids('phase') if f != p]
    # per band calibrator (band switching: a target can use another phase calibrator at L than at S/C)
    pairs += list(dict.fromkeys((p, t, 'phase->target') for t, m in fm.phasecal_for_target_band().items()
                                for p in m.values()))
    if not pairs:
        log.info("rq/swpow diagnostic: no flux/phase calibrator or target pairs.")
        return {}
    from ..bands import band_of_spw
    with open_msmd(vis) as msmd:
        spw_names = list(msmd.namesforspws())
        spw_freqs = [float(np.mean(msmd.chanfreqs(s))) for s in range(msmd.nspw())]
    bb = vla_baseband_of_spw(spw_names)
    band_map = band_of_spw(spw_names, spw_freqs)          # per-band normalisation of the per-spw shape
    warn_frac = ctx.cfg.calibrate.syspower_warn_frac
    calibration_dir = ctx.paths.calibration
    out = {}
    for ct, table in (('rq', rq_table),
                      ('swpow', f"{calibration_dir}/{os.path.basename(vis.replace('.ms', '_swpow_diag.tb'))}")):
        if not (ct == 'rq' and ctx.cfg.calibrate.do_rq_correction):   # else: the applied rq table (made above)
            log.info(f"rq/swpow diagnostic: gencal(caltype='{ct}') -> {table} (not applied)")
            _gencal(ctx, vis, table, f'{ct}_diag', caltype=ct)
        _require_table(table, ct)
        with open_table(table) as tb:
            gains = syspower.field_gains(tb.getcol('FIELD_ID'), tb.getcol('ANTENNA1'),
                                         tb.getcol('SPECTRAL_WINDOW_ID'), tb.getcol('FPARAM'), tb.getcol('FLAG'))
        res = []
        for a, b, kind in pairs:
            bias = syspower.bias_per_baseband(gains, a, b, bb)
            if not bias:
                continue
            dev = syspower.max_deviation(bias)
            res.append({'kind': kind, 'from_id': int(a), 'from': names.get(a, str(a)), 'to_id': int(b),
                        'to': names.get(b, str(b)), 'bias': bias, 'max_deviation': dev,
                        'spw_shape': {str(k): v for k, v in syspower.spw_shape(gains, a, b, band_map).items()}})
            txt = ', '.join(f"{k} {v['ratio']:.3f}" for k, v in bias.items())
            msg = (f"{ct} gains, {names.get(a, a)} ({a}) -> {names.get(b, b)} ({b}): expected flux factor of "
                   f"{names.get(b, b)} relative to {names.get(a, a)} if the {ct} gains were applied: {txt}")
            if dev > warn_frac:
                applied = ct == 'rq' and ctx.cfg.calibrate.do_rq_correction
                hint = (" (applied: do_rq_correction = true)" if applied else
                        " (not applied; [calibrate] do_rq_correction = true applies the rq gains)" if ct == 'rq' else
                        " (not applied; swpow includes the rq gains)")
                log.warning(msg + hint)
                ctx.warnings.append(msg + hint)
            else:
                log.info(msg)
        out[ct] = res
    ctx.syspower_diag = out
    path = os.path.join(calibration_dir, 'syspower_diagnostic.json')
    with open(path, 'w') as f:
        json.dump(out, f, indent=2)
    log.info(f"rq/swpow diagnostic written to {path}")
    return out
