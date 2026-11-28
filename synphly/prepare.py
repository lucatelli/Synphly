"""
Starting a new dataset: ``synphly init`` and ``synphly prepare``.

The v0.5 workflow for a new observation was: run only the import (``load_data``, ``run_only_ms_info``), read
the listobs, then fill in the config. v0.6 keeps that workflow with two commands:

    synphly init NAME --wd DIR [--asdm PATH] [--band B]   write a starter config (only the keys you must set)
    synphly prepare CFG                                    import the SDM (if needed), Hanning (if enabled), write
                                                           the listobs, and print the field table, the roles that
                                                           would be used and a ready-to-paste [sources] block

``prepare`` modifies nothing except creating the MS (importasdm) and the listobs file; it never flags or
calibrates. It still prints the field table when the roles cannot be resolved (e.g. early EVLA data with wrong
intents): that is exactly when you need to look.
"""
from __future__ import annotations

import logging
import os


log = logging.getLogger(__name__)

# VLA bands by mean observing frequency (GHz); letters as used by the flux-model names (U = Ku, A = Ka)
_BANDS = ((1, 2, 'L'), (2, 4, 'S'), (4, 8, 'C'), (8, 12, 'X'), (12, 18, 'U'), (18, 26.5, 'K'),
          (26.5, 40, 'A'), (40, 50, 'Q'))

REPORT_FILENAME = 'fields_report.txt'


def guess_band(freq_hz: float) -> str:
    ghz = freq_hz / 1e9
    for lo, hi, b in _BANDS:
        if lo <= ghz <= hi:
            return b
    return ''


# ------------------------------------------------------------------------------------------------------------
# synphly init
# ------------------------------------------------------------------------------------------------------------
_INIT_HEADER = '''\
# Synphly config for {name}
# Made by `synphly init`. The keys you normally need, and the defaults most often changed, are written here with
# their default values; every other key takes the default of configs/template.toml (all keys, with explanations:
# docs/config_reference.md). To change one of those, copy it from the template into this file, under the same
# [section].
#
# Next steps:
#   1. synphly prepare {cfg}        import the data, write the listobs, show the fields and suggested roles
#   2. edit [sources] below if needed (prepare prints a ready-to-paste block)
#   3. synphly run {cfg} --dry-run  check the steps and the field roles (read-only)
#   4. synphly run {cfg}
'''

_INIT_SOURCES = '''\
[sources]
# Comma-separated field NAMES or IDs. Leave empty to take them from the scan intents.
# `synphly prepare` shows what the intents give and which IDs are dropped (pointing scans, setup scans, ...).
flux_calibrator = ""
bandpass_calibrator = ""
phase_calibrator = ""
target = ""
# fluxscale field IDs; empty = flux calibrator (reference) and all calibrators (transfer)
transfer = ""
reference = ""
# Optional, if a target must use a specific phase calibrator (default: the closest in time):
# phasecal_for_target = { "TARGET_NAME" = "PHASECAL_NAME" }
'''

