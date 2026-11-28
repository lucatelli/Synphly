"""
synphly.plotting.bootstrap_breakdown
====================================
Diagnostic only: the per-spw bootstrapped flux density of a phase calibrator, broken down per antenna and per scan,
from the amplitude gain table that fluxscale uses (``allcal_ap_short``). Nothing is solved or applied.

The transfer fields are solved against a 1 Jy model and the flux calibrator against its true model, so per antenna
and spw the bootstrapped flux is P_target / P_ref with P = |g|^2 (the median over time of the mean of the two
polarisations). This is what fluxscale averages over antennas; the breakdown shows whether a spectral feature
(e.g. a slope inside a baseband) is common to all antennas and scans (in the sky or common to the system) or
comes from a subset of antennas or scans (instrumental).

compute_breakdown(field_id, antenna, spw, scan, time, cparam, flag, ref_field, target_field, spw_freq_hz,
                  baseband_of_spw=None) -> dict
plot_bootstrap_breakdown(bd, outfile, title='', model=None, antenna_names=None) -> outfile
"""
from __future__ import annotations

import logging

import warnings

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

from .fluxes import log_flux_axis

log = logging.getLogger(__name__)


def _power(cparam, flag):
    """|g|^2 per row: mean of the unflagged polarisations of |CPARAM|^2. cparam/flag: (npol, 1, nrow)."""
    c = np.asarray(cparam)
    f = np.asarray(flag, dtype=bool)
    if c.ndim == 3:
        c, f = c[:, 0, :], f[:, 0, :]
    p = np.where(f, np.nan, np.abs(c) ** 2)
    n = np.isfinite(p).sum(axis=0)
    return np.where(n > 0, np.nansum(p, axis=0) / np.maximum(n, 1), np.nan)


def _median_by(keys, vals):
    ok = np.isfinite(vals)
    keys, vals = keys[:, ok], vals[ok]
    if vals.size == 0:
        return {}
    order = np.lexsort(keys[::-1])
    k, v = keys[:, order], vals[order]
    brk = np.r_[True, np.any(k[:, 1:] != k[:, :-1], axis=0)]
    starts = np.flatnonzero(brk)
    ends = np.r_[starts[1:], len(v)]
    return {tuple(int(x) for x in k[:, s]): float(np.median(v[s:e])) for s, e in zip(starts, ends)}


def _slope_pct_per_ghz(freq_ghz, flux):
    ok = np.isfinite(flux) & (flux > 0)
    if ok.sum() < 3:
        return np.nan
    m = np.mean(flux[ok])
    return float(100 * np.polyfit(freq_ghz[ok] - freq_ghz[ok].mean(), flux[ok], 1)[0] / m)


def compute_breakdown(field_id, antenna, spw, scan, time, cparam, flag, ref_field, target_field, spw_freq_hz,
                      baseband_of_spw=None):
    """
    Per-antenna and per-scan bootstrapped flux of ``target_field`` relative to ``ref_field``.

    Returns {'spws', 'freq_hz', 'antennas', 'per_antenna' (nant x nspw, Jy), 'scans', 'scan_time',
    'per_scan' (nscan x nspw, Jy, each scan against the all-time reference gains), 'median' (nspw),
    'basebands' {name: spw indices}, 'slope_antenna' (nant x nbb, %/GHz), 'slope_scan' (nscan x nbb)}.
    """
    field_id, antenna, spw = (np.asarray(x).astype(np.int64) for x in (field_id, antenna, spw))
    scan, time = np.asarray(scan).astype(np.int64), np.asarray(time, dtype=float)
    P = _power(cparam, flag)
    ref = field_id == int(ref_field)
    tgt = field_id == int(target_field)
    p_ref = _median_by(np.vstack([antenna[ref], spw[ref]]), P[ref])
    p_tgt = _median_by(np.vstack([antenna[tgt], spw[tgt]]), P[tgt])
    p_tgt_scan = _median_by(np.vstack([scan[tgt], antenna[tgt], spw[tgt]]), P[tgt])

    spws = np.array(sorted(set(s for _, s in p_tgt) & set(s for _, s in p_ref)), dtype=int)
    freq = np.asarray(spw_freq_hz, dtype=float)[spws]
    order = np.argsort(freq)
    spws, freq = spws[order], freq[order]
    ants = np.array(sorted(set(a for a, _ in p_tgt)), dtype=int)
    scans = np.array(sorted(set(s for s, _, _ in p_tgt_scan)), dtype=int)

    def ratio(pt, a, s):
        r = p_ref.get((a, s))
        return pt / r if (pt is not None and r is not None and r > 0) else np.nan

    per_ant = np.array([[ratio(p_tgt.get((a, s)), a, s) for s in spws] for a in ants])
    with warnings.catch_warnings():     # band switching: a scan has no data in the other bands' spws (NaN)
        warnings.simplefilter('ignore', RuntimeWarning)
        per_scan = np.array([[np.nanmedian([ratio(p_tgt_scan.get((sc, a, s)), a, s) for a in ants] or [np.nan])
                              for s in spws] for sc in scans]) if scans.size else np.zeros((0, spws.size))
    scan_time = np.array([np.median(time[tgt & (scan == sc)]) for sc in scans])
    with np.errstate(all='ignore'):
        med = np.nanmedian(per_ant, axis=0) if per_ant.size else np.full(spws.size, np.nan)

    bbs = {}
    for j, s in enumerate(spws):
        bbs.setdefault((baseband_of_spw or {}).get(int(s), 'all'), []).append(j)
    fg = freq / 1e9
    slope_ant = np.array([[_slope_pct_per_ghz(fg[idx], row[idx]) for idx in bbs.values()] for row in per_ant])
    slope_scan = np.array([[_slope_pct_per_ghz(fg[idx], row[idx]) for idx in bbs.values()] for row in per_scan])
    return {'spws': spws, 'freq_hz': freq, 'antennas': ants, 'per_antenna': per_ant, 'scans': scans,
            'scan_time': scan_time, 'per_scan': per_scan, 'median': med, 'basebands': bbs,
            'slope_antenna': slope_ant, 'slope_scan': slope_scan,
            'slope_median': np.array([_slope_pct_per_ghz(fg[idx], med[idx]) for idx in bbs.values()])}


