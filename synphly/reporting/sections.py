"""
Content of the run report as neutral blocks, rendered by both the Markdown (summary.to_markdown) and the HTML
(html.to_html) writers, so that every table is built once.

A section is ``{'id', 'title', 'blocks'}``; a block is a dict with a type ``t``:
  {'t': 'h', 'text'}                         sub-heading (level 3)
  {'t': 'p', 'text'}                         paragraph (inline Markdown: `code`, **bold**, *italic*, [a](b))
  {'t': 'table', 'head', 'rows', 'kind'}     table; cells are plain values ('' for None); ``kind`` lets the HTML
                                             writer decorate it (heat map, chips, bars)
  {'t': 'list', 'items'}                     bullet list (inline Markdown)
  {'t': 'plots', 'section', 'match'}         the plots of a report section (plots_index), optional tag filter
"""
from __future__ import annotations


def fmt(v, f='{:.4f}'):
    try:
        return f.format(v)
    except (TypeError, ValueError):
        return '' if v is None else str(v)


def _h(text):
    return {'t': 'h', 'text': text}


def _p(text):
    return {'t': 'p', 'text': text}


def _table(head, rows, kind=''):
    return {'t': 'table', 'head': list(head), 'rows': [list(r) for r in rows], 'kind': kind}


def _plots(section, **match):
    return {'t': 'plots', 'section': section, 'match': match}


# ----------------------------------------------------------------------------------------------------
# summary numbers (overview cards, Markdown summary)
# ----------------------------------------------------------------------------------------------------
def field_names(rep) -> dict:
    return {str(f['id']): f['name'] for f in (rep.get('fields') or {}).get('fields', [])}


def role_names(rep, role) -> list:
    names = field_names(rep)
    return [names.get(str(i), str(i)) for i in ((rep.get('fields') or {}).get('roles') or {}).get(role, [])]


def last_pass(rep):
    its = [k for k in (rep.get('fluxes') or {}) if k != 'setjy_fluxcal']
    return sorted(its)[-1] if its else None


def calibrator_fluxes(rep) -> list:
    """[{name, S0, err, ref_ghz, alpha, source}] of the bootstrapped calibrators of the last pass."""
    it = last_pass(rep)
    if it is None:
        return []
    d = rep['fluxes'][it]
    out = []
    fits = ((d.get('fluxboot') or {}).get('fits') or {})
    if fits:
        for fid, f in sorted(fits.items(), key=lambda kv: int(kv[0])):
            sp = f.get('spidx') or []
            out.append({'name': f.get('field_name', fid), 'S0': f.get('S0'), 'err': f.get('S0_err'),
                        'ref_ghz': (f.get('reffreq_hz') or 0) / 1e9 or None,
                        'alpha': sp[1] if len(sp) > 1 else None, 'source': f'fluxboot, pass {it}'})
        return out
    for f in d.get('fields', []):
        sp = f.get('spidx') or []
        out.append({'name': f['name'], 'S0': f.get('fit_flux_jy'), 'err': f.get('fit_flux_err_jy'),
                    'ref_ghz': (f.get('fit_ref_freq_hz') or 0) / 1e9 or None,
                    'alpha': sp[1] if len(sp) > 1 else None, 'source': f'fluxscale, pass {it}'})
    return out


def final_flags(rep, role='target') -> list:
    """[(field name, flag fraction)] of the fields of ``role`` after the last recorded flagging step."""
    ff = rep.get('flag_fractions') or {}
    if not ff:
        return []
    last = ff[list(ff)[-1]]
    names = role_names(rep, role)
    return [(n, last[n]) for n in names if n in last]


def target_flag_losses(rep, threshold=0.05) -> list:
    """Target data flagged by applying the calibration: (step, field, before, after, change) above ``threshold``."""
    ff = rep.get('flag_fractions') or {}
    keys = list(ff)
    out = []
    for k_i, k in enumerate(keys):
        if k.startswith('applycal_science') and k_i > 0:
            prev = ff[keys[k_i - 1]]
            for f, v in ff[k].items():
                if f in prev and v - prev[f] > threshold:
                    out.append((k, f, f"{100 * prev[f]:.1f} %", f"{100 * v:.1f} %", f"+{100 * (v - prev[f]):.1f} %"))
    return out


