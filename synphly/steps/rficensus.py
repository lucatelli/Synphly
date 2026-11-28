"""
Pre-calibration RFI census (step ``rfi_census``; ``[flagging] rfi_census = off | report | apply``).

Why (GJ3323, 22B-220, L/S/C): RFI blocks on the bandpass calibrator inside the channels of the pre-bandpass gain
solves (``spw_central``) made those solves fail, the bandpass had no solutions, and calflagstrict flagged the whole
spw on the target, although the target data were fine. A channel mask applied before calibration recovered ~105 MHz.
Steady satellite signals (GNSS, Inmarsat, geostationary downlinks) do not show as outliers; they raise the median
amplitude of a weak target relative to the bandpass calibrator, and that excess predicted the calibrated noise.

What it does, per spw, from the raw DATA of the MS that is calibrated (after pre-flagging, before any solve):

1. Burst/block RFI, per field: 6-sigma outliers of |V| (median and MAD over the channels, per baseline-length
   tertile). A channel is *persistently* contaminated on a field when its outlier fraction exceeds
   ``rfi_census_outlier_frac`` overall and in at least ``rfi_census_persistence`` of the field's scans; intermittent
   RFI is left to rflag.
2. Steady RFI on a noise-dominated target: E = (median|V| target / median|V| bandpass calibrator) normalised to the
   neighbouring spws of the same band; channels with E > ``rfi_census_steady_excess``. Skipped (and reported) for a
   target whose visibilities are not noise-dominated.
3. Verdict: a spw is *at risk* when more than ``rfi_census_risk_frac`` of its solve channels (``spw_central``) are
   persistently contaminated on the bandpass/flux calibrator. Not at risk: ``clean`` or ``advisory``
   (contaminated channels that rflag and statwt handle; reported only, never flagged, whatever the target shows).
   At risk (the spw is lost without the census): ``mask`` keeps only the channels verified clean on the
   calibrators *and* on the target (no outliers, E below the threshold, data on the bandpass/flux calibrator),
   with a 1-channel margin and no islands shorter than 3 channels; ``hopeless`` (fewer than
   max(8, ``rfi_census_min_clean`` x nchan) such channels) flags the spw. v0.9.0 masked only the calibrator-bad
   channels; on GJ3323 the target RFI left in the recovered spws raised the L-band image noise 10x.

``report`` (default) changes no flags and writes ``<wd>/rfi_census/`` (census.json, channel_maps.txt,
suggested_rfi_mask.flagcmd, usable as ``[flagging] manual_file``) and a run_report section. ``apply`` flags only the
``mask`` channels and ``hopeless`` spws (all fields), unless more than half of the spws would be touched (safety
valve: then nothing is applied). Any error ends the step with a warning, without a census.
"""
from __future__ import annotations

import json
import logging
import math
import os

import numpy as np

from ..casa import flagdata, flagmanager, open_table
from .flagversions import flag_version_exists, save_flag_version

log = logging.getLogger(__name__)

BASE_VERSION = 'before_rfi_census'
NOISE_DOMINATED_MAX = 1.6      # median|V| / sigma(Re V): 1.18 for pure noise (Rayleigh)
MIN_CLEAN_CHANNELS = 8
SAMPLE_CAP = 20_000_000        # complex values read per field and spw (memory bound)
NEIGHBOURS = 4                 # spws on each side used as the steady-excess reference
VERDICTS = ('clean', 'advisory', 'mask', 'hopeless')
ADVISORY_FRAC = 0.1            # advisory: at least this fraction of the channels contaminated
MASK_PAD = 1                   # mask of an at-risk spw: channels added on each side of a bad channel (Hanning wings)
MIN_RUN = 3                    # ... and kept runs shorter than this are masked too (islands rflag cannot judge)


