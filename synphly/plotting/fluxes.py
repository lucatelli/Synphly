"""
synphly.plotting.fluxes
=======================
Flux-density plots from setjy / fluxscale results.

plot_setjy_model(freqs_ghz, fluxes_jy, source_name, outfile)
    Port of the inline block in v0.5 calibrate.flux_scale_setjy.
plot_bootstrap_fluxes(fluxdict, field_names_by_id, outfile, spw_freqs_hz=None)
    Port of the block in v0.5 calibrate.cal_phases_amplitudes, fixing bug 3
    (03_known_issues): iterates over the real field-ID keys of the dict.
spw_fluxes_from_dict(fluxdict) -> {field_id: {...}}
"""

import logging

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

from ..calib.spectral import spw_fluxes_from_dict  # noqa: F401  (re-exported)

log = logging.getLogger(__name__)


def log_flux_axis(ax, lo, hi, pad_lo=0.06, pad_hi=0.06):
    """Log y axis for flux densities between lo and hi (> 0), padded by a fraction of the log range, with plain
    tick labels (also over a short range such as 2.1-2.6 Jy, where a log axis would label no decade)."""
    from matplotlib.ticker import FuncFormatter, LogLocator, MaxNLocator, NullFormatter
    ax.set_yscale('log')
    if not (np.isfinite(lo) and np.isfinite(hi) and 0 < lo <= hi):
        return
    span = max(np.log10(hi / lo), 0.01)
    ax.set_ylim(lo / 10 ** (pad_lo * span), hi * 10 ** (pad_hi * span))
    fmt = FuncFormatter(lambda v, _: f'{v:.4g}')
    if span < 0.7:          # less than a factor ~5: linear-spaced ticks read better than decade ticks
        ax.yaxis.set_major_locator(MaxNLocator(nbins=6))
    else:
        ax.yaxis.set_major_locator(LogLocator(base=10, subs=(1.0, 2.0, 5.0)))
    ax.yaxis.set_major_formatter(fmt)
    ax.yaxis.set_minor_formatter(NullFormatter())


def _positive(*arrays):
    a = np.concatenate([np.ravel(np.asarray(x, dtype=float)) for x in arrays])
    return a[np.isfinite(a) & (a > 0)]


def plot_setjy_model(freqs_ghz, fluxes_jy, source_name, outfile):
    """Model flux density per SPW vs frequency (setjy).  Returns outfile."""
    fig = plt.figure(figsize=(8, 5))
    try:
        plt.plot(np.asarray(freqs_ghz), np.asarray(fluxes_jy), 'o', color='black')
        plt.xlabel('Frequency [GHz]')
        plt.ylabel(f"Flux Density {source_name} [Jy]")
        plt.grid()
        plt.title('Flux density from setjy model')
        plt.savefig(outfile, dpi=600)
    finally:
        plt.close(fig)
    log.info("  Saved: %s", outfile)
    return outfile


def _field_name(fid, field_names_by_id, entry):
    if isinstance(field_names_by_id, dict):
        name = field_names_by_id.get(fid, field_names_by_id.get(str(fid)))
    elif field_names_by_id is not None and 0 <= int(fid) < len(field_names_by_id):
        name = field_names_by_id[int(fid)]
    else:
        name = None
    if name is None and isinstance(entry, dict):
        name = entry.get('fieldName')
    return str(name) if name is not None else f'field {fid}'


