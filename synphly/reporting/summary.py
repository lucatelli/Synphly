"""
Run report: ``<wd>/run_report.json`` (always) and ``<wd>/run_report.html`` and/or ``<wd>/run_report.md``
(``[report] format``: html (default) | markdown | both).

Written at the end of every run and, best effort, when a step fails. Built only from the run context
(no CASA access), so it can also be regenerated from a saved state::

    from synphly.context import Context
    from synphly.reporting.summary import write_report
    write_report(Context.load(cfg))

Contents: run metadata and log files, the field model (IDs, names, intents, roles, dropped IDs, target ->
phase calibrator), the reference antenna, the bootstrapped flux densities per iteration, field and spw with
the fitted values (from the fluxscale dicts in ``ctx.fluxes``), the flag fraction per field after every
recorded flagging step (``ctx.flag_fractions``), the calibration tables with their priors and solution counts
(``ctx.tables``), the warnings and the WARNING/ERROR log events per step (``ctx.events``), the per-step timings
and log spans, the images (``ctx.images``) and an index of every plot (synphly.reporting.plots_index).

The content is built once as neutral blocks (synphly.reporting.sections) and rendered to Markdown (to_markdown)
and HTML (synphly.reporting.html.to_html). ``synphly report CONFIG`` rewrites the report from the saved state.
"""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime

from ..context import jsonable
from . import sections as S

log = logging.getLogger(__name__)

JSON_NAME = 'run_report.json'
MD_NAME = 'run_report.md'
HTML_NAME = 'run_report.html'


def _rel(ctx, path):
    if not path:
        return ''
    try:
        return os.path.relpath(path, ctx.paths.working_directory)
    except ValueError:
        return path


def _field_section(ctx) -> dict:
    if not ctx.field_model:
        return {}
    from ..fields import FieldModel
    from ..steps.ms_info import phasecal_differs_by_band
    fm = FieldModel.from_dict(ctx.field_model)
    out = {'fields': [], 'roles': {}, 'dropped': list(fm.dropped), 'phasecal_for_target': dict(ctx.phasecal_for_target),
           'phasecal_for_target_band': (dict(ctx.phasecal_for_target_band)
                                        if phasecal_differs_by_band(ctx) else {}),
           'duplicates': {k: v for k, v in fm.duplicates().items()}, 'differs_from_v05': {}}
    for r in fm.records.values():
        out['fields'].append({'id': r.id, 'name': r.name, 'intents': sorted(r.real_intents) or list(r.intents),
                              'nscans': len(r.scans), 'nrows': r.nrows, 'roles': list(r.roles),
                              'notes': list(r.notes)})
    if fm._resolved:
        for role in ('flux', 'bandpass', 'phase', 'target', 'pointing', 'ignore'):
            out['roles'][role] = fm.ids(role)
        out['roles']['calibrators'] = fm.calibrator_ids()
        out['differs_from_v05'] = fm.compare_legacy()
    return out


def _flux_rows(fluxdict, names=None) -> list:
    """Rows {field, name, spw, flux_jy, err_jy, nsol} + per-field fit from a fluxscale result dict."""
    names = names or {}
    fields = []
    for key, val in (fluxdict or {}).items():
        if not (str(key).isdigit() and isinstance(val, dict)):
            continue
        spws = []
        for sk, sv in val.items():
            if str(sk).isdigit() and isinstance(sv, dict) and 'fluxd' in sv:
                fl = list(sv.get('fluxd', []))
                er = list(sv.get('fluxdErr', [])) if sv.get('fluxdErr') is not None else []
                ns = sv.get('numSol', [])
                ns = list(ns) if isinstance(ns, (list, tuple)) else [ns]
                if fl and fl[0] == -1:       # fluxscale marks spws without solutions with -1
                    continue
                spws.append({'spw': int(sk), 'flux_jy': fl[0] if fl else None,
                             'err_jy': er[0] if er else None, 'nsol': ns[0] if ns else None})
        fields.append({'field': str(key), 'name': val.get('fieldName', names.get(str(key), '')),
                       'spws': sorted(spws, key=lambda d: d['spw']),
                       'fit_flux_jy': val.get('fitFluxd'), 'fit_flux_err_jy': val.get('fitFluxdErr'),
                       'fit_ref_freq_hz': val.get('fitRefFreq'),
                       'spidx': list(val.get('spidx', [])) if val.get('spidx') is not None else [],
                       'spidxerr': list(val.get('spidxerr', [])) if val.get('spidxerr') is not None else []})
    return sorted(fields, key=lambda d: int(d['field']))