# The defaults written explicitly by `synphly init`: (section, [(key, one-line comment)]). The values come from the
# config dataclasses (= configs/template.toml), so they cannot drift; the full explanations are in the template.
# [globals] and [calibrate] also get the init-specific keys first (paths, Hanning, band).
INIT_KEYS = (
    ('globals', [
        ('hanning_mode', 'Hanning smoothing: auto (L and S band) | on | off'),
        ('science_spws', 'auto: leave out spws only in setup scans | all | e.g. "2~65" (ids of the imported MS)'),
    ]),
    ('flagging', [
        ('manual_file', 'file of flagdata commands applied before calibration; empty = none'),
        ('edge_channel_flag_frac_cals', 'fraction of channels flagged at each spw edge, calibrators'),
        ('edge_channel_flag_frac_science', 'same for the targets'),
        ('quack_interval_beg', 'seconds flagged at the start of every scan'),
        ('quack_interval_endb', 'seconds flagged at the end of every scan'),
        ('rfi_census', 'RFI census before calibration: report (no flags) | apply | off'),
        ('cals_flag_mode_strategy', 'autoflag of the calibrated calibrators: rflag | tfcrop | none'),
        ('science_flag_mode_strategy', 'autoflag of the calibrated targets: rflag | tfcrop | none'),
        ('do_clip_data', 'clip the calibrators outside [clipmin, clipmax] Jy after pass 1'),
        ('clipmin', ''),
        ('clipmax', 'Jy; RAISE it if a calibrator is brighter than this'),
    ]),
    ('average', [
        ('do_average', 'average after flagging (into <ms>.avg.ms; reused if it exists)'),
        ('time_avg', ''),
        ('timebin_avg', 'time bin; keep it short in the A/B configurations (time smearing)'),
        ('channel_avg', ''),
        ('chan_out_avg', 'OUTPUT channels per spw (not the averaging factor)'),
    ]),
    ('calibrate', [
        ('do_rq_correction', 'requantizer gains; off on purpose (problems on many datasets)'),
        ('refant', '"None" = automatic; or a list such as "ea12,ea13,ea02"'),
        ('minsnr', 'minimum SNR of the gain solutions on the calibrators'),
        ('all_solint_short_p', 'short phase solint on the calibrators (CASA solint)'),
        ('all_solint_short_ap', 'short amplitude+phase solint on the calibrators'),
        ('do_run_statwt', 'statwt on the calibrated data'),
        ('do_split', 'split every calibrated field into <wd>/fields/<name>/'),
        ('split_per_band', 'several receiver bands: one split per field and band'),
    ]),
    ('fluxscale', [
        ('spectrum_mode', 'fluxboot: smooth spectrum fit | fluxscale_table: per-spw table (v0.5)'),
        ('fluxboot_band_mode', 'several receiver bands: joint (one spectrum) | per_band'),
        ('fluxboot_band_tolerance', 'joint: a band off the joint model by more than this gets its own model'),
        ('fluxboot_max_order', 'highest order of the log S - log nu polynomial'),
        ('fluxboot_opacity_term', 'auto: fit out the residual opacity (K/Ka/Q) | off'),
    ]),
    ('imaging', [
        ('do_imaging', 'image the split targets + radio maps (needs WSClean)'),
        ('imager', 'wsclean | tclean'),
        ('wsclean_sif', 'WSClean container; empty: native wsclean, ~/.synphly/containers, else downloaded'),
        ('niter', 'maximum clean iterations'),
        ('nsigma_automask', 'WSClean -auto-mask (sigma)'),
        ('nsigma_autothreshold', 'WSClean -auto-threshold (sigma)'),
        ('multiscale', 'multiscale clean'),
        ('robust', 'Briggs robust'),
        ('nchan_out', 'MFS sub-bands (-channels-out)'),
        ('fov_pb_factor', 'field of view in primary-beam FWHMs'),
        ('pix_per_beam', 'pixels per synthesized beam (cell = beam / this)'),
        ('apply_primary_beam', 'primary-beam correction (-apply-primary-beam)'),
    ]),
    ('report', [
        ('format', 'run report: html | markdown | both'),
    ]),
)

_COMMENT_COL = 40


def _init_line(key, value, comment='') -> str:
    line = f'{key} = {value}'
    if not comment:
        return line
    return f'{line:<{_COMMENT_COL - 2}}  # {comment}'


def init_text(name, wd, asdm, band='', cfg='CFG', hanning='auto') -> str:
    """The text of a config written by ``synphly init``."""
    from .config import Config, _toml_value
    defaults = Config()
    head = {
        'globals': [_init_line('experiment_name', _toml_value(name), 'the MS is <working_directory>/<experiment_name>.ms'),
                    _init_line('working_directory', _toml_value(wd)),
                    _init_line('asdm_file', _toml_value(asdm), 'used only if the MS does not exist yet')],
        'calibrate': [_init_line('band', _toml_value(band),
                                 'L S C X U(=Ku) K A(=Ka) Q; empty = per spw, from the spw name or frequency')],
    }
    override = {('globals', 'hanning_mode'): hanning}
    out = [_INIT_HEADER.format(name=name, cfg=cfg)]
    for section, keys in INIT_KEYS:
        if section == 'flagging':
            out.append(_INIT_SOURCES)
        lines = [f'[{section}]'] + head.get(section, [])
        sec = getattr(defaults, section)
        for key, comment in keys:
            value = override.get((section, key), getattr(sec, key))
            lines.append(_init_line(key, _toml_value(value), comment))
        out.append('\n'.join(lines) + '\n')
    return '\n'.join(out)