# ----------------------------------------------------------------------------------------------------
# sections
# ----------------------------------------------------------------------------------------------------
def sec_fields(rep):
    fs = rep.get('fields') or {}
    B = [_table(['ID', 'Name', 'Intents', 'Scans', 'Rows', 'Roles', 'Notes'],
                [(f['id'], f['name'], ','.join(f['intents']), f['nscans'], f['nrows'], ','.join(f['roles']) or '-',
                  '; '.join(f['notes'])) for f in fs.get('fields', [])], kind='fields')]
    if fs.get('roles'):
        B.append(_p('Roles (field IDs): ' + '; '.join(f"{k}: {','.join(map(str, v)) or '-'}"
                                                       for k, v in fs['roles'].items())))
    if fs.get('phasecal_for_target'):
        B.append(_p('Phase calibrator per target: ' + ', '.join(f"{t} -> {c}"
                                                                for t, c in fs['phasecal_for_target'].items())))
    if fs.get('phasecal_for_target_band'):
        B.append(_p('Phase calibrator per target and receiver band (band switching; applycal per band group): ' +
                    '; '.join(f"{t}: " + ', '.join(f"{b} -> {c}" for b, c in m.items())
                              for t, m in fs['phasecal_for_target_band'].items())))
    if fs.get('dropped'):
        B.append(_p('Dropped field IDs:'))
        B.append(_table(['ID', 'Name', 'Role', 'Reason'], [(d['id'], d['name'], d['role'], d['reason'])
                                                           for d in fs['dropped']]))
    diffs = [f"{role}: v0.5 name selection -> IDs {d['legacy']}, v0.6 -> {d['new']}"
             for role, d in (fs.get('differs_from_v05') or {}).items()]
    if diffs:
        B.append({'t': 'list', 'items': diffs})
    return {'id': 'fields', 'title': 'Fields', 'blocks': B}