def _flux_section(ctx) -> dict:
    out = {}
    fluxes = jsonable(ctx.fluxes or {})
    for it, d in fluxes.items():
        if it == 'setjy_fluxcal':
            out['setjy_fluxcal'] = {'fields': _flux_rows(d)}
            continue
        if not isinstance(d, dict):
            continue
        # fluxboot fits the 'short' fluxscale result by default: show the per-spw fluxes that were fitted
        src = (d.get('fluxboot') or {}).get('source')
        fd = d.get('fluxscale_short') if src == 'short' and d.get('fluxscale_short') else d.get('fluxscale')
        out[str(it)] = {'fitorder': d.get('fitorder'), 'reference': d.get('reference'),
                        'transfer': d.get('transfer'), 'fields': _flux_rows(fd),
                        'fluxscale_source': 'short' if fd is d.get('fluxscale_short') else 'inf'}
        fb = d.get('fluxboot')
        if isinstance(fb, dict):
            out[str(it)]['fluxboot'] = {'source': fb.get('source'), 'fitorder': fb.get('fitorder'),
                                        'models': fb.get('models', {}), 'fits': fb.get('fits', {}),
                                        'alt_fits': fb.get('alt_fits', {}),
                                        'decorrelation': fb.get('decorrelation', {}),
                                        'band_mode': fb.get('band_mode', 'single')}
    return out


def _tables_section(ctx) -> list:
    rows = []
    for name, rec in (ctx.tables or {}).items():
        sol = rec.get('solutions') or {}
        rows.append({'name': name, 'type': rec.get('type'), 'step': rec.get('step'),
                     'iteration': rec.get('iteration'), 'fields': rec.get('fields'),
                     'priors': [os.path.basename(p.get('path', '')) for p in rec.get('priors', [])],
                     'gainfields': rec.get('gainfields', []), 'reused': rec.get('reused', False),
                     'hash_verified': rec.get('hash_verified', True),
                     'input_hash': (rec.get('input_hash') or '')[:12], 'created': rec.get('created'),
                     'solutions': sol,
                     'unflagged_fraction': (sum(c['unflagged'] for c in sol.values()) /
                                            max(1, sum(c['total'] for c in sol.values()))) if sol else None})
    return rows


def _plot_links(ctx) -> list:
    out = []
    plots = ctx.paths.plots
    if os.path.isdir(plots):
        out.append(_rel(ctx, plots))
        for d in sorted(os.listdir(plots)):
            p = os.path.join(plots, d)
            if os.path.isdir(p):
                out.append(_rel(ctx, p))
    if os.path.isdir(ctx.paths.fields):
        out.append(_rel(ctx, ctx.paths.fields))
    return out


def _spw_section(ctx) -> list:
    """Lines on the spws left out by [globals] science_spws (synphly.spwselect); [] when none."""
    d = getattr(ctx, 'spw_selection', None) or {}
    if not d.get('dropped'):
        return []
    from ..spwselect import SpwSelection
    sel = SpwSelection.from_dict(d)
    return ([f"spws left out of the calibrated MS (science_spws = {sel.mode}): " + '; '.join(sel.describe())] +
            [f"kept spws renumbered: {sel.renumbering()} (ids of the imported MS -> calibrated MS)"])


_BAND_ORDER = ('P', 'L', 'S', 'C', 'X', 'U', 'K', 'A', 'Q')


def _bands(ctx) -> list:
    """Receiver bands of the calibrated spws (from the saved field model), low to high frequency."""
    sb = (ctx.field_model or {}).get('spw_band') or {}
    bands = {b for b in sb.values() if b}
    if not bands:                       # older states: the bands of the fluxboot fits
        for d in (ctx.fluxes or {}).values():
            for f in ((d.get('fluxboot') or {}).get('fits') or {}).values() if isinstance(d, dict) else []:
                bands |= set((f.get('band_check') or {}) or (f.get('per_band') or {}))
    return sorted(bands, key=lambda b: _BAND_ORDER.index(b) if b in _BAND_ORDER else 99)


def _images_section(ctx) -> list:
    out = []
    for r in getattr(ctx, 'images', None) or []:
        r = dict(r)
        for k in ('ms', 'image', 'pb_image', 'residual', 'map'):
            r[k] = _rel(ctx, r.get(k, ''))
        out.append(r)
    return out


def _resolved_config(ctx) -> str:
    base = os.path.basename(ctx.log_file or '')
    if base.startswith('synphly_') and base.endswith('.log'):
        p = os.path.join(ctx.paths.logs, f"config_resolved_{base[len('synphly_'):-len('.log')]}.toml")
        if os.path.exists(p):
            return _rel(ctx, p)
    return ''


