"""
Fluxboot mode of the flux bootstrap (``[fluxscale] spectrum_mode = 'fluxboot'``).

The default mode applies the per-spw fluxscale table to the calibrators and targets, so the per-spw scatter of
the fluxscale fluxes ends up as spw/baseband steps in the corrected data. In fluxboot mode (as EVLA
hifv_fluxboot + hifv_finalcals and the e-MERLIN pipeline):

  1. fit a smooth log S - log nu polynomial to the per-spw fluxscale fluxes of every transfer field
     (synphly.calib.spectral);
  2. set that spectrum as the model of the field (setjy standard='manual', fluxdensity/spix/reffreq);
  3. re-solve the amplitude gains of the calibrators against these models (gains.cal_phases_amplitudes);
  4. apply those gains instead of the fluxscale table.
"""
from __future__ import annotations

import json
import logging
import os

import numpy as np

from ..calib import spectral
from ..casa import open_msmd, open_table, setjy
from . import _plots
from .ms_info import field_model
from .setjy_fluxcal import spw_mean_freqs
from ..bands import spw_selection

log = logging.getLogger(__name__)


def baseband_of_spw(vis):
    """{spw: baseband} from the VLA spw names ('EVLA_K#B1D1#32'); empty if the names carry no baseband."""
    try:
        with open_msmd(vis) as msmd:
            names = list(msmd.namesforspws())
    except Exception as e:
        log.debug(f"No spw names for {vis}: {e}")
        return {}
    return spectral.vla_baseband_of_spw(names)


def _fit_kwargs(ctx):
    fx = ctx.cfg.fluxscale
    return dict(fitorder=fx.fluxboot_fitorder, max_order=fx.fluxboot_max_order,
                clip_sigma=fx.fluxboot_clip_sigma, frac_err_floor=fx.fluxboot_frac_err_floor,
                min_snr=fx.fluxboot_min_snr, bw_threshold=fx.fitorder_bw_threshold, tsys_frac=fx.fluxboot_tsys_frac,
                robust_clip=fx.fluxboot_robust_clip)


def opacity_by_spw(ctx):
    """{spw: applied zenith opacity} from the opacity table of the initial corrections ({} if there is none)."""
    path = (getattr(ctx, 'init_tables_dict', None) or {}).get('opacity')
    if not path or not os.path.isdir(path):
        return {}
    try:
        with open_table(path) as tb:
            spw = np.asarray(tb.getcol('SPECTRAL_WINDOW_ID'), dtype=int)
            tau = np.asarray(tb.getcol('FPARAM'), dtype=float).reshape(-1, len(spw))[0]
    except Exception as e:
        log.info(f"fluxboot: cannot read the opacity table {path}: {e}")
        return {}
    return {int(s): float(np.mean(tau[spw == s])) for s in np.unique(spw)}


def field_airmass(vis, field_ids, nsample=50):
    """{field_id (str): mean airmass over (up to nsample of) the field's integration times}; fields that cannot
    be evaluated are left out ({} if the MS cannot be read)."""
    out = {}
    try:
        from ..casa import measures, quanta
        me, qa = measures(), quanta()
        with open_msmd(vis) as msmd:
            me.doframe(msmd.observatoryposition())
            for fid in sorted({int(f) for f in field_ids}):
                t = np.unique(np.asarray(msmd.timesforfield(fid), dtype=float))
                if t.size == 0:
                    continue
                d = msmd.phasecenter(fid)
                am = []
                for tt in t[np.linspace(0, t.size - 1, min(nsample, t.size)).astype(int)]:
                    me.doframe(me.epoch('utc', qa.quantity(float(tt), 's')))
                    el = float(me.measure(d, 'azel')['m1']['value'])
                    if el > np.radians(3):
                        am.append(1.0 / np.sin(el))
                if am:
                    out[str(fid)] = float(np.mean(am))
    except Exception as e:
        log.info(f"fluxboot: no field airmasses from {vis}: {e}")
        return {}
    return out