def plot_bootstrap_fluxes(fluxdict, field_names_by_id, outfile, spw_freqs_hz=None,
                          title='Flux Density Bootstrap For Phase Calibrators from Fluxscale',
                          logy=True):
    """
    Bootstrapped per-SPW flux densities (with errors) vs frequency for every
    field in a fluxscale (or setjy standard='fluxscale') result, plus the
    fitted spectrum when present.  Legend label: "name (ID)".

    spw_freqs_hz: per-SPW frequencies; defaults to fluxdict['freq'] (present
    in fluxscale results).  Returns outfile, or None if nothing to plot.
    """
    per_field = spw_fluxes_from_dict(fluxdict)
    freqs = spw_freqs_hz if spw_freqs_hz is not None else fluxdict.get('freq')
    if freqs is None:
        raise ValueError("No SPW frequencies: pass spw_freqs_hz or a fluxscale dict "
                         "with a 'freq' entry.")
    freqs = np.asarray(freqs, dtype=float)
    if not any(v['flux'].size for v in per_field.values()):
        log.warning("No valid bootstrap fluxes to plot for %s", outfile)
        return None

    cmap = plt.colormaps['tab10']
    fig, ax = plt.subplots(figsize=(8, 5))
    try:
        for i, (fid, v) in enumerate(per_field.items()):
            if v['flux'].size == 0:
                continue
            color = cmap(i % 10) if len(per_field) <= 10 else \
                plt.colormaps['viridis'](i / max(len(per_field) - 1, 1))
            label = f"{_field_name(fid, field_names_by_id, v['entry'])} ({fid})"
            x = freqs[v['spw']] / 1e9
            yerr = np.where(np.isfinite(v['err']), v['err'], 0.0)
            ax.errorbar(x, v['flux'], yerr=yerr, fmt='o', ms=4, color=color,
                        capsize=2, lw=0.8, label=label)
            if v['fit'] is not None and np.isfinite(v['fit'][0]):
                fitf, fite, fref, spidx = v['fit']
                xx = np.linspace(x.min(), x.max(), 50) if x.size > 1 else x
                if spidx.size > 1 and np.isfinite(fref) and fref > 0:
                    lr = np.log10(xx * 1e9 / fref)
                    yy = fitf * 10 ** sum(c * lr ** (k + 1)
                                          for k, c in enumerate(spidx[1:]))
                else:
                    yy = np.full_like(xx, fitf)
                ax.plot(xx, yy, '-', color=color, lw=1.2, alpha=0.8)
                if np.isfinite(fite) and spidx.size <= 1:
                    ax.axhspan(fitf - fite, fitf + fite, color=color, alpha=0.08, lw=0)
        ax.set_xlabel('Frequency [GHz]')
        ax.set_ylabel('Flux Density [Jy]')
        ax.grid(True, alpha=0.4)
        ax.legend(fontsize=8)
        ax.set_title(title + '\n(points: per-SPW fluxscale; line: fitted spectrum)',
                     fontsize=10)
        if logy:
            ax.set_yscale('log')
        fig.savefig(outfile, dpi=300, bbox_inches='tight')
    finally:
        plt.close(fig)
    log.info("  Saved: %s", outfile)
    return outfile


def _log_poly_model(freq_hz, S0, reffreq_hz, spix):
    x = np.log10(np.asarray(freq_hz, dtype=float) / reffreq_hz)
    return S0 * 10 ** sum(c * x ** (k + 1) for k, c in enumerate(spix))


def _baseband_spans(freq_ghz, spw, baseband_of_spw):
    """[(label, lo_GHz, hi_GHz, mask)] of the basebands, sorted by frequency."""
    if not baseband_of_spw:
        return []
    bbs = np.array([baseband_of_spw.get(int(s), '') for s in spw], dtype=object)
    out = []
    for lab in set(b for b in bbs if b):
        sel = bbs == lab
        out.append((lab, freq_ghz[sel].min() - 0.064, freq_ghz[sel].max() + 0.064, sel))
    return sorted(out, key=lambda t: t[1])


def _model_obs(fit, freq_hz):
    """The fit through the fluxes (with the opacity term when the fit has one)."""
    return fit.model_obs(freq_hz) if hasattr(fit, 'model_obs') else fit.model(freq_hz)