def _listobs(ctx) -> list:
    wd = ctx.paths.working_directory
    try:
        return sorted(_rel(ctx, os.path.join(wd, f)) for f in os.listdir(wd) if f.endswith('_listobs.txt'))
    except OSError:
        return []


def _plot_index(ctx) -> list:
    from .plots_index import index_plots
    try:
        return index_plots(ctx.paths.plots, ctx.paths.working_directory)
    except OSError:
        return []


def _steps_section(ctx) -> dict:
    steps = {}
    for k, v in (ctx.steps or {}).items():
        v = dict(v)
        if isinstance(v.get('log'), dict):
            v['log'] = dict(v['log'], file=_rel(ctx, v['log'].get('file', '')))
        steps[k] = v
    return steps


def build_report(ctx, status='finished', error=None) -> dict:
    from .. import __version__
    steps = _steps_section(ctx)
    warnings = list(dict.fromkeys(ctx.warnings or []))
    return jsonable({
        'synphly_version': __version__,
        'generated': datetime.now().isoformat(timespec='seconds'),
        'status': status,
        'error': error,
        'experiment': ctx.cfg.globals.experiment_name,
        'config': ctx.cfg.source_path,
        'working_directory': ctx.paths.working_directory,
        'vis': _rel(ctx, ctx.vis), 'vis_for_cal': _rel(ctx, ctx.vis_for_cal),
        'spws_left_out': _spw_section(ctx),
        'logs': {'synphly': _rel(ctx, ctx.log_file), 'casa': _rel(ctx, ctx.casa_log_file)},
        'fields': _field_section(ctx),
        'ref_antenna': ctx.ref_antenna,
        'fluxes': _flux_section(ctx),
        'syspower': dict(getattr(ctx, 'syspower_diag', None) or {}),
        'flag_cascade': list((getattr(ctx, 'flag_cascade', None) or {}).get('events', [])),
        'rfi_census': dict(getattr(ctx, 'rfi_census', None) or {}),
        'phase_transfer': dict(getattr(ctx, 'phase_transfer', None) or {}),
        'phase_path': dict(getattr(ctx, 'phase_path', None) or {}),
        'flag_fractions': dict(ctx.flag_fractions or {}),
        'tables': _tables_section(ctx),
        'apply_lists': dict(ctx.apply_lists or {}),
        'warnings': warnings,
        'steps': steps,
        'total_duration_s': sum(v.get('duration_s') or 0 for v in steps.values()),
        'plots': _plot_links(ctx),
        'bands': _bands(ctx),
        'events': list(getattr(ctx, 'events', None) or []),
        'events_dropped': int(getattr(ctx, 'events_dropped', 0) or 0),
        'images': _images_section(ctx),
        'plot_index': _plot_index(ctx),
        'config_resolved': _resolved_config(ctx),
        'fields_report': 'fields_report.txt' if os.path.exists(os.path.join(ctx.paths.working_directory,
                                                                            'fields_report.txt')) else '',
        'listobs': _listobs(ctx),
    })


# ----------------------------------------------------------------------------------------------------
# Markdown
# ----------------------------------------------------------------------------------------------------
def _table(header, rows) -> list:
    if not rows:
        return ['(none)', '']
    lines = ['| ' + ' | '.join(header) + ' |', '|' + '|'.join('---' for _ in header) + '|']
    for r in rows:
        lines.append('| ' + ' | '.join('' if c is None else str(c).replace('|', '/') for c in r) + ' |')
    return lines + ['']


_fmt = S.fmt
_MD_MAX_PLOT_LINKS = 12


def _slug(title: str) -> str:
    """GitHub-style heading anchor."""
    t = re.sub(r'[^\w\- ]', '', title.lower()).strip()
    return t.replace(' ', '-')


def _md_plots(rep, block) -> list:
    entries = S.match_plots(rep, block['section'], block.get('match'))
    if not entries:
        return []
    out = ['Plots:', '']
    for e in entries[:_MD_MAX_PLOT_LINKS]:
        link = e['path'] or e['pdf']
        out.append(f"- [{e['caption']}]({link})" + (f" ([pdf]({e['pdf']}))" if e['path'] and e['pdf'] else ''))
    if len(entries) > _MD_MAX_PLOT_LINKS:
        dirs = sorted({os.path.dirname(e['path'] or e['pdf']) for e in entries[_MD_MAX_PLOT_LINKS:]})
        out.append(f"- ... and {len(entries) - _MD_MAX_PLOT_LINKS} more in " +
                   ', '.join(f"[{d}]({d})" for d in dirs))
    return out + ['']