def init_config(name: str, working_directory: str, asdm_file: str = '', band: str = '', hanning: bool = False,
                output: str = '', force: bool = False) -> str:
    """Write a starter config for a new dataset. Returns the path written."""
    name = os.path.basename(name.rstrip('/'))
    if name.endswith('.ms'):
        name = name[:-3]
    if not name:
        raise ValueError('The experiment name is empty.')
    wd = os.path.abspath(working_directory).rstrip('/') + '/'
    asdm = os.path.abspath(asdm_file) if asdm_file else wd + name
    if not output:
        output = os.path.join('configs', 'datasets', name + '.toml') if os.path.isdir(
            os.path.join('configs', 'datasets')) else name + '.toml'
    if os.path.exists(output) and not force:
        raise FileExistsError(f"{output} exists; use --force to overwrite it.")
    os.makedirs(os.path.dirname(os.path.abspath(output)), exist_ok=True)
    text = init_text(name, wd, asdm, band=band, cfg=output, hanning='on' if hanning else 'auto')
    with open(output, 'w') as f:
        f.write(text)
    # the file must load and validate (catches a bad band letter, ...)
    from .config import load_config
    load_config(output)
    vis = wd + name + '.ms'
    if not os.path.exists(vis) and not os.path.exists(asdm):
        from .steps.import_data import missing_ms_message
        log.warning(missing_ms_message(vis, asdm) + f"\nFix experiment_name or asdm_file in {output} "
                    f"(or re-run init with --force) before `synphly prepare`.")
    return output


# ------------------------------------------------------------------------------------------------------------
# synphly prepare
# ------------------------------------------------------------------------------------------------------------
def _toml_value(fm, role) -> str:
    """Field selection for a [sources] key: names when they are unambiguous, IDs otherwise."""
    dup = fm.duplicates()
    out = []
    for fid in fm.ids(role):
        name = fm.records[fid].name
        out.append(str(fid) if name in dup else name)
    return ','.join(out)