def _fluxboot_blocks(it, fb):
    B = [_p(f"Fluxboot spectrum fit (iteration {it}, fitted fluxscale result '{fb.get('source')}', "
            f"fitorder={fb.get('fitorder')}); these models were set with setjy and the amplitude gains "
            f"re-solved against them:")]
    rows, band_rows = [], []
    tol = 0.05
    for fid, m in sorted((fb.get('models') or {}).items(), key=lambda kv: int(kv[0])):
        f = (fb.get('fits') or {}).get(fid, {})
        alt = (fb.get('alt_fits') or {}).get(fid, {})
        dec = (fb.get('decorrelation') or {}).get(fid, {})
        if isinstance(m, list) and 'per_band' in f:     # fluxboot_band_mode = 'per_band'
            for b, fb_b in (f.get('per_band') or {}).items():
                band_rows.append((fid, f.get('field_name', ''), b, 'per-band model', fb_b.get('order'),
                                  fmt(fb_b.get('S0')), fmt((fb_b.get('reffreq_hz') or 0) / 1e9, '{:.4f}'),
                                  ', '.join(fmt(x, '{:.3f}') for x in fb_b.get('spidx', [])[1:]),
                                  fmt(fb_b.get('chi2_red'), '{:.2f}'), ''))
            continue
        fallback = set(f.get('fallback_bands') or [])
        if isinstance(m, list):     # joint model with per-band fallback: the joint row from the fit
            m = {'fluxdensity': [f.get('S0')], 'reffreq': f"{(f.get('reffreq_hz') or 0) / 1e9:.6f}GHz",
                 'spix': (f.get('spidx') or [0, 0])[1:]}
        for b, c in (f.get('band_check') or {}).items():
            tol = c.get('tolerance', tol)
            band_rows.append((fid, f.get('field_name', ''), b,
                              'own model (applied)' if b in fallback else 'check', c.get('band_order'),
                              fmt(c.get('band_S0')), fmt((c.get('band_reffreq_hz') or 0) / 1e9, '{:.4f}'),
                              ', '.join(fmt(x, '{:.3f}') for x in c.get('band_spidx', [])[1:]),
                              fmt(c.get('band_chi2_red'), '{:.2f}'),
                              fmt(100 * c['mean_resid_frac'], '{:+.2f}%')))
        rows.append((fid, f.get('field_name', ''), f.get('order', 'fluxscale fit'),
                     fmt(m['fluxdensity'][0]), fmt(f.get('S0_err')), m['reffreq'],
                     ', '.join(fmt(x, '{:.3f}') for x in m['spix']), fmt(f.get('chi2_red'), '{:.2f}'),
                     fmt(100 * f['rms_resid_frac'], '{:.2f}%') if 'rms_resid_frac' in f else '',
                     ', '.join(str(x) for x in f.get('clipped_spws', [])) +
                     (f" (Tsys: {', '.join(str(x) for x in f['tsys_excluded_spws'])})"
                      if f.get('tsys_excluded_spws') else ''),
                     fmt(alt.get('S0')),
                     f"{fmt(dec.get('ratio_median'), '{:.3f}')} ({dec.get('verdict', '')})" if dec else ''))
    B.append(_table(['Field', 'Name', 'Order', 'S0 [Jy]', 'err', 'ref freq', 'spix', 'chi2_red', 'rms resid',
                     'clipped spws', 'S0 other source', 'inf/short (decorrelation)'], rows, kind='fluxboot'))
    if band_rows:
        B.append(_p(f"Receiver bands (fluxboot_band_mode = '{fb.get('band_mode')}'): each band fitted alone; "
                    "'mean resid' is the median data residual of the band against the joint model; a band "
                    f"beyond {100 * tol:g} % (fluxboot_band_tolerance) gets its own model:"))
        B.append(_table(['Field', 'Name', 'Band', 'Fit', 'Order', 'S0 [Jy]', 'ref freq [GHz]', 'spix',
                         'chi2_red', 'mean resid vs joint'], band_rows, kind='fluxboot_bands'))
    opac_rows = []
    for fid, f in sorted((fb.get('fits') or {}).items(), key=lambda kv: int(kv[0])):
        parts = [('', f)] + [(b, x) for b, x in (f.get('per_band') or {}).items()]
        for b, x in parts:
            o = x.get('opacity') or {}
            if 'beta' not in o:
                continue
            opac_rows.append((fid, f.get('field_name', ''), b or '-', fmt(f.get('airmass'), '{:.2f}'),
                              fmt(o.get('dairmass'), '{:+.2f}'),
                              f"{fmt(o['beta'], '{:+.2f}')} +/- {fmt(o['beta_err'], '{:.2f}')}",
                              fmt(o['x'], '{:+.2f}'),
                              f"{fmt(o['bic_without'], '{:.1f}')} -> {fmt(o['bic_with'], '{:.1f}')}",
                              'applied' if o.get('applied') else f"not used: {o.get('reason', '')}"))
    if opac_rows:
        B.append(_p("Opacity term (fluxboot_opacity_term): the per-spw fluxes fitted as S(nu) exp(-beta tau), "
                    "tau the applied zenith opacity per spw, beta = x dAM (dAM: airmass minus that of the flux "
                    "calibrator; true opacity ~(1 + x) tau). When applied, the model set is S(nu) without the "
                    "term:"))
        B.append(_table(['Field', 'Name', 'Band', 'Airmass', 'dAM', 'beta', 'x', 'BIC without -> with',
                         'Decision'], opac_rows, kind='opacity'))
    return B