def plot_bootstrap_breakdown(bd, outfile, title='', model=None, antenna_names=None):
    """
    Four panels: per-antenna spectra (grey) with their median, per-scan spectra (coloured by time), and the slope
    inside each baseband per antenna (heat map) and per scan. ``model``: callable S(freq_hz) (e.g. the fluxboot
    fit) drawn for reference. Writes outfile (and a .png next to a .pdf). Returns outfile.
    """
    f = bd['freq_hz'] / 1e9
    bbn = list(bd['basebands'])
    fig = plt.figure(figsize=(14, 9.5))
    gs = fig.add_gridspec(2, 2, width_ratios=[2.2, 1], hspace=0.28, wspace=0.18)
    ax_a = fig.add_subplot(gs[0, 0])
    ax_s = fig.add_subplot(gs[1, 0], sharex=ax_a)
    ax_ha = fig.add_subplot(gs[0, 1])
    ax_hs = fig.add_subplot(gs[1, 1])
    try:
        spans = []
        for name, idx in bd['basebands'].items():
            spans.append((name, f[idx].min() - 0.064, f[idx].max() + 0.064))
        spans.sort(key=lambda t: t[1])
        for j, (name, lo, hi) in enumerate(spans):
            for a in (ax_a, ax_s):
                a.axvspan(lo, hi, color='0.5', alpha=0.08 if j % 2 == 0 else 0.0, lw=0)
            ax_a.text((lo + hi) / 2, 0.98, name, transform=ax_a.get_xaxis_transform(), ha='center', va='top',
                      fontsize=8, color='0.35')

        for row in bd['per_antenna']:
            ax_a.plot(f, row, '-', color='0.55', lw=0.6, alpha=0.6)
        ax_a.plot(f, bd['median'], 'o-', color='C0', ms=3, lw=1.4, label='median over antennas', zorder=4)
        if model is not None:
            ff = np.linspace(bd['freq_hz'].min(), bd['freq_hz'].max(), 300)
            ax_a.plot(ff / 1e9, model(ff), '--', color='k', lw=1.1, label='fluxboot model', zorder=5)
        ax_a.set_ylabel('bootstrapped flux [Jy]')
        ax_a.set_title(f"per antenna ({len(bd['antennas'])}, grey)", fontsize=9)
        med = np.asarray(bd['median'], dtype=float)
        good = np.isfinite(med) & (med > 0)
        if good.any():
            pa = np.asarray(bd['per_antenna'], dtype=float)
            pa = pa[np.isfinite(pa) & (pa > 0)]
            lo, hi = np.percentile(pa, [2, 98]) if pa.size else (med[good].min(), med[good].max())
            log_flux_axis(ax_a, min(lo, med[good].min()) * 0.97, max(hi, med[good].max()) * 1.03, 0, 0)
        else:
            ax_a.set_yscale('log')
        ax_a.legend(fontsize=8, loc='lower left')
        ax_a.grid(alpha=0.3)

        if bd['per_scan'].size:
            t = bd['scan_time']
            cmap = plt.colormaps['viridis']
            tn = (t - t.min()) / max(np.ptp(t), 1)
            for row, sc, c in zip(bd['per_scan'], bd['scans'], tn):
                ax_s.plot(f, row, 'o-', ms=2.5, lw=0.8, color=cmap(c), label=f'scan {sc}')
            if len(bd['scans']) <= 12:
                ax_s.legend(fontsize=7, ncol=2, loc='lower left')
        ps = np.asarray(bd['per_scan'], dtype=float)
        ps = ps[np.isfinite(ps) & (ps > 0)]
        if ps.size:
            log_flux_axis(ax_s, ps.min() * 0.97, ps.max() * 1.03, 0, 0)
        ax_s.set_ylabel('bootstrapped flux [Jy]')
        ax_s.set_xlabel('Frequency [GHz]')
        ax_s.set_title('per phase-calibrator scan (median over antennas; colour = time)', fontsize=9)
        ax_s.grid(alpha=0.3)

        def heat(ax, data, ylabels, ttl):
            v = np.nanmax(np.abs(data)) if np.isfinite(data).any() else 1.0
            im = ax.imshow(data, aspect='auto', cmap='RdBu_r', vmin=-v, vmax=v, interpolation='nearest')
            ax.set_xticks(range(len(bbn)))
            ax.set_xticklabels(bbn, fontsize=8)
            step = max(1, len(ylabels) // 30)
            ax.set_yticks(range(0, len(ylabels), step))
            ax.set_yticklabels([ylabels[k] for k in range(0, len(ylabels), step)], fontsize=6)
            ax.set_title(ttl, fontsize=9)
            fig.colorbar(im, ax=ax, label='slope inside baseband [%/GHz]', shrink=0.85)

        names = [str(antenna_names[a]) if antenna_names is not None and a < len(antenna_names) else str(a)
                 for a in bd['antennas']]
        heat(ax_ha, bd['slope_antenna'], names, 'slope per antenna')
        heat(ax_hs, bd['slope_scan'], [f'scan {s}' for s in bd['scans']], 'slope per scan')
        med = ', '.join(f'{n} {s:+.1f}' for n, s in zip(bbn, bd['slope_median']))
        fig.suptitle(f"{title}\nmedian slope inside each baseband [%/GHz]: {med}", fontsize=10)
        fig.savefig(outfile, dpi=170, bbox_inches='tight')
        if outfile.lower().endswith('.pdf'):
            fig.savefig(outfile[:-4] + '.png', dpi=120, bbox_inches='tight')
    finally:
        plt.close(fig)
    log.info("  Saved: %s", outfile)
    return outfile


def plot_phase_transfer(s, outfile, title=''):
    """Phase-transfer diagnostic (synphly.calib.phasetransfer.summarize result): the residual phase between
    calibrator visits per spw with the fit sigma = s nu, and the coherence (upper limit and target estimate)."""
    from ..calib.phasetransfer import KOLMOGOROV_TARGET_SCALE as K
    f = np.asarray(s['freq_ghz'])
    sig = np.asarray(s['sigma_deg'])
    ff = np.linspace(f.min(), f.max(), 200)
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(10, 7.5), sharex=True, gridspec_kw={'hspace': 0.08})
    try:
        sat = bool(s.get('saturated'))
        a1.plot(f, sig, 'o', ms=3.5, color='C0', label='held-out calibrator scan (per spw)')
        bad = np.isin(np.asarray(s['spw']), s.get('outlier_spws', []))
        if bad.any():
            a1.plot(f[bad], sig[bad], 'o', ms=6, mfc='none', color='C3',
                    label=f"outlier spws {s['outlier_spws']} (not used)")
        if not sat:
            a1.plot(ff, s['deg_per_ghz'] * ff, '-', color='C0', lw=1, label=f"fit {s['deg_per_ghz']:.2f} deg/GHz")
            a1.plot(ff, K * s['deg_per_ghz'] * ff, '--', color='C1', lw=1.2,
                    label=f'target estimate (x{K:.2f}, half the gap)')
        else:
            a1.axhline(103.9, color='C3', lw=0.8, ls=':', label='fully random phases (104 deg)')
        a1.set_ylabel('baseline residual phase rms [deg]')
        a1.grid(alpha=0.3)
        a1.legend(fontsize=8)
        a1.set_title(title, fontsize=10)
        if 'coherence_direct' in s:
            a2.plot(f, s['coherence_direct'], 's', ms=3, color='C2', label='held-out scan, measured <cos>')
        a2.plot(f, s['coherence'], 'o', ms=3.5, color='C0', mfc='none' if sat else 'C0',
                label='held-out scan, exp(-sigma^2/2)' + (' (not valid: saturated)' if sat else ''))
        if not sat:
            a2.plot(ff, np.exp(-np.radians(K * s['deg_per_ghz'] * ff) ** 2 / 2), '--', color='C1', lw=1.2,
                    label='target estimate')
        a2.axhline(1, color='k', lw=0.7)
        a2.set_ylabel('expected coherence\n(target amplitude factor)')
        a2.set_xlabel('Frequency [GHz]')
        a2.grid(alpha=0.3)
        a2.legend(fontsize=8, loc='lower left')
        if sat:
            a2.set_ylim(0, 1.05)
            a2.text(0.5, 0.7, 'SATURATED: phases close to random between calibrator visits.\n'
                              'Phase referencing has largely failed: self-calibration required.',
                    transform=a2.transAxes, ha='center', fontsize=10, color='C3')
        else:
            a2.text(0.99, 0.04, f"spectral-index bias: target {s['target_alpha_bias']:+.3f}, "
                                f"upper limit {s['alpha_bias']:+.3f}", transform=a2.transAxes, ha='right', fontsize=9)
        fig.savefig(outfile, dpi=170, bbox_inches='tight')
        if outfile.lower().endswith('.pdf'):
            fig.savefig(outfile[:-4] + '.png', dpi=120, bbox_inches='tight')
    finally:
        plt.close(fig)
    log.info("  Saved: %s", outfile)
    return outfile