def prepare_text(fm, vis: str, listobs: str, cfg_path: str = '', error: str = '', bands=None,
                 spw_sel=None, spw_sel_applied: bool = True, raw_listobs: str = '') -> str:
    """The text printed (and written to <wd>/fields_report.txt) by ``synphly prepare``.
    bands: {band: [spws]} of the MS (synphly.bands); with several receivers the suggested band is empty.
    spw_sel: synphly.spwselect.SpwSelection of the imported MS; spw_sel_applied: False when ``vis`` does not have it
    yet (synphly info before prepare/run); raw_listobs: listobs of the imported MS when ``vis`` is another MS."""
    from .spwselect import report_lines
    cfg_path = cfg_path or 'CFG'
    lines = ['=' * 100, 'Synphly prepare', '=' * 100,
             f'MS:      {vis}', f'listobs: {listobs}   <- scans, intents, spws: read this first']
    if raw_listobs and raw_listobs != listobs:
        lines.append(f'         {raw_listobs}   <- the imported MS (every scan and spw)'
                     + ('' if os.path.exists(raw_listobs) else '; made by `synphly prepare` / `run`'))
    lines += [''] + report_lines(spw_sel, vis, spw_sel_applied) + ['Fields (one row per FIELD_ID):', fm.report(), '']
    dup = fm.duplicates()
    if dup:
        lines.append('Duplicated field names (a NAME in the config selects all of these IDs; use IDs to pick one):')
        for name, ids in dup.items():
            lines.append(f'  {name}: IDs {", ".join(str(i) for i in ids)}')
        lines.append('')
    if fm.dropped:
        lines.append('IDs left out of the roles:')
        for d in fm.dropped:
            lines.append(f"  {d['id']} {d['name']} ({d['role']}): {d['reason']}")
        lines.append('')
    band = guess_band(fm.freq_mean_hz) if fm.freq_mean_hz else ''
    if fm.nspw:
        fbw = fm.fractional_bandwidth()
        if bands and len(bands) > 1:
            lines.append('Receiver bands: ' + ', '.join(f'{b} (spws {min(s)}-{max(s)})' for b, s in bands.items())
                         + f'; fractional bandwidth {fbw:.3f}. Calibrated per band in one run (band = "").')
            band = ''
        else:
            lines.append(f'Band: {band or "?"} (mean {fm.freq_mean_hz / 1e9:.3f} GHz); fractional bandwidth '
                         f'{fbw:.3f} -> fluxscale fitorder={"1" if fbw >= 0.05 else "0"} (auto)')
        lines.append('')

    if error:
        lines += ['ROLES COULD NOT BE RESOLVED:', f'  {error}', '',
                  'Set them explicitly in [sources] (names or field IDs from the table above), then run',
                  f'  synphly prepare {cfg_path}   again.']
        return '\n'.join(lines)

    missing = [r for r in ('flux', 'bandpass', 'phase', 'target') if not fm.ids(r)]
    if missing:
        lines += [f'WARNING: no field for role(s) {", ".join(missing)} (no matching intent). Set them in [sources].',
                  '']
    pmap = fm.phasecal_for_target()
    bmap = fm.phasecal_for_target_band()
    for msg in fm.phasecal_warnings:
        lines.append(f'WARNING: {msg}')
    if any(set(m.values()) != {pmap.get(t)} for t, m in bmap.items()):
        lines += ['Band switching: some targets use another phase calibrator in some receiver bands; the target '
                  'calibration is applied per band group:']
        lines += [f'  {fm.records[t].name} ({t}): ' + ', '.join(f'{b} -> {fm.records[c].name} ({c})'
                                                            for b, c in m.items()) for t, m in bmap.items()]
        lines.append('')
    lines += ['Suggested [sources] block (what the run will use; paste it into the config to make it explicit):',
              '', '[sources]']
    for key, role in (('flux_calibrator', 'flux'), ('bandpass_calibrator', 'bandpass'),
                      ('phase_calibrator', 'phase'), ('target', 'target')):
        lines.append(f'{key} = "{_toml_value(fm, role)}"')
    lines.append(f'transfer = "{",".join(str(i) for i in fm.fluxscale_transfer())}"')
    lines.append(f'reference = "{",".join(str(i) for i in fm.fluxscale_reference())}"')
    if any(set(m.values()) != {pmap.get(t)} for t, m in bmap.items()):
        # band switching: another phase calibrator in some receiver band
        def _value(t):
            m = bmap[t]
            if len(set(m.values())) == 1:
                return f'"{_phasecal_label(fm, next(iter(m.values())), dup)}"'
            return '{ ' + ', '.join(f'{b} = "{_phasecal_label(fm, c, dup)}"' for b, c in m.items()) + ' }'
        items = ', '.join(f'"{fm.records[t].name}" = {_value(t)}' for t in bmap)
        lines.append(f'phasecal_for_target = {{ {items} }}')
    elif len(set(pmap.values())) > 1 or dup:
        items = ', '.join(f'"{fm.records[t].name}" = "{_phasecal_label(fm, c, dup)}"' for t, c in pmap.items())
        lines.append(f'phasecal_for_target = {{ {items} }}')
    else:
        lines.append('# phasecal_for_target: not needed (' +
                     ', '.join(f'{fm.records[t].name} -> {fm.records[c].name}' for t, c in pmap.items()) + ')')
    if band:
        lines += ['', '[calibrate]', f'band = "{band}"']
    elif bands and len(bands) > 1:
        lines += ['', '[calibrate]', 'band = ""                      # several receivers: per band']
    lines += ['', 'Next:', f'  1. check the listobs and the table above; edit [sources] in {cfg_path} if needed',
              f'  2. synphly run {cfg_path} --dry-run', f'  3. synphly run {cfg_path}']
    return '\n'.join(lines)