def _diagnostics_text(fit, decorrelation=None, bb_offsets=None, source=''):
    from ..calib.spectral import LN10
    L = [f"fitted source: '{source}'" if source else 'fit',
         f"order {fit.order}   ref {fit.reffreq_hz / 1e9:.4f} GHz",
         f"S0 = {fit.S0:.4f} +/- {fit.S0_err:.4f} Jy",
         'log10 S = c0 + c1 x + c2 x^2 ...,  x = log10(nu/nu0)']
    for k in range(1, fit.order + 1):
        L.append(f"  c{k} (spix[{k - 1}]) = {fit.coeffs[k]:+.4f} +/- {np.sqrt(fit.cov[k, k]):.4f}")
    L += [f"chi2_red = {fit.chi2_red:.2f}  (dof {fit.dof})",
          f"rms resid = {100 * np.sqrt(np.mean((fit.flux[fit.used] / _model_obs(fit, fit.freq_hz[fit.used]) - 1) ** 2)):.2f} %",
          f"spws fitted {int(fit.used.sum())}/{len(fit.spw)}"]
    o = getattr(fit, 'opacity', None) or {}
    if 'beta' in o or o.get('reason'):
        L += ['', 'opacity term exp(-beta tau_applied):' + ('  APPLIED' if o.get('applied') else '')]
        if 'beta' in o:
            L += [f"  beta = {o['beta']:+.3f} +/- {o['beta_err']:.3f}, x = beta/dAM = {o['x']:+.2f}",
                  f"  dAM = {o['dairmass']:+.2f}; BIC {o['bic_without']:.1f} (order {o['order_without']}) -> "
                  f"{o['bic_with']:.1f} (order {o['order_with']} + term)"]
        if not o.get('applied'):
            L += [f"  not used: {o.get('reason')}"]
    L += ['', 'order scan:', '  k  chi2_red      BIC']
    for k, v in sorted(fit.order_scan.items()):
        L.append(f"  {k}  {v['chi2_red']:8.2f} {v['bic']:8.1f}" + ('  <-' if k == fit.order else ''))
    if fit.clipped_spws:
        L += ['', f"clipped spws: {fit.clipped_spws}"]
    if getattr(fit, 'tsys_excluded', None):
        L += [f"Tsys-excess spws (left out): {fit.tsys_excluded}"]
    if fit.rejected_spws:
        L += [f"rejected spws (SNR/nsol/-1): {fit.rejected_spws}"]
    if bb_offsets:
        L += ['', 'baseband offsets (free level):']
        for lab, (off, err) in bb_offsets.items():
            L.append(f"  {lab}: {100 * off:+.2f} +/- {100 * err:.2f} %")
    if decorrelation:
        d = decorrelation
        L += ['', 'long-solve decorrelation (inf/short):',
              f"  median {d['ratio_median']:.3f} [{d['ratio_min']:.2f}-{d['ratio_max']:.2f}]",
              f"  ln R = k nu^2, k = {d['k_nu2_per_GHz2']:.2e} GHz^-2",
              f"  excess phase rms ~{d.get('excess_phase_rms_deg', float('nan')):.0f} deg ({d['verdict']})",
              "  affects the 'inf' solve only" + (" (not this fit)" if source == 'short' else '')]
    if fit.warnings:
        L += ['', 'warnings:'] + [f"  {w}" for w in fit.warnings]
    return '\n'.join(L)