def opacity_inputs(ctx, vis, transfer_ids):
    """Keyword arguments of spectral.fit_fluxscale_dict for the opacity term ({} when it is off or cannot be set
    up), and {field_id: airmass} for the messages."""
    fx = ctx.cfg.fluxscale
    if fx.fluxboot_opacity_term == 'off':
        return {}, {}
    tau = opacity_by_spw(ctx)
    if not tau:
        log.info("fluxboot: no opacity table; the fit has no opacity term")
        return {}, {}
    try:
        ref = [str(r) for r in field_model(ctx).fluxscale_reference()]
    except Exception as e:
        log.info(f"fluxboot: no flux calibrator for the opacity term: {e}")
        return {}, {}
    am = field_airmass(vis, set(ref) | {str(f) for f in transfer_ids})
    ref_am = [am[r] for r in ref if r in am]
    dam = {}
    if ref_am:
        dam = {fid: a - float(np.mean(ref_am)) for fid, a in am.items()}
        am['reference'] = float(np.mean(ref_am))
    return {'tau_by_spw': tau, 'dairmass_by_field': dam,
            'opacity_kw': {'min_dairmass': fx.fluxboot_opacity_min_dairmass}}, am


def report_opacity(ctx, name, fid, fit, airmass, band=None):
    """Log (and add to the run warnings) an applied opacity term; log a significant term that was rejected."""
    o = getattr(fit, 'opacity', None) or {}
    where = f"{name} ({fid}){' band ' + band if band else ''}"
    if o.get('applied'):
        x = o['x']
        msg = (f"fluxboot {where}: the per-spw fluxes carry the atmospheric opacity, exp(-beta tau) with beta = "
               f"{o['beta']:.2f} +/- {o['beta_err']:.2f} (airmass {airmass.get(str(fid), float('nan')):.2f}, flux "
               f"calibrator {airmass.get('reference', float('nan')):.2f}): the true zenith opacity is ~{1 + x:.2f}x "
               f"the applied one (x = {x:+.2f}). The model set is "
               f"the spectrum without the term (order {fit.order}, spix {np.round(fit.spidx[1:], 3).tolist()}; "
               f"BIC lower by {o['delta_bic']:.0f} than order {o['order_without']} without it); the gains carry "
               f"the opacity to the targets. A target at another airmass than this calibrator keeps "
               f"exp(-{x:.2f} tau dAM).")
        log.warning(msg)
        ctx.warnings.append(msg)
    elif o.get('delta_bic', 0) > 0 and 'beta' in o:
        log.info(f"fluxboot {where}: opacity term not used ({o.get('reason')}; beta = {o['beta']:.2f} +/- "
                 f"{o['beta_err']:.2f}, x = {o['x']:+.2f})")
    elif o.get('reason'):
        log.debug(f"fluxboot {where}: opacity term not used ({o['reason']})")


def tsys_shapes(ctx):
    """{phase-calibrator field id: {spw: Tsys shape factor}} from the switched-power diagnostic (flux calibrator ->
    phase calibrator), or {} when it is off, missing (e.g. a run from before v0.7) or the exclusion is disabled."""
    if not ctx.cfg.fluxscale.fluxboot_tsys_exclusion:
        return {}
    out = {}
    for r in (getattr(ctx, 'syspower_diag', None) or {}).get('swpow', []):
        if r.get('kind') == 'flux->phase' and r.get('spw_shape'):
            out[str(r['to_id'])] = r['spw_shape']
    return out


def _fallback_model(entry):
    """setjy arguments from fluxscale's own fit of a field (used when our fit fails)."""
    if not isinstance(entry, dict) or 'fitFluxd' not in entry or not entry.get('fitRefFreq'):
        return None
    spidx = np.atleast_1d(entry.get('spidx', [0.0, 0.0])).astype(float)
    spix = [float(c) for c in spidx[1:]] or [0.0]
    return {'standard': 'manual', 'fluxdensity': [float(entry['fitFluxd']), 0, 0, 0], 'spix': spix,
            'reffreq': f"{float(entry['fitRefFreq']) / 1e9:.6f}GHz"}


