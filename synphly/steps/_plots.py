"""
Optional plotting calls made by the steps.

Every function here respects the ``[plotting]`` switches, imports ``synphly.plotting`` lazily, and never
raises: a failed plot logs a warning and the pipeline continues.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)


def _backend(ctx) -> str:
    return getattr(ctx.cfg.plotting, 'plot_backend', 'python')


def _enabled(ctx, switch: str = '') -> bool:
    if _backend(ctx) == 'none':
        return False
    if switch:
        return bool(getattr(ctx.cfg.plotting, switch, True))
    return True


def caltable(ctx, table, table_type, xaxis='time', yaxis='phase', fields='', stage='calibration'):
    """Replacement of the v0.5 ``calibration_table_plot`` call sites (same table_type/xaxis/yaxis)."""
    if not _enabled(ctx, 'plot_caltables'):
        return
    try:
        from ..plotting.caltables import calibration_table_plot
        calibration_table_plot(table, ctx.paths.plots, stage=stage, table_type=table_type,
                               xaxis=xaxis, yaxis=yaxis, fields=fields,
                               minsnr=ctx.cfg.calibrate.minsnr, backend=_backend(ctx))
    except Exception as e:
        log.warning(f" --==>> Could not plot table {table} ({xaxis} vs {yaxis}): {e}")


def snr(ctx, caltable_path, cut_off=3.0):
    if not _enabled(ctx, 'plot_caltables'):
        return
    try:
        from ..plotting.caltables import make_plot_snr
        make_plot_snr(caltable_path, cut_off=cut_off)
    except Exception as e:
        log.warning(f" --==>> Error plotting SNR for table {caltable_path}: {e}")


def plot_fields(ctx, ids):
    """
    FIELDS labels for ``make_plots_stages_py`` from a list of field ID strings.

    The plotting module uses the label both as the field selection and in the file name
    (``..._field_{label}_{kind}.jpg``). v0.5 passed field NAMES, so the label is the field name whenever
    that is safe: the plotting resolver matches a name exactly first, so a name that belongs to a single
    field ID selects exactly that ID. A name shared by several IDs (e.g. a dropped pointing/system-config
    duplicate) would re-select the dropped IDs; for those the ID string is passed instead (file name
    ``field_<ID>``) so that the plot shows only the field that was calibrated.
    """
    from .ms_info import field_model
    try:
        fm = field_model(ctx)
    except RuntimeError:
        return [str(i) for i in ids]
    dup = fm.duplicates()
    out = []
    for i in ids:
        name = fm.records[int(i)].name
        out.append(str(i) if name in dup else name)
    return out


def visibilities(ctx, vis, stage, kind, FIELDS, extra_plot=True):
    if not _enabled(ctx, 'plot_visibilities'):
        return
    try:
        from ..plotting.visibilities import make_plots_stages_py
        make_plots_stages_py(vis=vis, stage=stage, kind=kind, FIELDS=FIELDS,
                             working_directory=ctx.paths.working_directory,
                             extra_plot=extra_plot, mem_fraction=ctx.cfg.plotting.mem_fraction)
    except Exception as e:
        log.warning(f" --==>> Visibility plots '{kind}' failed: {e}")


def flag_stats(ctx):
    if not _enabled(ctx, 'plot_flag_stats'):
        return
    try:
        from ..plotting.flags import plot_flag_stats
        plot_flag_stats(ctx.flag_data_steps, ctx.paths.plots)
    except Exception as e:
        log.warning(f" --==>> Flag statistics plot failed: {e}")


def setjy_model(ctx, freqs_ghz, fluxes_jy, source_name, outfile):
    if not _enabled(ctx):
        return
    try:
        from ..plotting.fluxes import plot_setjy_model
        log.info("Plotting the fluxes against frequency.")
        plot_setjy_model(freqs_ghz, fluxes_jy, source_name, outfile)
    except Exception as e:
        log.warning(f"Flux plot not generated due to: {e}")


def bootstrap_fluxes(ctx, fluxdict, field_names_by_id, outfile, spw_freqs_hz=None):
    if not _enabled(ctx):
        return
    try:
        from ..plotting.fluxes import plot_bootstrap_fluxes
        log.info("Plotting the bootstrap fluxes against frequency.")
        if spw_freqs_hz is None:
            plot_bootstrap_fluxes(fluxdict, field_names_by_id, outfile)
        else:
            plot_bootstrap_fluxes(fluxdict, field_names_by_id, outfile, spw_freqs_hz=spw_freqs_hz)
    except Exception as e:
        log.warning(f"Flux plot not generated due to: {e}")


def fluxboot_fit(ctx, fit, outfile, **kwargs):
    """Fluxboot spectral fit of one field (see plotting.fluxes.plot_fluxboot_fit)."""
    if not _enabled(ctx):
        return
    try:
        from ..plotting.fluxes import plot_fluxboot_fit
        plot_fluxboot_fit(fit, outfile, **kwargs)
    except Exception as e:
        log.warning(f"Fluxboot fit plot not generated due to: {e}")


def bootstrap_breakdown(ctx, table, vis, i, models=None):
    """Per-antenna / per-scan breakdown of the per-spw bootstrap of each phase calibrator (diagnostic, read-only).
    ``table``: the amplitude table fluxscale used (allcal_ap_short); ``models``: fluxboot setjy models by field ID."""
    if not _enabled(ctx, 'plot_bootstrap_breakdown'):
        return
    try:
        import os
        import numpy as np
        from ..calib.spectral import vla_baseband_of_spw
        from ..casa import open_msmd, open_table
        from ..plotting.bootstrap_breakdown import compute_breakdown, plot_bootstrap_breakdown
        from .ms_info import field_model
        from .setjy_fluxcal import spw_mean_freqs
        fm = field_model(ctx)
        ref = fm.ids('flux')
        if not ref:
            return
        with open_table(table) as tb:
            cols = {c: tb.getcol(c) for c in ('FIELD_ID', 'ANTENNA1', 'SPECTRAL_WINDOW_ID', 'SCAN_NUMBER', 'TIME',
                                              'CPARAM', 'FLAG')}
        with open_msmd(vis) as msmd:
            bb = vla_baseband_of_spw(list(msmd.namesforspws()))
            antnames = list(msmd.antennanames())
        freqs = np.asarray(spw_mean_freqs(vis), dtype=float)
        for fid in fm.ids('phase'):
            if fid in ref:
                continue
            bd = compute_breakdown(cols['FIELD_ID'], cols['ANTENNA1'], cols['SPECTRAL_WINDOW_ID'],
                                   cols['SCAN_NUMBER'], cols['TIME'], cols['CPARAM'], cols['FLAG'],
                                   ref[0], fid, freqs, bb)
            if not bd['spws'].size:
                continue
            model = None
            m = (models or {}).get(str(fid))
            if m:
                from .fluxboot import model_function
                model = model_function(m, freqs)
            name = fm.records[fid].name
            safe = str(name).replace('+', 'p').replace('=', '_').replace(' ', '_').replace('/', '_')
            plot_bootstrap_breakdown(
                bd, os.path.join(ctx.paths.plots, f'{i}_bootstrap_breakdown_{safe}_{fid}.pdf'),
                title=f'{name} ({fid}), iteration {i}: per-spw bootstrap per antenna and per scan '
                      f'(from {os.path.basename(table)})', model=model, antenna_names=antnames)
    except Exception as e:
        log.warning(f"Bootstrap breakdown plot not generated due to: {e}")


def phase_transfer(ctx, summary, outfile, title=''):
    """Phase-transfer diagnostic figure (see plotting.bootstrap_breakdown.plot_phase_transfer)."""
    if not _enabled(ctx):
        return
    try:
        from ..plotting.bootstrap_breakdown import plot_phase_transfer
        plot_phase_transfer(summary, outfile, title=title)
    except Exception as e:
        log.warning(f"Phase-transfer plot not generated due to: {e}")


def plotants(ctx, vis, logpos, figfile):
    """casatasks.plotants (antenna layout), as called in v0.5 pre_flagging."""
    if not _enabled(ctx):
        return
    try:
        from ..casa import plotants as _plotants
        _plotants(vis=vis, logpos=logpos, figfile=figfile)
    except Exception as e:
        log.warning(f" --==>> plotants failed: {e}")