def _md_blocks(rep, blocks) -> list:
    L = []
    for b in blocks:
        t = b['t']
        if t == 'h':
            L += [f"### {b['text']}", '']
        elif t == 'p':
            L += [b['text'], '']
        elif t == 'table':
            L += _table(b['head'], b['rows'])
        elif t == 'list':
            L += [f"- {x}" for x in b['items']] + ['']
        elif t == 'plots':
            L += _md_plots(rep, b)
    return L


def _md_summary(rep) -> list:
    roles = [(r, S.role_names(rep, r)) for r in ('flux', 'bandpass', 'phase', 'target')]
    L = ['## Summary', '']
    if any(n for _, n in roles):
        L.append('- fields: ' + '; '.join(f"{r} {', '.join(n)}" for r, n in roles if n))
    if rep.get('bands'):
        L.append(f"- receiver bands: {', '.join(rep['bands'])}")
    for c in S.calibrator_fluxes(rep):
        L.append(f"- {c['name']}: {_fmt(c['S0'], '{:.4g}')} +/- {_fmt(c['err'], '{:.2g}')} Jy at "
                 f"{_fmt(c['ref_ghz'], '{:.3f}')} GHz, alpha {_fmt(c['alpha'], '{:+.3f}')} ({c['source']})")
    ff = S.final_flags(rep)
    if ff:
        L.append('- targets flagged after the last step: ' + ', '.join(f"{n} {100 * v:.1f} %" for n, v in ff))
    L.append(f"- warnings: {len(rep.get('warnings') or [])}; log warnings/errors: {len(rep.get('events') or [])}"
             + (f"; images: {len(rep['images'])}" if rep.get('images') else ''))
    return L + ['']


def to_markdown(rep: dict) -> str:
    L = [f"# Synphly run report: {rep['experiment']}", '',
         f"- status: **{rep['status']}**" + (f" ({rep['error']})" if rep.get('error') else ''),
         f"- synphly {rep['synphly_version']}, generated {rep['generated']}",
         f"- config: `{rep.get('config')}`", f"- working directory: `{rep['working_directory']}`",
         f"- calibrated MS: `{rep['vis_for_cal']}`",
         *[f"- {t}" for t in rep.get('spws_left_out') or []],
         f"- logs: [{rep['logs']['synphly']}]({rep['logs']['synphly']}), "
         f"[{rep['logs']['casa']}]({rep['logs']['casa']})",
         f"- reference antenna: {rep['ref_antenna'] or '-'}", '']
    L += _md_summary(rep)
    secs = S.sections(rep)
    # warnings right after the summary
    secs = [s for s in secs if s['id'] == 'warnings'] + [s for s in secs if s['id'] != 'warnings']
    L += ['## Contents', ''] + [f"- [{s['title']}](#{_slug(s['title'])})" for s in secs] + \
         ['- [Plots](#plots)', '']
    for sec in secs:
        L += [f"## {sec['title']}", '']
        L += _md_blocks(rep, sec['blocks'])
    L += ['## Plots', '']
    L += [f"- [{p}]({p})" for p in rep.get('plots', [])] or ['(none)']
    L.append('')
    return '\n'.join(L)


def write_report(ctx, status='finished', error=None, fmt=None, quiet=False) -> dict:
    """Write run_report.json and, per ``fmt`` (default [report] format), run_report.html and/or run_report.md in
    the working directory. Returns {'json': path, 'html': path, 'markdown': path} of the files written."""
    rcfg = getattr(ctx.cfg, 'report', None)
    fmt = fmt or (rcfg.format if rcfg else 'html')
    rep = build_report(ctx, status=status, error=error)
    wd = ctx.paths.working_directory
    out = {'json': os.path.join(wd, JSON_NAME)}
    with open(out['json'], 'w') as f:
        json.dump(rep, f, indent=1, default=str)
    if fmt in ('markdown', 'both'):
        out['markdown'] = os.path.join(wd, MD_NAME)
        with open(out['markdown'], 'w') as f:
            f.write(to_markdown(rep))
    if fmt in ('html', 'both'):
        from .html import to_html
        from .plots_index import make_thumbnails
        if rcfg is None or rcfg.thumbnails:
            make_thumbnails(rep['plot_index'], wd)
        out['html'] = os.path.join(wd, HTML_NAME)
        tmp = out['html'] + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(to_html(rep, wd))
        os.replace(tmp, out['html'])
    if not quiet:
        main = out.get('html') or out.get('markdown') or out['json']
        log.info(f"Run report: {main}" + (f"  (file://{os.path.abspath(main)})" if main.endswith('.html') else ''))
    return out