def fit_bootstrap(ctx, vis, flux_short, flux_inf, i):
    """
    Fit the per-spw fluxes of the fluxscale result chosen by ``fluxboot_source`` (and the other one, for the
    diagnostics). Returns a dict with:
      models  -- {field_id: setjy(manual) kwargs}  (one per fitted transfer field)
      fits    -- {field_id: SpectralFit.summary()} of the chosen source
      alt_fits, decorrelation, source, fitdict (the chosen fluxscale dict with the new fit, for the plots)
    """
    fx = ctx.cfg.fluxscale
    source = fx.fluxboot_source
    chosen, other = (flux_short, flux_inf) if source == 'short' else (flux_inf, flux_short)
    freqs = chosen.get('freq') if isinstance(chosen, dict) and 'freq' in chosen else spw_mean_freqs(vis)
    bb = baseband_of_spw(vis)
    kw = _fit_kwargs(ctx)

    shapes = tsys_shapes(ctx)
    # the atmospheric opacity term (fit with the spectrum, left out of the model; spectral.fit_spectrum_opacity)
    opac, airmass = opacity_inputs(ctx, vis, spectral.spw_fluxes_from_dict(chosen).keys())
    kw = dict(kw, **opac)
    band_spws = _bands(vis, freqs)
    multi = len(band_spws) > 1
    per_band = multi and fx.fluxboot_band_mode == 'per_band'
    if multi:
        log.info(f"fluxboot: {len(band_spws)} receiver bands ({', '.join(band_spws)}); "
                 f"fluxboot_band_mode = '{fx.fluxboot_band_mode}'")
    fitdict, fits = spectral.fit_fluxscale_dict(chosen, spw_freqs_hz=freqs, baseband_of_spw=bb,
                                                tsys_shape_by_field=shapes, **kw)
    # per-band fits: the models in 'per_band' mode, a check of the joint model otherwise
    band_fits = {}
    if multi:
        for b, spws_b in band_spws.items():
            # (the other bands' frequencies NaN: the edge check of the band fit stays within the band)
            freqs_b = np.full(len(freqs), np.nan)
            freqs_b[spws_b] = np.asarray(freqs, dtype=float)[spws_b]
            sub = _subset_fluxdict(chosen, spws_b)
            # only the fields observed in this band (band switching: a phase calibrator of the L band only)
            observed = [fid for fid, v in spectral.spw_fluxes_from_dict(sub).items()
                        if np.any(np.isfinite(v['flux']) & (np.asarray(v['flux'], dtype=float) > 0))]
            if not observed:
                continue
            _, fb_b = spectral.fit_fluxscale_dict(sub, spw_freqs_hz=freqs_b, fields=observed,
                                                  baseband_of_spw=bb, tsys_shape_by_field=shapes, **kw)
            for fid, f_b in fb_b.items():
                band_fits.setdefault(fid, {})[b] = f_b
    alt_fits = {}
    if isinstance(other, dict) and other:
        try:
            _, alt = spectral.fit_fluxscale_dict(other, spw_freqs_hz=freqs, baseband_of_spw=bb,
                                                 tsys_shape_by_field=shapes, **kw)
            alt_fits = {fid: f.summary() for fid, f in alt.items()}
        except Exception as e:
            log.warning(f"fluxboot: fit of the alternative fluxscale result failed: {e}")
    decorrelation = {}
    if isinstance(flux_short, dict) and isinstance(flux_inf, dict):
        decorrelation = spectral.decorrelation_check(flux_short, flux_inf, spw_freqs_hz=freqs)

    models, summaries = {}, {}
    for fid, entry in spectral.spw_fluxes_from_dict(chosen).items():
        fit = fits.get(fid)
        name = str(entry['entry'].get('fieldName', fid))
        if per_band and band_fits.get(fid):
            models[fid] = [dict(f_b.setjy_args(), spw=spw_selection(band_spws[b]))
                           for b, f_b in band_fits[fid].items()]
            summaries[fid] = {'field_name': name, 'per_band': {b: f_b.summary() for b, f_b in band_fits[fid].items()}}
            for b, f_b in band_fits[fid].items():
                report_opacity(ctx, name, fid, f_b, airmass, band=b)
                log.info(f"fluxboot [{source}] {name} ({fid}) band {b}: S({f_b.reffreq_hz / 1e9:.4f} GHz) = "
                         f"{f_b.S0:.4f} Jy, order {f_b.order}, spix = {np.round(f_b.spidx[1:], 4).tolist()}, "
                         f"chi2_red = {f_b.chi2_red:.2f}")
        elif fit is not None:
            models[fid] = fit.setjy_args()
            summaries[fid] = fit.summary()
            if multi and band_fits.get(fid):
                check = _band_check(fit, band_fits[fid], band_spws, name, fid, fx.fluxboot_band_tolerance)
                summaries[fid]['band_check'] = check
                # fallback: a band the joint spectrum does not describe gets its own model
                off = [b for b, c in check.items() if c['fallback']]
                if off:
                    keep = [s for b, spws_b in band_spws.items() if b not in off for s in spws_b]
                    joint = None
                    if keep:
                        # the joint model of the remaining bands, refitted without the fallback bands
                        freqs_k = np.full(len(freqs), np.nan)
                        freqs_k[keep] = np.asarray(freqs, dtype=float)[keep]
                        _, fk = spectral.fit_fluxscale_dict(_subset_fluxdict(chosen, keep), spw_freqs_hz=freqs_k,
                                                            baseband_of_spw=bb, tsys_shape_by_field=shapes, **kw)
                        joint = fk.get(fid)
                    if joint is not None:
                        fit = fits[fid] = joint
                        summaries[fid] = dict(joint.summary(), band_check=check)
                    models[fid] = ([dict(fit.setjy_args(), spw=spw_selection(keep))] if keep else []) + \
                                  [dict(band_fits[fid][b].setjy_args(), spw=spw_selection(band_spws[b])) for b in off]
                    summaries[fid]['fallback_bands'] = off
                    log.info(f"fluxboot {name} ({fid}): joint model refitted without band(s) {', '.join(off)}")
            if bb:
                summaries[fid]['bb_offsets'] = spectral.baseband_offsets(fit, [bb.get(int(s), '') for s in fit.spw])
            log.info(f"fluxboot [{source}] {name} ({fid}): S({fit.reffreq_hz / 1e9:.4f} GHz) = "
                     f"{fit.S0:.4f} +/- {fit.S0_err:.4f} Jy, order {fit.order}, spix = "
                     f"{np.round(fit.spidx[1:], 4).tolist()}, chi2_red = {fit.chi2_red:.2f}, "
                     f"{int(fit.used.sum())}/{len(fit.spw)} spws")
            for w in fit.warnings:
                log.warning(f"fluxboot {name} ({fid}): {w}")
            report_opacity(ctx, name, fid, fit, airmass)
            if multi and band_fits.get(fid):
                for b in summaries[fid].get('fallback_bands', []):
                    report_opacity(ctx, name, fid, band_fits[fid][b], airmass, band=b)
        else:
            fb = _fallback_model(entry['entry'])
            if fb is None:
                raise RuntimeError(f"fluxboot: cannot fit the spectrum of field {name} ({fid}) and fluxscale "
                                   f"returned no fit for it.")
            log.warning(f"fluxboot: fit failed for {name} ({fid}); using the fluxscale fit {fb}")
            models[fid] = fb
        if fid in airmass:
            summaries.setdefault(fid, {})['airmass'] = airmass[fid]
            summaries[fid]['airmass_flux_calibrator'] = airmass.get('reference')
        if fid in alt_fits:
            log.info(f"fluxboot [{'inf' if source == 'short' else 'short'}] {name} ({fid}): "
                     f"S0 = {alt_fits[fid]['S0']:.4f} Jy (diagnostic only)")
        d = decorrelation.get(fid)
        if d is not None:
            msg = (f"fluxboot: {name} ({fid}) inf/short fluxscale ratio: median {d['ratio_median']:.3f} "
                   f"(range {d['ratio_min']:.3f}-{d['ratio_max']:.3f}; long-solve decorrelation {d['verdict']}, "
                   f"~{d.get('excess_phase_rms_deg', float('nan')):.0f} deg excess phase rms at "
                   f"{fit.reffreq_hz / 1e9 if fit is not None else 22:.1f} GHz)")
            if d['verdict'] == 'ok':
                log.info(msg)
            elif source == 'short':
                # the short solve (with the short phases as prior) is not affected: information only
                log.info(msg + ". The 'inf' amplitude solve (one phase per scan) is decorrelated; fluxboot fits "
                               "the 'short' result and is not affected (only spectrum_mode = 'fluxscale_table' "
                               "uses the inf result).")
            else:
                log.warning(msg + ". fluxboot_source = 'inf' fits the decorrelated long-interval solve: the "
                                  "bootstrapped spectrum is biased (use 'short').")
    if not models:
        raise RuntimeError("fluxboot: no transfer field to fit in the fluxscale result.")
    return {'source': source, 'fitorder': str(fx.fluxboot_fitorder), 'models': models, 'fits': summaries,
            'alt_fits': alt_fits, 'decorrelation': decorrelation,
            # runtime only (not stored in the state): for the plots
            'band_mode': ('per_band' if per_band else 'joint') if multi else 'single',
            '_fit_objs': fits, '_fitdict': fitdict, '_chosen': chosen, '_other': other,
            '_spw_freqs_hz': np.asarray(freqs, dtype=float), '_bb': bb, '_band_fits': band_fits,
            '_band_spws': band_spws}