def plot_fluxboot_fit(fit, outfile, title='', alt_points=None, alt_is_inf=True, fluxscale_fit=None,
                      baseband_of_spw=None, decorrelation=None, bb_offsets=None, source='', png=True,
                      band_fits=None, band_fits_applied=False):
    """
    Diagnostic figure of the fluxboot fit of one field (synphly.calib.spectral.SpectralFit).

    1. per-spw fluxscale fluxes (filled: fitted, open red: clipped / rejected), the fit with its 1-sigma band and,
       dashed, fluxscale's own fit (fluxscale_fit = (fitFluxd, fitRefFreq_Hz, spidx));
    2. fractional residuals (S - model)/model: the per-spw scale steps that the fluxscale table would apply on
       top of the smooth model; per-baseband mean residual as horizontal bars;
    3. R = S_inf / S_short per spw (alt_points = (spw, freq_hz, flux, err) of the other fluxscale result;
       alt_is_inf: the alternative is the inf one) with exp(k nu^2) from ``decorrelation``;
    right: text with the fit parameters, order scan, clipped spws, baseband offsets and decorrelation verdict.
    band_fits: {band: SpectralFit} of each receiver band alone (several bands in one MS), drawn dashed over their
    band; band_fits_applied: True (fluxboot_band_mode = 'per_band': all applied, the joint fit a reference) or the
    bands whose own model is applied (the per-band fallback of a joint fit).
    Writes outfile (and a .png next to a .pdf when png=True). Returns outfile.
    """
    f = fit.freq_hz / 1e9
    ff = np.linspace(fit.freq_hz.min(), fit.freq_hz.max(), 400)
    model, merr = _model_obs(fit, ff), fit.model_err(ff)
    has_opac = getattr(fit, 'tau', None) is not None
    if has_opac:
        merr = merr * model / fit.model(ff)
    err = np.where(np.isfinite(fit.err), fit.err, 0.0)
    u = fit.used
    nu_ok = (fit.flux > 0)
    spans = _baseband_spans(f, fit.spw, baseband_of_spw)
    has_ratio = alt_points is not None
    nrow = 3 if has_ratio else 2
    fig = plt.figure(figsize=(13, 9 if has_ratio else 7))
    gs = fig.add_gridspec(nrow, 2, width_ratios=[3.2, 1], height_ratios=[3, 1.4, 1.4][:nrow],
                          hspace=0.06, wspace=0.03)
    ax = fig.add_subplot(gs[0, 0])
    axr = fig.add_subplot(gs[1, 0], sharex=ax)
    axd = fig.add_subplot(gs[2, 0], sharex=ax) if has_ratio else None
    axt = fig.add_subplot(gs[:, 1])
    try:
        for j, (lab, lo, hi, _) in enumerate(spans):
            for a in [x for x in (ax, axr, axd) if x is not None]:
                a.axvspan(lo, hi, color='0.5', alpha=0.08 if j % 2 == 0 else 0.0, lw=0)
            ax.text((lo + hi) / 2, 0.98, lab, transform=ax.get_xaxis_transform(), ha='center', va='top',
                    fontsize=8 if len(spans) <= 6 else 6, color='0.35', rotation=0 if len(spans) <= 6 else 90)

        # 1. fit
        ax.errorbar(f[u], fit.flux[u], yerr=err[u], fmt='o', ms=3.5, color='C0', lw=0.8, capsize=1.5,
                    label='per-spw fluxscale (fitted)', zorder=3)
        tsx = np.isin(fit.spw, getattr(fit, 'tsys_excluded', []))
        bad = ~u & nu_ok & ~tsx
        if tsx.any():
            ax.errorbar(f[tsx], fit.flux[tsx], yerr=err[tsx], fmt='D', ms=5, mfc='none', color='C1', lw=0.8,
                        capsize=1.5, label='left out: Tsys excess (switched power)', zorder=3)
        if bad.any():
            ax.errorbar(f[bad], fit.flux[bad], yerr=err[bad], fmt='o', ms=5, mfc='none', color='C3', lw=0.8,
                        capsize=1.5, label='clipped / rejected', zorder=3)
        applied = set(band_fits or ()) if band_fits_applied is True else set(band_fits_applied or ())
        joint = ('joint fit (reference)' if applied == set(band_fits or ()) else 'joint fit') if band_fits \
            else 'fluxboot fit'
        if applied and applied != set(band_fits or ()):
            joint += f" (not on {', '.join(sorted(applied))})"
        ax.plot(ff / 1e9, model, '-', color='k', lw=1.4,
                label=(f'{joint}, order {fit.order}' + (' + opacity term' if has_opac else '') +
                       f': S0 = {fit.S0:.4f} $\\pm$ {fit.S0_err:.4f} Jy'), zorder=4)
        if has_opac:
            ax.plot(ff / 1e9, fit.model(ff), '--', color='C3', lw=1.4, zorder=4,
                    label=f"model set (opacity term removed, $\\beta$ = {fit.beta:.2f} $\\pm$ {fit.beta_err:.2f})")
        seen = set()
        for b, fb_ in (band_fits or {}).items():
            fb_f = np.linspace(fb_.freq_hz.min(), fb_.freq_hz.max(), 100)
            on = b in applied
            lab = 'per-band model (applied)' if on else 'per-band fit (check)'
            ax.plot(fb_f / 1e9, fb_.model(fb_f), '--', color='C2' if on else '0.45', lw=1.6 if on else 1.0,
                    zorder=5, label=None if lab in seen else lab)
            seen.add(lab)
            ax.text(np.sqrt(fb_.freq_hz.min() * fb_.freq_hz.max()) / 1e9, 0.04,
                    f"{b}: order {fb_.order}{' (applied)' if on else ''}", transform=ax.get_xaxis_transform(),
                    ha='center', fontsize=7.5, color='C2' if on else '0.35')
        if fit.freq_hz.max() > 3 * fit.freq_hz.min():
            from matplotlib.ticker import FuncFormatter
            ax.set_xscale('log')     # (shared by the panels below) plain GHz labels, also on the minor ticks
            ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: f'{v:.4g}'))
            ax.xaxis.set_minor_formatter(FuncFormatter(lambda v, _: f'{v:.4g}' if
                                                       round(v / 10 ** np.floor(np.log10(v))) in (2, 3, 5) else ''))
        ax.fill_between(ff / 1e9, model - merr, model + merr, color='k', alpha=0.18, lw=0, zorder=2)
        if fluxscale_fit is not None and np.isfinite(fluxscale_fit[0]):
            S0, ref, spidx = fluxscale_fit
            spix = np.atleast_1d(spidx)[1:]
            ax.plot(ff / 1e9, _log_poly_model(ff, S0, ref, spix), '--', color='C1', lw=1.1,
                    label=f'CASA fluxscale fit: S0 = {S0:.4f} Jy, spix = {np.round(spix, 3).tolist()}', zorder=4)
        top = fit.model(ff) if has_opac else model
        # log flux axis; a lower error bar below zero (or far below the points) does not set the limit
        pts = _positive(fit.flux[nu_ok], model)
        if pts.size:
            floor = 0.5 * pts.min()
            lo_y = max(np.min(_positive(fit.flux[nu_ok] - err[nu_ok], model - merr), initial=pts.min()), floor)
            hi_y = np.max(_positive(fit.flux[nu_ok] + err[nu_ok], model + merr, top))
            log_flux_axis(ax, lo_y, hi_y, pad_lo=0.08, pad_hi=0.25)
        else:
            ax.set_yscale('log')
        ax.set_ylabel('Flux density [Jy]')
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=7.5, loc='upper right' if band_fits else 'lower left')
        ax.set_title(title, fontsize=10)
        ax.tick_params(which='both', labelbottom=False)

        # 2. residuals
        mod_pts = np.where(nu_ok, _model_obs(fit, np.where(fit.freq_hz > 0, fit.freq_hz, 1.0)), np.nan)
        resid = 100 * (fit.flux / mod_pts - 1)
        rerr = 100 * err / mod_pts
        axr.axhline(0, color='k', lw=0.8)
        axr.errorbar(f[u], resid[u], yerr=rerr[u], fmt='o', ms=3, color='C0', lw=0.7, capsize=1)
        if bad.any():
            axr.errorbar(f[bad], resid[bad], yerr=rerr[bad], fmt='o', ms=4, mfc='none', color='C3', lw=0.7,
                         capsize=1)
        for lab, lo, hi, sel in spans:
            m = sel & u
            if m.any():
                axr.hlines(np.mean(resid[m]), lo, hi, color='C2', lw=1.5)
        axr.set_ylabel('(S$-$model)/model [%]', fontsize=8)
        axr.grid(True, alpha=0.3)
        if axd is not None:
            axr.tick_params(which='both', labelbottom=False)
        else:
            axr.set_xlabel('Frequency [GHz]')

        # 3. decorrelation
        if axd is not None:
            aspw, afreq, aflux, _ = (np.asarray(a) for a in alt_points)
            common, ia, ib = np.intersect1d(fit.spw, aspw.astype(int), return_indices=True)
            ok = fit.flux[ia] > 0
            R = aflux[ib] / fit.flux[ia] if alt_is_inf else fit.flux[ia] / aflux[ib]
            axd.axhline(1, color='k', lw=0.8)
            axd.plot(f[ia][ok], R[ok], 's', ms=3, color='C4', label='S$_{inf}$ / S$_{short}$ per spw')
            if decorrelation and np.isfinite(decorrelation.get('k_nu2_per_GHz2', np.nan)) and ok.sum() > 2:
                # ln R = a + k nu^2 (refit the offset for the curve)
                nu2 = f[ia][ok] ** 2
                k = decorrelation['k_nu2_per_GHz2']
                a0 = np.mean(np.log(R[ok]) - k * nu2)
                axd.plot(ff / 1e9, np.exp(a0 + k * (ff / 1e9) ** 2), '-', color='C4', lw=1,
                         label=f"exp(a + k$\\nu^2$), k = {k:.2e} GHz$^{{-2}}$ ({decorrelation['verdict']})")
            axd.set_ylabel('inf / short', fontsize=8)
            axd.set_xlabel('Frequency [GHz]')
            axd.grid(True, alpha=0.3)
            axd.legend(fontsize=7, loc='upper left')

        fpos = fit.freq_hz[np.isfinite(fit.freq_hz) & (fit.freq_hz > 0)] / 1e9
        if fpos.size:
            pad = 1.06 if fpos.max() > 3 * fpos.min() else 1.0
            lo_x, hi_x = (fpos.min() / pad, fpos.max() * pad) if pad > 1 else (fpos.min() - 0.1, fpos.max() + 0.1)
            ax.set_xlim(lo_x, hi_x)
        axt.axis('off')
        text = _diagnostics_text(fit, decorrelation, bb_offsets, source)
        if band_fits:
            text += '\n\nreceiver bands (own fit; median resid vs joint):'
            for b, fb_ in band_fits.items():
                sel = np.isin(fit.spw, fb_.spw[fb_.used])
                r = np.median(fit.flux[sel] / _model_obs(fit, fit.freq_hz[sel]) - 1) if sel.any() else np.nan
                text += (f"\n  {b}: order {fb_.order}, S({fb_.reffreq_hz / 1e9:.2f} GHz) = {fb_.S0:.3f} Jy, "
                         f"{100 * r:+.1f} %{'  APPLIED' if b in applied else ''}")
        axt.text(0.03, 0.99, text, va='top', ha='left',
                 family='monospace', fontsize=7.3, transform=axt.transAxes)
        fig.savefig(outfile, dpi=200, bbox_inches='tight')
        if png and outfile.lower().endswith('.pdf'):
            fig.savefig(outfile[:-4] + '.png', dpi=130, bbox_inches='tight')
    finally:
        plt.close(fig)
    log.info("  Saved: %s", outfile)
    return outfile