def sec_flux(rep):
    B = []
    for it, d in (rep.get('fluxes') or {}).items():
        if it == 'setjy_fluxcal':
            continue
        B.append(_h(f"Iteration {it} (fluxscale '{d.get('fluxscale_source', 'inf')}' result, "
                    f"fitorder={d.get('fitorder')}, reference={d.get('reference')}, "
                    f"transfer={d.get('transfer')})"))
        B.append(_table(['Field', 'Name', 'Fit flux [Jy]', 'err', 'spidx', 'ref freq [GHz]'],
                        [(f['field'], f['name'], fmt(f['fit_flux_jy']), fmt(f['fit_flux_err_jy']),
                          ', '.join(fmt(x, '{:.3f}') for x in f['spidx']),
                          fmt((f['fit_ref_freq_hz'] or 0) / 1e9 if f['fit_ref_freq_hz'] else None, '{:.4f}'))
                         for f in d['fields']], kind='flux_fit'))
        rows = [(f['field'], f['name'], s['spw'], fmt(s['flux_jy']), fmt(s['err_jy']), s['nsol'])
                for f in d['fields'] for s in f['spws']]
        B.append(_p('Per spw:'))
        B.append(_table(['Field', 'Name', 'spw', 'Flux [Jy]', 'err', 'nsol'], rows, kind='flux_spw'))
        if d.get('fluxboot'):
            B += _fluxboot_blocks(it, d['fluxboot'])
        B.append(_plots('flux', **{'pass': str(it)}))
    B.append(_plots('flux', **{'pass': ''}))
    return {'id': 'flux', 'title': 'Flux densities', 'blocks': B}


def sec_syspower(rep):
    sp = rep.get('syspower') or {}
    if not sp:
        return None
    rows = []
    for ct, res in sp.items():
        for r in res:
            rows.append((ct, r['kind'], f"{r['from']} ({r['from_id']})", f"{r['to']} ({r['to_id']})",
                         ', '.join(f"{k} {v['ratio']:.3f}" for k, v in r['bias'].items()),
                         f"{100 * r['max_deviation']:.1f} %"))
    return {'id': 'syspower', 'title': 'Requantizer / switched-power gains (diagnostic)', 'blocks': [
        _p('Expected flux factor of the second field relative to the first if these gains were applied '
           '(median over antennas and spws per baseband). rq is applied only with '
           '`[calibrate] do_rq_correction = true`; swpow (which includes rq) is never applied.'),
        _table(['Gains', 'Pair', 'From', 'To', 'Factor per baseband', 'Max deviation'], rows, kind='syspower')]}


def sec_phase_transfer(rep):
    pt = rep.get('phase_transfer') or {}
    if not pt:
        return None
    rows = []
    for it, by_field in pt.items():
        for fid, s in by_field.items():
            if s.get('saturated'):
                rows.append((it, f"{s.get('field_name', fid)} ({fid})",
                             f"{s['sigma_deg'][0]:.0f}-{s['sigma_deg'][-1]:.0f} (saturated)",
                             'self-cal required', '-', f"{s['coherence_low']:.2f}-{s['coherence_high']:.2f} "
                             f"(measured)", '-'))
                continue
            rows.append((it, f"{s.get('field_name', fid)} ({fid})", f"{s['sigma_ref_deg']:.0f} @ {s['ref_ghz']:.1f} GHz",
                         f"{s['target_coherence_low']:.3f}-{s['target_coherence_high']:.3f}",
                         f"{s['target_alpha_bias']:+.3f}",
                         f"{s['coherence_low']:.3f}-{s['coherence_high']:.3f}", f"{s['alpha_bias']:+.3f}"))
    return {'id': 'phase_transfer', 'title': 'Phase transfer to the targets (decorrelation estimate)', 'blocks': [
        _p('Each interior phase-calibrator scan is predicted from its neighbours, as a target is. Upper limit: the '
           'held-out scan (twice the gap of a target); target estimate: scaled to half the gap (Kolmogorov). '
           'The spectral-index bias is the change of the in-band spectral index of the targets.'),
        _table(['Pass', 'Phase calibrator', 'Residual phase [deg]', 'Target coherence (band)',
                'Target alpha bias', 'Upper-limit coherence', 'Upper-limit alpha bias'], rows, kind='phase_transfer'),
        _plots('phase')]}