def _bands(vis, freqs):
    """{band: [spws]} of the MS (one band for a single-receiver MS)."""
    from ..bands import bands_from_spws, spw_names
    return bands_from_spws(spw_names(vis), freqs)


def _subset_fluxdict(fd, spws):
    """A fluxscale dict restricted to the given spws (per field; the non-spw keys are kept)."""
    keep = {str(int(s)) for s in spws}
    out = {}
    for k, v in fd.items():
        if str(k).isdigit() and isinstance(v, dict):
            out[k] = {kk: vv for kk, vv in v.items() if not str(kk).isdigit() or str(kk) in keep}
        else:
            out[k] = v
    return out


def _band_check(fit, fits_b, band_spws, name, fid, tolerance=0.05):
    """
    Per band: median residual of the band's data against the joint model, over the spws the band's own fit uses
    (the joint fit may have clipped the whole band as outliers, e.g. a spectrum turning over at L band), and the
    band's own fit. Beyond ``tolerance`` (fluxboot_band_tolerance) the band falls back to its own model ('fallback').
    """
    out = {}
    for b, f_b in fits_b.items():
        sel = np.isin(fit.spw, f_b.spw[f_b.used])
        resid = float(np.median(fit.flux[sel] / fit.model_obs(fit.freq_hz[sel]) - 1)) if sel.any() else float('nan')
        n_joint = int((np.isin(fit.spw, band_spws[b]) & fit.used).sum())
        fallback = bool(np.isfinite(resid) and abs(resid) > tolerance)
        out[b] = {'mean_resid_frac': resid, 'n_used': int(sel.sum()), 'n_used_joint': n_joint,
                  'fallback': fallback, 'tolerance': float(tolerance), 'band_S0': f_b.S0,
                  'band_reffreq_hz': f_b.reffreq_hz, 'band_spidx': [float(c) for c in f_b.spidx],
                  'band_order': int(f_b.order), 'band_chi2_red': float(f_b.chi2_red)}
        if fallback:
            log.warning(f"fluxboot {name} ({fid}): band {b} is {100 * resid:+.1f} % off the joint model "
                        f"({n_joint}/{int(np.isin(fit.spw, band_spws[b]).sum())} of its spws in the joint fit): "
                        f"band {b} gets its own model (order {f_b.order}, S({f_b.reffreq_hz / 1e9:.3f} GHz) = "
                        f"{f_b.S0:.4f} Jy)")
    return out