def _bands_or_none(vis):
    try:
        from .bands import bands_of_ms
        return bands_of_ms(vis)
    except Exception:
        return None


def _phasecal_label(fm, cid, dup) -> str:
    name = fm.records[cid].name
    return str(cid) if name in dup else name


def prepare(cfg):
    """Import (if needed) and inspect a dataset; returns (ctx, text). Writes <wd>/fields_report.txt."""
    from .context import Context
    from .fields import FieldModel, FieldModelError
    from .logs import absolutize_config_paths, run_directory, setup_logging
    from .pipeline import _load_data, _set_working_dir, _step

    absolutize_config_paths(cfg)
    ctx = Context.new(cfg)
    with run_directory(ctx.paths.logs):
        setup_logging(ctx)
        _step(ctx, 'set_working_dir', _set_working_dir, ctx)
        if cfg.globals.load_data:
            _step(ctx, 'load_data', _load_data, ctx)
        vis = ctx.vis_for_cal or ctx.vis
        if not os.path.exists(vis):
            raise FileNotFoundError(f"Measurement set {vis} not found (load_data is off and the MS does not exist).")
        fm = FieldModel.from_ms(vis)
        error = ''
        try:
            fm.resolve_roles(cfg.sources)
        except FieldModelError as e:
            error = str(e)
        from .spwselect import SpwSelection
        sel = SpwSelection.from_dict(ctx.spw_selection) if ctx.spw_selection else None
        text = prepare_text(fm, vis, vis.replace('.ms', '_listobs.txt'), cfg.source_path or '', error,
                            bands=_bands_or_none(vis), spw_sel=sel,
                            raw_listobs=ctx.vis.replace('.ms', '_listobs.txt'))
        out = os.path.join(ctx.paths.working_directory, REPORT_FILENAME)
        with open(out, 'w') as f:
            f.write(text + '\n')
    return ctx, text + f'\n\n(written to {out})'


def inspect(cfg):
    """Read-only twin of ``prepare`` (``synphly info``): the same text for an MS that already exists; imports
    nothing and writes nothing (CASA's own casa-*.log goes to a temporary directory)."""
    import tempfile
    from .context import Context
    from .fields import FieldModel, FieldModelError
    from .logs import absolutize_config_paths, run_directory

    from .steps.import_data import existing_cal_ms
    absolutize_config_paths(cfg)
    ctx = Context.new(cfg)
    vis = existing_cal_ms(cfg, ctx.vis)
    if not os.path.exists(vis):
        raise FileNotFoundError(f"Measurement set {vis} not found. To import it from the SDM, run "
                                f"`synphly prepare {cfg.source_path or 'CFG'}`.")
    with run_directory(tempfile.mkdtemp(prefix='synphly_info_')):
        fm = FieldModel.from_ms(vis)
        sel, applied = _spw_selection_or_none(cfg, ctx.vis, vis)
    error = ''
    try:
        fm.resolve_roles(cfg.sources)
    except FieldModelError as e:
        error = str(e)
    return prepare_text(fm, vis, vis.replace('.ms', '_listobs.txt'), cfg.source_path or '', error,
                        bands=_bands_or_none(vis), spw_sel=sel, spw_sel_applied=applied,
                        raw_listobs=ctx.vis.replace('.ms', '_listobs.txt'))


def _spw_selection_or_none(cfg, raw_vis, vis):
    """(SpwSelection of the imported MS, whether ``vis`` already has it) for synphly info; (None, True) when the
    imported MS is not there or cannot be read."""
    if not os.path.exists(raw_vis):
        return None, True
    try:
        from .steps.import_data import select_science_spws
        sel = select_science_spws(cfg, raw_vis)
    except Exception as e:
        log.warning(f"Could not work out the science spws of {raw_vis}: {e}")
        return None, True
    return sel, (not sel.dropped) or os.path.basename(vis).startswith(os.path.basename(raw_vis)[:-3] + '_sci')