def sec_phase_path(rep):
    pp = {it: v for it, v in (rep.get('phase_path') or {}).items() if v.get('events')}
    if not pp:
        return None
    rows = []
    for it, v in pp.items():
        groups = len({x.get('group') for x in v['events']}) > 1
        for e in v['events']:
            ants = sorted(e['antennas'].items(), key=lambda kv: -abs(kv[1]['path_mm']))
            rows.append((it, f"{e.get('field_name', e['field'])} ({e['field']})" +
                         (f" [{e['group']}]" if e.get('group') and groups else ''),
                         f"{e['scans'][0]} -> {e['scans'][1]}", f"{e['gap_s']:.0f}", e['n_aliased'],
                         ', '.join(f"{a} {x['path_mm']:+.1f} mm ({x['n_spw']} spw)" for a, x in ants),
                         ', '.join(e.get('not_unique') or []) or '-'))
    return {'id': 'phase_path', 'title': 'Phase interpolation between calibrator visits (aliased solutions)',
            'blocks': [
                _p('Pairs of phase-calibrator visits whose path change exceeds half a wavelength in part of the band: '
                   'per-spw linear interpolation would go the wrong way round in those spws. The targets get a dense '
                   'copy of the phase table that follows the path-consistent phase (`[calibrate] '
                   'do_phase_path_interp`). This does not remove the phase wander between visits (see the phase '
                   'transfer above).'),
                _table(['Pass', 'Phase calibrator', 'Scans', 'Gap [s]', 'Aliased ant x spw x pol',
                        'Antennas: path change (spws)', 'Not fitted uniquely'], rows, kind='phase_path'),
                _p('Table applied to the targets: ' + ', '.join(f"pass {it}: `{v['table']}`" for it, v in pp.items()))]}


def sec_rfi(rep):
    rc = rep.get('rfi_census') or {}
    if not rc.get('spws'):
        return None
    c = rc.get('counts', {})
    act = 'applied' if rc.get('applied') else ('not applied (safety valve)' if rc.get('safety_valve')
                                               else 'report only')
    rows = []
    for s, v in sorted(rc['spws'].items(), key=lambda kv: int(kv[0])):
        if v['verdict'] == 'clean':
            continue
        em = ', '.join(f"{k}: {x}" for k, x in (v.get('steady_e_median') or {}).items() if x is not None)
        rows.append((s, v.get('band', ''), v['verdict'], f"{100 * v['risk']:.0f} %",
                     f"{v['n_clean']}/{v['n_data']}", v.get('clean_mhz', ''), em or '-',
                     (v.get('mask') or '')[:60]))
    return {'id': 'rfi_census', 'title': 'RFI census (before calibration)', 'blocks': [
        _p(f"Mode `{rc.get('mode', '?')}`: {act}. Spws: " + ', '.join(f"{c[k]} {k}" for k in
                                                                   ('clean', 'advisory', 'mask', 'hopeless')
                                                                   if c.get(k)) + '. '
           '*At risk*: RFI inside the solve channels of a calibrator (mask: flag its contaminated channels; '
           'hopeless: too few clean channels). *Advisory*: contaminated channels that rflag/statwt handle. '
           f"Steady-excess test: {rc.get('steady_test') or 'no target'}. Details: `rfi_census/` "
           '(channel_maps.txt, suggested_rfi_mask.flagcmd).'),
        _table(['spw', 'Band', 'Verdict', 'Solve-range RFI', 'Clean channels', 'Clean MHz', 'Median E',
                'Mask channels'], rows, kind='rfi')]}


def sec_flag_cascade(rep):
    fc = rep.get('flag_cascade') or []
    losses = target_flag_losses(rep)
    if not (fc or losses):
        return None
    B = [_p('Antenna x spw of the bandpass calibrator that a step left >= 95 % flagged. The delay/bandpass has no '
            'solution for them in the next pass, and calflagstrict flags them on every target. Settings: '
            '`[flagging] growtime_cals`, `growfreq_cals`.'),
         _table(['Step', 'Pass', 'Lost', 'Antennas (spws)'],
                [(e['step'], e['iteration'], e['lost'],
                  '; '.join(f"{a} ({len(s)})" for a, s in e['by_antenna'].items())) for e in fc], kind='cascade')]
    if losses:
        B += [_p('Target data flagged by applying the calibration (> 5 percentage points):'),
              _table(['Step', 'Field', 'Before', 'After', 'Change'], losses, kind='losses')]
    return {'id': 'flag_cascade', 'title': 'Flag cascade', 'blocks': B}