def set_fluxboot_models(vis, models):
    """setjy(standard='manual') of every fitted field; a list of models (fluxboot_band_mode = 'per_band') is set
    per band with its 'spw' selection. Returns {field_id: setjy result}."""
    from .setjy_fluxcal import _merge_setjy
    out = {}
    for fid in sorted(models, key=int):
        res = None
        for m in (models[fid] if isinstance(models[fid], list) else [models[fid]]):
            log.info(f"fluxboot: setjy field {fid}{' spw ' + m['spw'] if m.get('spw') else ''}: "
                     f"fluxdensity={m['fluxdensity'][0]:.5f} Jy, spix={m['spix']}, reffreq={m['reffreq']}")
            res = _merge_setjy(res, setjy(vis=vis, field=str(fid), scalebychan=True, usescratch=True, **m))
        out[fid] = res
    return out


def model_signature(models):
    """Rounded model parameters for the input hash of the tables solved against them."""
    def one(m):
        sig = [round(float(m['fluxdensity'][0]), 6), [round(float(c), 6) for c in m['spix']], m['reffreq']]
        return sig + [m['spw']] if m.get('spw') else sig
    return {fid: ([one(x) for x in m] if isinstance(m, list) else one(m)) for fid, m in sorted(models.items())}


def state_record(fb):
    """The JSON-serialisable part of a fluxboot record (for ctx.fluxes and the models file)."""
    return {k: v for k, v in fb.items() if not k.startswith('_')}