# ======================================================================================================
# data access (the only CASA IO; tests replace read_field_spw)
# ======================================================================================================
def ms_layout(vis) -> dict:
    """{spw: {'dds': [data description ids], 'nchan': n, 'chan_width_hz': w}}."""
    with open_table(f'{vis}/DATA_DESCRIPTION') as t:
        dd_spw = [int(s) for s in t.getcol('SPECTRAL_WINDOW_ID')]
    with open_table(f'{vis}/SPECTRAL_WINDOW') as t:
        nchan = [int(n) for n in t.getcol('NUM_CHAN')]
        bw = [float(b) for b in t.getcol('TOTAL_BANDWIDTH')]
    out = {}
    for dd, s in enumerate(dd_spw):
        out.setdefault(s, {'dds': [], 'nchan': nchan[s], 'chan_width_hz': bw[s] / max(nchan[s], 1)})
        out[s]['dds'].append(dd)
    return out


def read_field_spw(vis, field, dds, nchan, flagversion=None, max_rows=40000):
    """Cross-correlations of one field and spw, evenly subsampled to at most ``max_rows`` rows (and SAMPLE_CAP
    values): {'data': complex (ncorr<=2, nchan, nrow) parallel hands, 'flag': bool (same), 'scan': (nrow,),
    'uvd': (nrow,) metres}, or None without rows. FLAG is read from ``<vis>.flagversions/flags.<flagversion>``
    when given."""
    sel = ','.join(str(int(d)) for d in dds)
    with open_table(vis) as tb:
        q = tb.query(f'FIELD_ID=={int(field)} && DATA_DESC_ID IN [{sel}] && ANTENNA1!=ANTENNA2')
        try:
            n = q.nrows()
            if n == 0:
                return None
            cap = max(1000, min(int(max_rows), SAMPLE_CAP // max(1, 4 * int(nchan))))
            inc = max(1, math.ceil(n / cap))
            data = q.getcol('DATA', 0, -1, inc)
            flag = None if flagversion else q.getcol('FLAG', 0, -1, inc)
            scan = q.getcol('SCAN_NUMBER', 0, -1, inc)
            uvw = q.getcol('UVW', 0, -1, inc)
            rows = list(q.rownumbers()[::inc]) if flagversion else None
        finally:
            q.close()
    if flagversion:
        with open_table(f'{vis}.flagversions/flags.{flagversion}') as tf:
            sub = tf.selectrows(rows)
            try:
                flag = sub.getcol('FLAG')
            finally:
                sub.close()
    corr = [0, -1] if data.shape[0] > 1 else [0]
    return {'data': data[corr], 'flag': flag[corr], 'scan': np.asarray(scan), 'uvd': np.hypot(uvw[0], uvw[1])}


# ======================================================================================================
# statistics (pure numpy)
# ======================================================================================================
def burst_stats(amp, flag, scan, uvd, nsigma=6.0, outlier_frac=0.05, persistence=0.5):
    """Per channel: outlier fraction ('frac', NaN without data), 'persistent' (bool) and 'has_data' (bool).

    Outlier: |V| > median + nsigma * max(MAD, 5 % of the median), with the median and MAD over all unflagged
    samples of a baseline-length tertile. Persistent: overall fraction > outlier_frac and, in at least
    ``persistence`` of the scans with >= 20 samples in that channel, a scan fraction > outlier_frac."""
    ok = ~flag & np.isfinite(amp) & (amp > 0)
    out = np.zeros_like(ok)
    nrow = amp.shape[-1]
    if nrow >= 30:
        edges = np.quantile(uvd, [1 / 3, 2 / 3])
        tert = np.digitize(uvd, edges)
    else:
        tert = np.zeros(nrow, int)
    for k in np.unique(tert):
        m = tert == k
        a, o = amp[:, :, m], ok[:, :, m]
        g = a[o]
        if g.size < 50:
            continue
        med = float(np.median(g))
        mad = 1.4826 * float(np.median(np.abs(g - med)))
        out[:, :, m] = (a > med + nsigma * max(mad, 0.05 * med)) & o
    u = ok.sum(axis=(0, 2))
    o = out.sum(axis=(0, 2))
    with np.errstate(invalid='ignore', divide='ignore'):
        frac = np.where(u > 0, o / np.maximum(u, 1), np.nan)
    nvalid = np.zeros(amp.shape[1])
    nhit = np.zeros(amp.shape[1])
    for s in np.unique(scan):
        m = scan == s
        us = ok[:, :, m].sum(axis=(0, 2))
        os_ = out[:, :, m].sum(axis=(0, 2))
        valid = us >= 20
        nvalid += valid
        nhit += valid & (os_ > outlier_frac * us)
    persistent = (u > 0) & (np.nan_to_num(frac) > outlier_frac) & (nvalid > 0) & (nhit >= persistence * nvalid)
    return {'frac': frac, 'persistent': persistent, 'has_data': u > 0}


def amp_medians(amp, flag, min_samples=30):
    """Median |V| per polarization and channel (NaN with fewer than min_samples)."""
    ok = ~flag & np.isfinite(amp) & (amp > 0)
    med = np.full(amp.shape[:2], np.nan)
    for p in range(amp.shape[0]):
        for c in range(amp.shape[1]):
            g = amp[p, c][ok[p, c]]
            if g.size >= min_samples:
                med[p, c] = np.median(g)
    return med


def noise_ratio(data, flag):
    """median|V| / sigma(Re V) over the central half of the channels: ~1.18 for a noise-dominated field."""
    n = data.shape[1]
    sl = slice(n // 4, max(n // 4 + 1, 3 * n // 4))
    d, f = data[:, sl], flag[:, sl]
    g = d[~f & np.isfinite(d)]
    g = g[g != 0]
    if g.size < 100:
        return np.nan
    re = g.real
    sig = 1.4826 * np.median(np.abs(re - np.median(re)))
    return float(np.median(np.abs(g)) / sig) if sig > 0 else np.nan


def steady_excess(ratio, band_of, max_neighbours=NEIGHBOURS, outlier_e=1.5):
    """E per spw and channel: ratio[s] (target/bandpass-calibrator median amplitude, per channel) divided by the
    median central ratio of the neighbouring spws of the same band (up to ``max_neighbours`` on each side), leaving
    out neighbours whose own median E exceeds ``outlier_e`` (two iterations). {spw: array} (NaN without reference)."""
    cen = {}
    for s, r in ratio.items():
        n = len(r)
        c = r[int(0.1 * n):max(int(0.1 * n) + 1, int(0.9 * n))]
        cen[s] = float(np.nanmedian(c)) if np.isfinite(c).any() else np.nan
    good = {s for s, v in cen.items() if np.isfinite(v)}
    emed = {}
    for _ in range(3):
        ref = {}
        for s in ratio:
            nb = [t for t in good if t != s and band_of.get(t) == band_of.get(s) and abs(t - s) <= max_neighbours]
            ref[s] = float(np.median([cen[t] for t in nb])) if nb else np.nan
            emed[s] = cen[s] / ref[s] if np.isfinite(ref[s]) and ref[s] > 0 else np.nan
        new_good = {s for s in good if not (np.isfinite(emed[s]) and emed[s] > outlier_e)}
        if new_good == good or not new_good:
            break
        good = new_good
    return {s: (ratio[s] / ref[s] if np.isfinite(ref[s]) and ref[s] > 0 else np.full(len(ratio[s]), np.nan))
            for s in ratio}


def solve_range(nchan):
    """Channels of spw_central (synphly.calib.wrappers.get_chan_spws_map): int(0.25 n) ~ int(0.75 n)."""
    m = np.zeros(nchan, bool)
    m[int(0.25 * nchan):int(0.75 * nchan) + 1] = True
    return m


def grow_mask(mask, domain, pad=MASK_PAD, min_run=MIN_RUN, extra=None):
    """``mask`` padded by ``pad`` channels on each side, plus ``extra`` (not padded: e.g. unverified channels), then
    with every run of unmasked ``domain`` channels shorter than ``min_run`` masked (an island between masked
    channels or the spw edge: rflag's spectral test has no neighbours there, and statwt weights whole spws).
    Channels outside ``domain`` (no data) are never masked."""
    n = len(mask)
    out = mask.copy()
    for c in np.where(mask)[0]:
        out[max(0, c - pad):min(n, c + pad + 1)] = True
    if extra is not None:
        out |= extra
    keep = domain & ~out
    c = 0
    while c < n:
        if keep[c]:
            e = c
            while e + 1 < n and keep[e + 1]:
                e += 1
            if e - c + 1 < min_run:
                out[c:e + 1] = True
            c = e + 1
        else:
            c += 1
    return out & domain


def spw_verdict(nchan, risk_stats, cal_stats=(), target_stats=(), e_bad=None, risk_frac=0.25, min_clean=0.15):
    """Verdict of one spw.

    - ``risk_stats``: burst statistics of the bandpass/flux calibrators, whose pre-bandpass solves average the solve
      channels (the GJ3323 failure). Only these decide whether the spw is at risk: a bright phase calibrator
      survives moderate RFI in its gain solves (GJ3323 spws 10, 28, 29 calibrated well with RFI on J0503).
    - ``cal_stats``: the other calibrators (phase); ``target_stats`` and ``e_bad`` (steady-excess channels of valid
      targets): the target's own RFI.

    Not at risk (clean/advisory): nothing is flagged, whatever the target shows; rflag and statwt handle it.

    At risk, the spw is lost without the census, and the census recovers only channels verified clean everywhere
    (since v0.9.1; v0.9.0 used the calibrators alone and kept target RFI that ruined the GJ3323 L/C images): the
    mask is every channel contaminated on a calibrator or on the target, padded by MASK_PAD channels (Hanning-spread wings),
    plus the channels with data but without bandpass/flux-calibrator data (unverified, e.g. channels that only the
    calibrators have edge-flagged; not padded), with islands shorter than MIN_RUN channels filled. ``hopeless`` when
    fewer than max(8, min_clean x nchan) channels are left."""
    has = np.zeros(nchan, bool)
    cont_risk = np.zeros(nchan, bool)
    for st in risk_stats:
        has |= st['has_data']
        cont_risk |= st['persistent']
    domain = has.copy()
    bad_cal = cont_risk.copy()
    for st in cal_stats:
        bad_cal |= st['persistent'] & st['has_data']
        domain |= st['has_data']
    bad_tgt = np.zeros(nchan, bool)
    for st in target_stats:
        bad_tgt |= st['persistent'] & st['has_data']
        domain |= st['has_data']
    if e_bad is not None:
        bad_tgt |= e_bad
    sr = solve_range(nchan) & has
    risk = float((cont_risk & sr).sum() / sr.sum()) if sr.sum() else 0.0
    n_min = max(MIN_CLEAN_CHANNELS, int(math.ceil(min_clean * nchan)))
    at_risk = bool(sr.sum()) and risk >= risk_frac
    nbad = int(((bad_cal | bad_tgt) & has).sum())
    n_mask_target = 0
    if at_risk:
        unverified = domain & ~has
        mask = grow_mask((bad_cal | bad_tgt) & domain, domain, extra=unverified)
        n_mask_target = int((mask & ~grow_mask(bad_cal & domain, domain, extra=unverified)).sum())
        usable = domain & ~mask
        verdict = 'hopeless' if usable.sum() < n_min else 'mask'
    else:
        mask = np.zeros(nchan, bool)
        usable = has & ~bad_cal
        verdict = 'advisory' if nbad >= max(2, int(math.ceil(ADVISORY_FRAC * has.sum()))) else 'clean'
    return {'verdict': verdict, 'at_risk': at_risk, 'risk': round(risk, 3), 'n_data': int(has.sum()),
            'n_clean': int(usable.sum()), 'n_bad': nbad, 'n_bad_target': int((bad_tgt & has & ~bad_cal).sum()),
            'n_mask_target': n_mask_target, 'min_clean': n_min,
            'bad_channels': [int(c) for c in np.where(mask)[0]]}


def ranges(chans) -> str:
    """[2,3,4,7,9,10] -> '2~4;7;9~10'."""
    chans = sorted(int(c) for c in chans)
    out, i = [], 0
    while i < len(chans):
        j = i
        while j + 1 < len(chans) and chans[j + 1] == chans[j] + 1:
            j += 1
        out.append(f'{chans[i]}~{chans[j]}' if j > i else f'{chans[i]}')
        i = j + 1
    return ';'.join(out)


def _sym_frac(f):
    if not np.isfinite(f):
        return '.'
    return '0' if f < 0.01 else '1' if f < 0.05 else '2' if f < 0.2 else '#'


def _sym_e(e):
    if not np.isfinite(e):
        return '.'
    return '0' if e < 1.2 else '1' if e < 1.5 else '2' if e < 3 else '#'


# ======================================================================================================
# census
# ======================================================================================================
def _params(cfg):
    fl = cfg.flagging
    return {'nsigma': fl.rfi_census_nsigma, 'outlier_frac': fl.rfi_census_outlier_frac,
            'persistence': fl.rfi_census_persistence, 'steady_excess': fl.rfi_census_steady_excess,
            'risk_frac': fl.rfi_census_risk_frac, 'min_clean': fl.rfi_census_min_clean,
            'max_rows': fl.rfi_census_max_rows}


def compute_census(ctx, vis, flagversion=None):
    """The census of ``vis`` (no side effects). Field roles from the run's field model; bands, channels and data
    from ``vis``."""
    from ..bands import bands_of_ms
    from .ms_info import field_model
    p = _params(ctx.cfg)
    fm = field_model(ctx)
    bp, flux, ph, tg = fm.ids('bandpass'), fm.ids('flux'), fm.ids('phase'), fm.ids('target')
    cals = list(dict.fromkeys(bp + flux + ph))
    names = {f: fm.records[f].name for f in cals + tg}
    band_of = {int(s): b for b, ss in bands_of_ms(vis).items() for s in ss}
    layout = ms_layout(vis)
    stats, maps, ratio, nratio = {}, {}, {}, {}
    for s in sorted(layout):
        lay = layout[s]
        st, ref_amp = {}, None
        for f in cals + [t for t in tg if t not in cals]:
            d = read_field_spw(vis, f, lay['dds'], lay['nchan'], flagversion, p['max_rows'])
            if d is None:
                continue
            amp = np.abs(d['data'])
            st[f] = burst_stats(amp, d['flag'], d['scan'], d['uvd'], p['nsigma'], p['outlier_frac'],
                                p['persistence'])
            if f in tg and ref_amp is not None:
                ratio.setdefault(f, {})[s] = np.nanmax(amp_medians(amp, d['flag']) / ref_amp, axis=0)
                nratio.setdefault(f, {})[s] = noise_ratio(d['data'], d['flag'])
            elif ref_amp is None and f in (bp + flux):
                ref_amp = amp_medians(amp, d['flag'])
        stats[s] = st
    # steady excess per target, only when its visibilities are noise-dominated
    e_by_target, e_valid = {}, {}
    for t, r in ratio.items():
        nr = np.nanmedian([v for v in nratio[t].values() if np.isfinite(v)]) if nratio.get(t) else np.nan
        e_valid[t] = bool(np.isfinite(nr) and nr < NOISE_DOMINATED_MAX)
        if e_valid[t]:
            with np.errstate(invalid='ignore', divide='ignore'):
                e_by_target[t] = steady_excess(r, band_of)
        log.info(f"RFI census: target {names.get(t, t)}: median|V|/sigma = {nr:.2f} -> steady test "
                 f"{'used' if e_valid[t] else 'skipped (not noise-dominated)'}")
    spws = {}
    risk_fields = list(dict.fromkeys(bp + flux))
    for s, st in stats.items():
        cal_st = [st[f] for f in risk_fields if f in st]
        if not cal_st:
            continue
        nchan = layout[s]['nchan']
        e_bad = None
        emed = {}
        for t, e in e_by_target.items():
            if s in e:
                eb = np.nan_to_num(e[s], nan=0.0) > p['steady_excess']
                e_bad = eb if e_bad is None else (e_bad | eb)
                emed[names.get(t, str(t))] = round(float(np.nanmedian(e[s])), 2) if np.isfinite(e[s]).any() else None
        other_cal = [st[f] for f in st if f in cals and f not in risk_fields]
        tgt = [st[f] for f in st if f not in cals]
        v = spw_verdict(nchan, cal_st, other_cal, tgt, e_bad, p['risk_frac'], p['min_clean'])
        v.update({'band': band_of.get(s, ''), 'nchan': nchan,
                  'clean_mhz': round(v['n_clean'] * layout[s]['chan_width_hz'] / 1e6, 1),
                  'steady_e_median': emed,
                  'mask': ranges(v['bad_channels']) if v['verdict'] == 'mask' else ''})
        spws[str(s)] = v
        maps[str(s)] = {names.get(f, str(f)): ''.join(_sym_frac(x) for x in st[f]['frac']) for f in st}
        for t, e in e_by_target.items():
            if s in e:
                maps[str(s)][f'E {names.get(t, t)}'] = ''.join(_sym_e(x) for x in e[s])
    touched = [s for s, v in spws.items() if v['verdict'] in ('mask', 'hopeless')]
    valve = len(spws) > 0 and len(touched) > 0.5 * len(spws)
    counts = {k: sum(v['verdict'] == k for v in spws.values()) for k in VERDICTS}
    return {'vis': vis, 'flagversion': flagversion or '(current)', 'params': p,
            'fields': {'calibrators': [names[f] for f in cals], 'targets': [names[t] for t in tg]},
            'steady_test': {names.get(t, str(t)): e_valid[t] for t in e_valid},
            'spws': spws, 'counts': counts, 'safety_valve': bool(valve), 'applied': False, 'maps': maps}


def mask_commands(res) -> list:
    """flagdata list commands for the mask and hopeless spws."""
    cmds = []
    for s, v in sorted(res['spws'].items(), key=lambda kv: int(kv[0])):
        if v['verdict'] == 'mask' and v['mask']:
            cmds.append(f"mode='manual' spw='{s}:{v['mask']}' reason='RFI_census_mask'")
    hop = [s for s, v in sorted(res['spws'].items(), key=lambda kv: int(kv[0])) if v['verdict'] == 'hopeless']
    if hop:
        cmds.append(f"mode='manual' spw='{','.join(hop)}' reason='RFI_census_hopeless'")
    return cmds


def write_outputs(res, outdir) -> dict:
    os.makedirs(outdir, exist_ok=True)
    paths = {k: os.path.join(outdir, n) for k, n in
             (('json', 'census.json'), ('maps', 'channel_maps.txt'), ('mask', 'suggested_rfi_mask.flagcmd'))}
    with open(paths['json'], 'w') as f:
        json.dump(res, f, indent=1)
    lines = ["RFI census channel maps. Outlier fraction per channel: '0' < 1 %, '1' 1-5 %, '2' 5-20 %, '#' > 20 %;",
             "E (steady excess of the target): '0' < 1.2, '1' 1.2-1.5, '2' 1.5-3, '#' > 3; '.' no data;",
             "mask (at-risk spws): 'x' flagged in apply mode, '-' kept.", '']
    for s, v in sorted(res['spws'].items(), key=lambda kv: int(kv[0])):
        if v['verdict'] == 'clean':
            continue
        lines.append(f"spw {s} ({v['band']}) {v['verdict']}: solve-range risk {v['risk']:.2f}, "
                     f"clean {v['n_clean']}/{v['n_data']} channels ({v['clean_mhz']} MHz)")
        for name, m in res['maps'].get(s, {}).items():
            lines.append(f"  {name[:16]:16s} {m}")
        if v['verdict'] in ('mask', 'hopeless'):
            bad = set(v['bad_channels']) if v['verdict'] == 'mask' else set(range(v['nchan']))
            lines.append(f"  {'mask':16s} " + ''.join('x' if c in bad else '-' for c in range(v['nchan'])))
    with open(paths['maps'], 'w') as f:
        f.write('\n'.join(lines) + '\n')
    with open(paths['mask'], 'w') as f:
        f.write('\n'.join(mask_commands(res)) + ('\n' if mask_commands(res) else ''))
    return paths


def _apply(vis, res):
    mask = [f"{s}:{v['mask']}" for s, v in sorted(res['spws'].items(), key=lambda kv: int(kv[0]))
            if v['verdict'] == 'mask' and v['mask']]
    hop = [s for s, v in sorted(res['spws'].items(), key=lambda kv: int(kv[0])) if v['verdict'] == 'hopeless']
    if mask:
        flagdata(vis=vis, mode='manual', spw=','.join(mask), action='apply', flagbackup=False)
    if hop:
        flagdata(vis=vis, mode='manual', spw=','.join(hop), action='apply', flagbackup=False)
    return bool(mask or hop)


def _summary(res):
    c = res['counts']
    parts = [f"{c[k]} {k}" for k in VERDICTS if c.get(k)]
    act = [f"{s} ({v['verdict']}, {v['clean_mhz']} MHz clean)" for s, v in res['spws'].items()
           if v['verdict'] in ('mask', 'hopeless')]
    return ', '.join(parts) + ('; at-risk spws: ' + ', '.join(act) if act else '')


def resolve_flagversion(vis, flagversion='auto'):
    """'auto': the pre-census flags of an earlier run (before_rfi_census, else before_bandpass_init_1), else the
    current flags (None). 'current' -> None."""
    if flagversion == 'current':
        return None
    if flagversion != 'auto':
        return flagversion
    for v in (BASE_VERSION, 'before_bandpass_init_1'):
        if flag_version_exists(vis, v):
            return v
    return None


def run_census(ctx, vis, mode='report', outdir=None, flagversion='auto', persist=True):
    """The rfi_census step (and ``synphly census``, read-only). Never raises: an error is a warning."""
    outdir = outdir or os.path.join(ctx.paths.working_directory, 'rfi_census')
    saved = False
    try:
        if mode == 'apply':
            base = resolve_flagversion(vis, 'auto')
            if base:      # a re-run: start again from the pre-census (pre-calibration) flags
                log.info(f"RFI census: restoring the flags of '{base}' before the census.")
                flagmanager(vis=vis, mode='restore', versionname=base)
            save_flag_version(vis, BASE_VERSION, 'Flags before the RFI census.')
            saved = True
            fv = None
        else:
            fv = resolve_flagversion(vis, flagversion)
        log.info(f"RFI census ({mode}) of {os.path.basename(vis)}"
                 + (f" with the flags of '{fv}'" if fv else '') + ' ...')
        res = compute_census(ctx, vis, fv)
        res['mode'] = mode
        if mode == 'apply':
            if res['safety_valve']:
                msg = ("RFI census: more than half of the spws would be masked or dropped; nothing applied "
                       "(check rfi_census/channel_maps.txt).")
                log.warning(msg)
                ctx.warnings.append(msg)
            elif _apply(vis, res):
                res['applied'] = True
                for i in (1, 2):
                    v = f'before_bandpass_init_{i}'
                    if flag_version_exists(vis, v):
                        log.info(f"RFI census: deleting the flag version '{v}' (it holds the pre-census flags).")
                        flagmanager(vis=vis, mode='delete', versionname=v)
        paths = write_outputs(res, outdir)
        res['files'] = paths
        log.info(f"RFI census: {_summary(res)}. Report: {paths['maps']}; suggested mask: {paths['mask']}")
        for s, v in res['spws'].items():
            if v['verdict'] in ('mask', 'hopeless') and not res['applied']:
                log.warning(f"RFI census: spw {s} is at risk ({v['verdict']}; {v['risk']:.0%} of its solve channels "
                            f"contaminated on a calibrator). See {paths['mask']}.")
        if persist:
            res = dict(res)
            res.pop('maps', None)
            ctx.rfi_census = res
        return res
    except Exception as e:
        msg = f"RFI census failed ({type(e).__name__}: {e}); no census."
        log.warning(msg)
        ctx.warnings.append(msg)
        if saved:
            try:
                flagmanager(vis=vis, mode='restore', versionname=BASE_VERSION)
            except Exception as e2:
                log.error(f"RFI census: could not restore '{BASE_VERSION}' ({e2}).")
        return None