def sec_flag_fractions(rep):
    ff = rep.get('flag_fractions') or {}
    fields = list(dict.fromkeys(k for v in ff.values() for k in v))
    rows = [[step] + [fmt(100 * v[f], '{:.1f}%') if f in v else '' for f in fields] for step, v in ff.items()]
    return {'id': 'flag_fractions', 'title': 'Flag fraction per field after each step',
            'blocks': [_table(['Step'] + fields, rows, kind='flag_fractions'), _plots('flagging')]}


def sec_tables(rep):
    return {'id': 'tables', 'title': 'Calibration tables', 'blocks': [
        _table(['Table', 'Type', 'Step', 'Fields', 'Priors', 'Unflagged', 'Reused'],
               [(t['name'], t['type'], t['step'], t['fields'], ', '.join(t['priors']),
                 fmt(100 * t['unflagged_fraction'], '{:.1f}%') if t['unflagged_fraction'] is not None else '',
                 ('yes' if t['reused'] else 'no') + ('' if t['hash_verified'] else ' (unverified)'))
                for t in rep.get('tables', [])], kind='tables'),
        _plots('caltables')]}


def sec_visibilities(rep):
    return {'id': 'visibilities', 'title': 'Calibrated visibilities', 'blocks': [_plots('visibilities')]}


def sec_images(rep):
    imgs = rep.get('images') or []
    if not imgs:
        return None
    rows = []
    for r in imgs:
        b = r.get('beam_arcsec') or []
        rows.append((r.get('field', ''), r.get('band', ''), r.get('imager', ''),
                     f"{r.get('imsize', '')} x {fmt(r.get('cell_arcsec'), '{:.4g}')}\"",
                     fmt(r.get('fov_arcmin'), '{:.2f}') + "'",
                     f"{b[0]:.3g}\" x {b[1]:.3g}\", {b[2]:.0f} deg" if len(b) == 3 else '',
                     fmt(1e6 * r['rms_jy'], '{:.1f}') if r.get('rms_jy') is not None else '',
                     fmt(1e3 * r['peak_jy'], '{:.4g}') if r.get('peak_jy') is not None else '',
                     r.get('pb_image') or r.get('image') or '', r.get('map') or ''))
    return {'id': 'images', 'title': 'Images', 'blocks': [
        _table(['Field', 'Band', 'Imager', 'Size x cell', 'FOV', 'Beam', 'rms [uJy/beam]', 'Peak [mJy/beam]',
                'Image', 'Map'], rows, kind='images'),
        _plots('images')]}


def sec_warnings(rep):
    w = rep.get('warnings') or []
    return {'id': 'warnings', 'title': 'Warnings',
            'blocks': [{'t': 'list', 'items': w}] if w else [_p('(none)')]}


def sec_steps(rep):
    return {'id': 'steps', 'title': 'Steps', 'blocks': [
        _table(['Step', 'Status', 'Start', 'Duration [min]', 'Error'],
               [(k, v.get('status'), v.get('start'), fmt((v.get('duration_s') or 0) / 60.0, '{:.2f}'),
                 v.get('error') or '') for k, v in (rep.get('steps') or {}).items()], kind='steps'),
        _p(f"Total: {fmt(rep.get('total_duration_s', 0) / 60.0, '{:.1f}')} min")]}


def sections(rep) -> list:
    """Every section of the report, in Markdown order (None = nothing to show)."""
    out = [sec_fields(rep), sec_flux(rep), sec_syspower(rep), sec_phase_transfer(rep), sec_phase_path(rep),
           sec_rfi(rep), sec_flag_cascade(rep), sec_flag_fractions(rep), sec_tables(rep), sec_visibilities(rep),
           sec_images(rep), sec_warnings(rep), sec_steps(rep)]
    return [s for s in out if s]


def match_plots(rep, section, match=None) -> list:
    """The plot-index entries of a section whose tags equal ``match`` (a '' value: the tag is empty)."""
    out = []
    for e in rep.get('plot_index') or []:
        if e['section'] != section:
            continue
        if match and any(str(e['tags'].get(k, '')) != str(v) for k, v in match.items()):
            continue
        out.append(e)
    return out