def write_models_json(ctx, i, fb):
    path = os.path.join(ctx.paths.calibration, f'{i}_fluxboot_models.json')
    from ..context import jsonable
    with open(path, 'w') as f:
        json.dump(jsonable(state_record(fb)), f, indent=2, default=str)
    log.info(f"fluxboot models written to {path}")
    return path


def plot_fits(ctx, i, fb):
    """Per-field fit plot: per-spw fluxes of both fluxscale results, the fit, fluxscale's fit, residuals."""
    fm = field_model(ctx)
    freqs = fb['_spw_freqs_hz']
    alt = spectral.spw_fluxes_from_dict(fb['_other']) if isinstance(fb['_other'], dict) else {}
    raw = spectral.spw_fluxes_from_dict(fb['_chosen'])
    for fid, fit in fb['_fit_objs'].items():
        rec = fm.records.get(int(fid)) if fid.isdigit() else None
        name = rec.name if rec is not None else fit.field_name
        safe = str(name).replace('+', 'p').replace('=', '_').replace(' ', '_').replace('/', '_')
        outfile = os.path.join(ctx.paths.plots, f'{i}_fluxboot_fit_{safe}_{fid}.pdf')
        alt_points = None
        if fid in alt and alt[fid]['flux'].size:
            alt_points = (alt[fid]['spw'], freqs[alt[fid]['spw']], alt[fid]['flux'], alt[fid]['err'])
        fs_fit = raw[fid]['fit'] if fid in raw else None
        fs_fit = (fs_fit[0], fs_fit[2], fs_fit[3]) if fs_fit is not None else None
        _plots.fluxboot_fit(ctx, fit, outfile,
                            title=f"{name} ({fid}), iteration {i}: fluxboot fit of the per-spw fluxscale fluxes",
                            alt_points=alt_points, alt_is_inf=fb['source'] == 'short', fluxscale_fit=fs_fit,
                            baseband_of_spw=fb['_bb'], decorrelation=fb['decorrelation'].get(fid),
                            bb_offsets=fb['fits'].get(fid, {}).get('bb_offsets'), source=fb['source'],
                            band_fits=fb.get('_band_fits', {}).get(fid) or None,
                            band_fits_applied=(True if fb.get('band_mode') == 'per_band' else
                                               fb['fits'].get(fid, {}).get('fallback_bands') or False))


def model_function(m, spw_freqs_hz=None):
    """S(nu) [Jy] of a fluxboot model (setjy manual kwargs); a list of per-band models (with 'spw') is evaluated
    with the model of the band whose spw frequencies are nearest to nu."""
    def one(mm):
        S0, nu0 = float(mm['fluxdensity'][0]), float(mm['reffreq'][:-3]) * 1e9
        spix = [float(c) for c in mm['spix']]
        return lambda nu: S0 * 10 ** sum(c * np.log10(np.asarray(nu, dtype=float) / nu0) ** (k + 1)
                                         for k, c in enumerate(spix))
    if not isinstance(m, list):
        return one(m)
    freqs = np.asarray(spw_freqs_hz, dtype=float)
    parts = []
    for mm in m:
        fr = freqs[[int(s) for s in mm['spw'].split(',')]]
        parts.append((fr[np.isfinite(fr) & (fr > 0)], one(mm)))

    def f(nu):
        nu = np.atleast_1d(np.asarray(nu, dtype=float))
        d = np.array([np.min(np.abs(np.log(nu[:, None] / fr[None, :])), axis=1) for fr, _ in parts])
        k = np.argmin(d, axis=0)
        return np.choose(k, [fn(nu) for _, fn in parts])
    return f


def bootstrap(ctx, vis, flux_short, flux_inf, i):
    """Fit, write the models to MODEL_DATA, record and plot. Returns the fit record (also for ctx.fluxes)."""
    fb = fit_bootstrap(ctx, vis, flux_short, flux_inf, i)
    fb['setjy'] = set_fluxboot_models(vis, fb['models'])
    fb['signature'] = model_signature(fb['models'])
    write_models_json(ctx, i, fb)
    plot_fits(ctx, i, fb)
    return fb
