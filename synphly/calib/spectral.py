"""
synphly.calib.spectral
======================
Smooth spectral fits to the per-SPW flux densities bootstrapped by ``fluxscale`` (the "fluxboot" mode,
``[fluxscale] spectrum_mode = 'fluxboot'``). Pure numpy, no CASA.

Convention (the one used by CASA fluxscale/setjy, checked against task_setjy.py and hifv fluxboot):

    log10 S(nu) = c0 + c1 x + c2 x^2 + ...,   x = log10(nu / nu0)

``spidx = [c0, c1, c2, ...]`` (c0 = log10 S0) and ``setjy(standard='manual', spix=spidx[1:])``. Note that
componentlist 'plp' spectra use the natural log instead; do not mix them.

fit_spectrum(freq_hz, flux, err, ...) -> SpectralFit | None
fit_fluxscale_dict(fluxdict, spw_freqs_hz, ...) -> (fluxscale-like dict, {field_id: SpectralFit})
decorrelation_check(fd_short, fd_inf, spw_freqs_hz) -> {field_id: {...}}
spw_fluxes_from_dict(fluxdict) -> {field_id: {...}}
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

import numpy as np

log = logging.getLogger(__name__)

LN10 = np.log(10.0)
# hifv (PIPE-1603): spws spanning less than this are fitted with a flat spectrum
MIN_SPAN_HZ = 257e6
# the model at the band edges may not leave the measured fluxes by more than this factor
EDGE_FACTOR = 1.5


def spw_fluxes_from_dict(fluxdict):
    """
    Per-field, per-SPW Stokes I fluxes from a fluxscale or setjy result.

    Only digit keys are fields (skips 'freq', 'spwID', 'spwName', 'format');
    inside a field only digit keys are SPWs.  Non-positive fluxes (fluxscale
    uses -1 for failed SPWs) are dropped.

    Returns {field_id(str): {'spw': int array, 'flux': array, 'err': array
    (NaN when absent), 'num_sol': array (NaN when absent), 'fit': (fitFluxd,
    fitFluxdErr, fitRefFreq_Hz, spidx) or None, 'entry': raw dict}}.
    """
    out = {}
    for fkey in sorted((k for k in fluxdict if str(k).isdigit()), key=int):
        entry = fluxdict[fkey]
        if not isinstance(entry, dict):
            continue
        spws, flux, err, nsol = [], [], [], []
        for skey in sorted((k for k in entry if str(k).isdigit()), key=int):
            sd = entry[skey]
            if not isinstance(sd, dict) or 'fluxd' not in sd:
                continue
            f = float(np.atleast_1d(sd['fluxd'])[0])
            if not np.isfinite(f) or f <= 0:
                continue
            e = sd.get('fluxdErr')
            n = sd.get('numSol')
            spws.append(int(skey))
            flux.append(f)
            err.append(float(np.atleast_1d(e)[0]) if e is not None else np.nan)
            nsol.append(float(np.atleast_1d(n)[0]) if n is not None else np.nan)
        fit = None
        if 'fitFluxd' in entry:
            fit = (float(entry['fitFluxd']), float(entry.get('fitFluxdErr', np.nan)),
                   float(entry.get('fitRefFreq', np.nan)),
                   np.atleast_1d(entry.get('spidx', [])).astype(float))
        out[str(fkey)] = {'spw': np.array(spws, dtype=int), 'flux': np.array(flux),
                          'err': np.array(err), 'num_sol': np.array(nsol), 'fit': fit, 'entry': entry}
    return out


def vla_baseband_of_spw(spw_names):
    """
    {spw: baseband} from VLA spw names like 'EVLA_K#B1D1#32' or 'EVLA_L#A0C0#0'; spws without a baseband are left
    out. When the names show several receivers (one MS with several bands, v0.8), the key is '<receiver>:<baseband>'
    (e.g. 'C:A1C1' and 'X:A1C1'): the same baseband names repeat between receivers.
    """
    found = {}
    for spw, name in enumerate(list(spw_names) if spw_names is not None else []):
        m = re.search(r'EVLA_([A-Za-z0-9]+)#([A-D][0-2][A-D][0-2])#', str(name)) or \
            re.search(r'()#([A-D][0-2][A-D][0-2])#', str(name))
        if m:
            found[spw] = (m.group(1).upper(), m.group(2))
    receivers = {r for r, _ in found.values() if r}
    if len(receivers) > 1:
        return {spw: f'{r}:{bb}' if r else bb for spw, (r, bb) in found.items()}
    return {spw: bb for spw, (_, bb) in found.items()}


# ------------------------------------------------------------------------------------------------------
# least squares in log space
# ------------------------------------------------------------------------------------------------------
def reference_frequency(freq_hz):
    """Unweighted log-mean frequency (the fitRefFreq of CASA fluxscale)."""
    return float(10 ** np.mean(np.log10(np.asarray(freq_hz, dtype=float))))


def design_matrix(freq_hz, reffreq_hz, order, tau=None):
    """Columns 1, x, x^2, ... (x = log10(nu/nu0)); with ``tau`` (per point: the applied zenith opacity of the spw)
    one more column -tau/ln10, whose coefficient beta is the opacity term: S_obs = S(nu) exp(-beta tau)."""
    x = np.log10(np.asarray(freq_hz, dtype=float) / reffreq_hz)
    A = np.vander(x, order + 1, increasing=True)
    if tau is not None:
        A = np.column_stack([A, -np.asarray(tau, dtype=float) / LN10])
    return A


def _npar(order, tau):
    return order + 1 + (tau is not None)


def log_sigma(flux, err, frac_err_floor):
    """Error of log10 S: sqrt((err/S)^2 + floor^2) / ln10. Missing errors count as zero (floor only)."""
    rel = np.where(np.isfinite(err) & (err > 0), err / flux, 0.0)
    rel = np.sqrt(rel ** 2 + frac_err_floor ** 2)
    # no errors and no floor: unweighted fit (1 % nominal)
    rel = np.where(rel > 0, rel, 0.01)
    return rel / LN10


def fit_log_poly(freq_hz, flux, sigma_y, order, reffreq_hz, tau=None):
    """
    Weighted least squares of log10 S vs x. Returns (coeffs, cov, chi2, dof); cov is scaled by
    max(1, chi2_red) (fluxscale errors come from the antenna scatter, shared by all spws).
    With ``tau`` the last coefficient is the opacity term beta (see design_matrix).
    """
    A = design_matrix(freq_hz, reffreq_hz, order, tau) / sigma_y[:, None]
    b = np.log10(flux) / sigma_y
    coeffs, *_ = np.linalg.lstsq(A, b, rcond=None)
    chi2 = float(np.sum((A @ coeffs - b) ** 2))
    dof = len(flux) - _npar(order, tau)
    cov = np.linalg.pinv(A.T @ A)
    if dof > 0:
        cov = cov * max(1.0, chi2 / dof)
    return coeffs, cov, chi2, dof


def _resid_sigma(freq_hz, flux, sigma_y, coeffs, reffreq_hz, tau=None):
    """Residuals in units of sigma; NaN for points that cannot be evaluated (flux or freq <= 0)."""
    ok = (np.asarray(flux) > 0) & (np.asarray(freq_hz) > 0)
    if tau is not None:
        ok &= np.isfinite(np.asarray(tau, dtype=float))
    out = np.full(len(flux), np.nan)
    model = design_matrix(np.asarray(freq_hz)[ok], reffreq_hz, len(coeffs) - 1 - (tau is not None),
                          None if tau is None else np.asarray(tau, dtype=float)[ok]) @ coeffs
    out[ok] = (np.log10(np.asarray(flux)[ok]) - model) / sigma_y[ok]
    return out


def hifv_fitorder(freq_hz):
    """The NRAO pipeline heuristic (hifv fluxboot find_fitorder) for a single band."""
    f = np.asarray(freq_hz, dtype=float)
    if f.max() - f.min() < MIN_SPAN_HZ:
        return 0
    if f.mean() > 18e9:     # K, Ka, Q
        return 1
    frac = (f.max() - f.min()) / f.mean()
    if frac > 1.6:
        return 3            # hifv uses 4; setjy/our fit is capped at 3
    if frac >= 0.8:
        return 3
    if frac >= 0.3:
        return 2
    return 1


@dataclass
class SpectralFit:
    order: int
    reffreq_hz: float
    coeffs: np.ndarray            # [log10 S0, a1, a2, ...]
    cov: np.ndarray
    chi2: float
    dof: int
    spw: np.ndarray
    freq_hz: np.ndarray
    flux: np.ndarray
    err: np.ndarray
    used: np.ndarray              # bool, spws in the final fit
    clipped_spws: list
    rejected_spws: list           # low SNR / few solutions / excluded (never fitted)
    resid_sigma: np.ndarray
    order_scan: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    field_id: str = ''
    field_name: str = ''
    tsys_excluded: list = field(default_factory=list)   # spws left out: deviation corroborated by the Tsys excess
    # opacity term (fit_spectrum_opacity): per-point applied zenith opacity when the term is in the fit (else None),
    # its coefficient beta (S_obs = model(nu) exp(-beta tau)) and the record of the decision (also when rejected)
    tau: np.ndarray = None
    beta: float = 0.0
    beta_err: float = 0.0
    opacity: dict = field(default_factory=dict)

    @property
    def S0(self):
        return float(10 ** self.coeffs[0])

    @property
    def S0_err(self):
        return float(self.S0 * LN10 * np.sqrt(self.cov[0, 0]))

    @property
    def chi2_red(self):
        return self.chi2 / self.dof if self.dof > 0 else np.nan

    @property
    def spidx(self):
        """CASA convention, padded to length >= 2 (setjy always reads spidx[1])."""
        c = list(map(float, self.coeffs))
        return np.array(c + [0.0] * (2 - len(c)) if len(c) < 2 else c)

    @property
    def spidxerr(self):
        e = list(map(float, np.sqrt(np.diag(self.cov))))
        return np.array(e + [0.0] * (2 - len(e)) if len(e) < 2 else e)

    def model(self, freq_hz):
        """The source spectrum (the model set with setjy; without the opacity term)."""
        return 10 ** (design_matrix(freq_hz, self.reffreq_hz, self.order) @ self.coeffs)

    def tau_at(self, freq_hz):
        """Applied zenith opacity at freq_hz, interpolated over the spw frequencies (0 without the opacity term)."""
        f = np.atleast_1d(np.asarray(freq_hz, dtype=float))
        if self.tau is None:
            return np.zeros_like(f)
        ok = np.isfinite(self.tau) & np.isfinite(self.freq_hz) & (self.freq_hz > 0)
        o = np.argsort(self.freq_hz[ok])
        return np.interp(f, self.freq_hz[ok][o], np.asarray(self.tau, dtype=float)[ok][o])

    def model_obs(self, freq_hz):
        """The spectrum the fluxscale fluxes follow: model(nu) exp(-beta tau(nu)) (= model without the term)."""
        m = self.model(freq_hz)
        if self.tau is None or self.beta == 0:
            return m
        return m * np.exp(-self.beta * self.tau_at(freq_hz).reshape(np.shape(m)))

    def model_err(self, freq_hz):
        A = design_matrix(freq_hz, self.reffreq_hz, self.order)
        var = np.einsum('ij,jk,ik->i', A, self.cov, A)
        return self.model(freq_hz) * LN10 * np.sqrt(var)

    def setjy_args(self):
        """Arguments for setjy(standard='manual', ...)."""
        spix = [float(c) for c in self.spidx[1:]]
        return {'standard': 'manual', 'fluxdensity': [self.S0, 0, 0, 0], 'spix': spix,
                'reffreq': f'{self.reffreq_hz / 1e9:.6f}GHz'}

    def signature(self):
        """Rounded model parameters, for the input hash of the tables solved against this model."""
        return [round(self.S0, 6), [round(float(c), 6) for c in self.spidx[1:]], round(self.reffreq_hz, 0)]

    def summary(self):
        return {'field_name': self.field_name, 'order': int(self.order), 'S0': self.S0, 'S0_err': self.S0_err,
                'reffreq_hz': float(self.reffreq_hz), 'spidx': [float(c) for c in self.spidx],
                'spidxerr': [float(c) for c in self.spidxerr], 'chi2_red': float(self.chi2_red),
                'n_used': int(self.used.sum()), 'clipped_spws': [int(s) for s in self.clipped_spws],
                'tsys_excluded_spws': [int(s) for s in self.tsys_excluded],
                'rejected_spws': [int(s) for s in self.rejected_spws],
                'rms_resid_frac': float(np.sqrt(np.mean((self.flux[self.used] /
                                                         self.model_obs(self.freq_hz[self.used]) - 1) ** 2))),
                'order_scan': {int(k): {kk: float(vv) for kk, vv in v.items()}
                               for k, v in self.order_scan.items()},
                'opacity': dict(self.opacity),
                'warnings': list(self.warnings)}


def _sl(tau, mask):
    """``tau`` restricted to ``mask`` (None stays None)."""
    return None if tau is None else np.asarray(tau, dtype=float)[mask]


def _edge_ok(freq_hz, flux, used, coeffs, reffreq_hz, freq_all_hz, tau=None):
    """The model at the outermost spws must stay within EDGE_FACTOR of the nearest measured flux (with the opacity
    term: the model times exp(-beta tau) of that nearest spw)."""
    order = len(coeffs) - 1 - (tau is not None)
    fu, su = freq_hz[used], flux[used]
    tu = _sl(tau, used)
    for f in (np.min(freq_all_hz), np.max(freq_all_hz)):
        i = np.argmin(np.abs(fu - f))
        lm = (design_matrix([f], reffreq_hz, order) @ coeffs[:order + 1])[0]
        if tu is not None:
            lm -= coeffs[-1] * tu[i] / LN10
        m = 10 ** lm
        ref = su[i]
        if not (ref / EDGE_FACTOR <= m <= ref * EDGE_FACTOR):
            return False
    return True


def _loo_residuals(freq, flux, sigma_y, used, order, reffreq, tau=None):
    """
    Standardized leave-one-out residuals (in sigma) of every point with respect to a fit of the used points at this
    order: r / sqrt(1 - h) for the used points (h: leverage, the diagonal of the weighted hat matrix) and
    r / sqrt(1 + h) for the others. A flexible fit can bend onto an outlier at the band edge, where the leverage is
    high, and make its plain residual small; the leave-one-out residual is what that point would have against the
    fit made without it (22A-426 X band: a cubic followed the low spws 29-31 and clipped the good spw 28 instead).
    """
    coeffs, *_ = fit_log_poly(freq[used], flux[used], sigma_y[used], order, reffreq, _sl(tau, used))
    r = _resid_sigma(freq, flux, sigma_y, coeffs, reffreq, tau)
    ok = np.isfinite(r)
    A = design_matrix(freq, reffreq, order, None if tau is None else np.where(ok, tau, 0.0)) / sigma_y[:, None]
    Au = A[used & ok]
    cinv = np.linalg.pinv(Au.T @ Au)
    h = np.einsum('ij,jk,ik->i', np.where(ok[:, None], A, 0.0), cinv, np.where(ok[:, None], A, 0.0))
    out = np.full_like(r, np.nan)
    u = used & ok
    out[u] = r[u] / np.sqrt(np.clip(1 - h[u], 1e-3, None))
    o = ~used & ok
    out[o] = r[o] / np.sqrt(1 + h[o])
    return out


def _clip(freq, flux, sigma_y, base, order, reffreq, clip_sigma, max_clip_frac, baseband, tau=None):
    """Iterative MAD-scaled sigma clipping at a fixed order, on leave-one-out residuals. Returns the kept mask."""
    used = base.copy()
    nbase = int(base.sum())
    for _ in range(5):
        if used.sum() < _npar(order, tau) + 1:
            break
        r = _loo_residuals(freq, flux, sigma_y, used, order, reffreq, tau)
        scale = max(1.0, 1.4826 * np.median(np.abs(r[used])))
        bad = base & np.isfinite(r) & (np.abs(r) > clip_sigma * scale)
        max_clip = int(np.floor(max_clip_frac * nbase))
        if bad.sum() > max_clip:
            # keep only the worst max_clip outliers
            idx = np.where(bad)[0]
            worst = idx[np.argsort(-np.abs(r[idx]))[:max_clip]]
            bad = np.zeros_like(bad)
            bad[worst] = True
        if baseband is not None:
            # never drop a whole baseband: that is a level offset, not an outlier
            for bb in set(baseband[base]):
                in_bb = base & (baseband == bb)
                if in_bb.sum() > 1 and np.all(bad[in_bb]):
                    bad[in_bb] = False
        new = base & ~bad
        if np.array_equal(new, used):
            break
        used = new
    return used


def _select_order(freq, flux, sigma_y, used, reffreq, max_order, delta_bic, min_order=0, tau=None):
    """
    Lowest order whose BIC no higher order beats by more than delta_bic: every order is compared with the best one
    so far (not only with the previous order). A peaked spectrum has almost no linear term, so order 1 barely
    improves on order 0 while order 2 does by far (NGC6670 / J2022+6136, K band: BIC 2979 / 2974 / 381); a
    step-up that stops at the first non-improvement would keep order 0. With ``tau`` every order has the opacity
    term as one more parameter.
    """
    n = int(used.sum())
    scan = {}
    for k in range(0, max_order + 1):
        if n < _npar(k, tau) + 2:
            break
        _, _, chi2, dof = fit_log_poly(freq[used], flux[used], sigma_y[used], k, reffreq, _sl(tau, used))
        scan[k] = {'chi2': chi2, 'dof': dof, 'chi2_red': chi2 / dof if dof > 0 else np.nan,
                   'bic': chi2 + _npar(k, tau) * np.log(n)}
    order = min(min_order, max(scan)) if scan else 0
    for k in sorted(scan):
        if k > order and scan[order]['bic'] - scan[k]['bic'] > delta_bic:
            order = k
    return order, scan


ROBUST_CLIP_GAIN = 0.5


def _robust_score(freq, flux, sigma_y, base, used, order, reffreq, tau=None):
    """Median |standardized residual| over all usable points of the fit to ``used`` (clipped points included)."""
    if used.sum() < _npar(order, tau) + 1:
        return np.inf
    coeffs, *_ = fit_log_poly(freq[used], flux[used], sigma_y[used], order, reffreq, _sl(tau, used))
    r = _resid_sigma(freq, flux, sigma_y, coeffs, reffreq, tau)
    r = np.abs(np.asarray(r, dtype=float)[base])
    return float(np.median(r[np.isfinite(r)])) if np.isfinite(r).any() else np.inf


def fit_spectrum(freq_hz, flux, err, spw=None, num_sol=None, baseband=None, fitorder='auto', max_order=2,
                 min_snr=5.0, frac_err_floor=0.01, clip_sigma=4.0, delta_bic=10.0, bw_threshold=0.05,
                 max_clip_frac=0.25, exclude_spws=(), freq_all_hz=None, tsys_shape=None, tsys_frac=0.05,
                 robust_clip=True, tau=None):
    """
    Robust log S - log nu polynomial fit to per-spw flux densities.

    fitorder: 'auto' (BIC step-up up to max_order), 'hifv' (NRAO heuristic) or an int / digit string.
    tsys_shape: per point, the fractional flux factor that the switched-power (Tsys) correction would apply,
    normalised to its median over spws (NaN if unknown; syspower.spw_shape). A point is left out when its deviation
    from the fit without it is larger than tsys_frac AND is matched by that factor (opposite sign, size within
    50 %): the deviation is then a Tsys excess of this field in this spw, not the source spectrum (22A-426 S band,
    spw 15 at J2246-1206: -11 % measured, +12.5 % predicted).
    robust_clip: also try the clipping at the lower orders (from 1) and keep a lower order's clip when its fit has
    less than half the median |residual| over all usable points (ROBUST_CLIP_GAIN).
    baseband: per-point baseband labels (never clipped as a whole). freq_all_hz: frequencies of all spws
    (edge check of the model); defaults to freq_hz. Returns a SpectralFit, or None if nothing can be fitted.
    tau: per point, the applied zenith opacity of the spw: the fit then has the opacity term exp(-beta tau) on top
    of the polynomial (one more parameter; polynomial order capped at 2, a cubic and the term are degenerate over
    one band). Use fit_spectrum_opacity, which decides whether the term is kept.
    """
    freq = np.asarray(freq_hz, dtype=float)
    flux = np.asarray(flux, dtype=float)
    err = np.asarray(err, dtype=float) if err is not None else np.full_like(flux, np.nan)
    spw = np.arange(len(flux)) if spw is None else np.asarray(spw, dtype=int)
    bb = np.asarray(baseband, dtype=object) if baseband is not None else None
    freq_all = np.asarray(freq_all_hz, dtype=float) if freq_all_hz is not None else freq
    freq_all = freq_all[np.isfinite(freq_all) & (freq_all > 0)]
    warnings = []

    base = np.isfinite(flux) & (flux > 0) & np.isfinite(freq) & (freq > 0)
    snr = np.where(np.isfinite(err) & (err > 0), flux / np.where(err > 0, err, 1), np.inf)
    base &= snr >= min_snr
    if num_sol is not None:
        ns = np.asarray(num_sol, dtype=float)
        if np.isfinite(ns).any():
            base &= ~(ns < max(3.0, 0.5 * np.nanmedian(ns)))
    base &= ~np.isin(spw, list(exclude_spws))
    if tau is not None:
        tau = np.asarray(tau, dtype=float)
        base &= np.isfinite(tau)
    rejected = [int(s) for s in spw[~base]]
    if base.sum() == 0:
        return None

    sigma_y = log_sigma(flux, err, frac_err_floor)
    reffreq = reference_frequency(freq[base])

    # order limits
    span = freq[base].max() - freq[base].min()
    frac_bw = span / freq[base].mean()
    cap = max_order
    if span < MIN_SPAN_HZ:
        cap = 0
    elif frac_bw < bw_threshold:
        cap = min(cap, 1)
    cap = max(0, min(cap, int(base.sum()) - 3, 3)) if base.sum() >= 3 else 0
    if tau is not None:
        cap = max(0, min(cap, int(base.sum()) - 4, 2))

    # clip at the highest allowed order (a low order would clip the curved band edges), unless a lower order clips
    # to a much better robust fit: a high order can bend onto a group of RFI spws and clip nothing (22A-426 L band,
    # J2246-1206: a cubic through spws 2-4 and 9, chi2_red 57; a power law clips them, chi2_red 2)
    used = _clip(freq, flux, sigma_y, base, cap, reffreq, clip_sigma, max_clip_frac, bb, tau)
    score = _robust_score(freq, flux, sigma_y, base, used, cap, reffreq, tau)
    for k in (range(min(1, cap), cap) if robust_clip else ()):
        used_k = _clip(freq, flux, sigma_y, base, k, reffreq, clip_sigma, max_clip_frac, bb, tau)
        score_k = _robust_score(freq, flux, sigma_y, base, used_k, k, reffreq, tau)
        if score_k < ROBUST_CLIP_GAIN * score:
            used, score = used_k, score_k
            break

    # spws whose deviation is corroborated by a matching Tsys excess (switched power)
    tsys_excluded = []
    if tsys_shape is not None:
        ts = np.asarray(tsys_shape, dtype=float)
        k_loo = min(cap, 2)          # a cubic extrapolates wildly at the band edge
        # (clipped spws too: a Tsys-corroborated deviation is reported as such, not as an outlier)
        for i in np.flatnonzero(base & np.isfinite(ts) & (np.abs(ts) > tsys_frac)):
            keep = used.copy()
            keep[i] = False
            if keep.sum() < _npar(k_loo, tau) + 2:
                continue
            c_, *_ = fit_log_poly(freq[keep], flux[keep], sigma_y[keep], k_loo, reffreq, _sl(tau, keep))
            frac = flux[i] / 10 ** (design_matrix([freq[i]], reffreq, k_loo, _sl(tau, [i])) @ c_)[0] - 1
            if frac * ts[i] < 0 and abs(frac) > tsys_frac and 0.5 <= abs(frac) / abs(ts[i]) <= 1.5:
                tsys_excluded.append(int(i))
        if tsys_excluded:
            used[tsys_excluded] = False
            warnings.append(f"spws {[int(spw[i]) for i in tsys_excluded]} left out: their deviation matches the "
                            f"Tsys excess from the switched power")

    fo = str(fitorder).strip().lower()
    if fo == 'auto':
        # at least a power law when the band allows a slope (as CASA fluxscale and the EVLA pipeline): the fluxscale
        # errors can overstate the spw-to-spw scatter several times, and BIC then cannot tell a clear slope from a
        # flat spectrum (22A-314 Ka: J1835+6119 and J2021+2318 fitted flat; CASA spix -0.15, -0.46)
        order, scan = _select_order(freq, flux, sigma_y, used, reffreq, cap, delta_bic, min_order=min(1, cap),
                                    tau=tau)
    else:
        order = hifv_fitorder(freq[used]) if fo == 'hifv' else int(fo)
        _, scan = _select_order(freq, flux, sigma_y, used, reffreq,
                                min(3 if tau is None else 2, max(order, cap)), np.inf, tau=tau)
        if tau is not None and order > 2:
            warnings.append(f"fitorder {order} with the opacity term: using 2 (a cubic and the term are degenerate)")
            order = 2
        nmax = max(0, int(used.sum()) - 1 - (tau is not None))
        if order > nmax:
            warnings.append(f"fitorder {order} needs more spws than the {int(used.sum())} usable; using {nmax}")
            order = nmax

    # final clip at the chosen order, then fit; lower the order if the model diverges at the band edges
    used = _clip(freq, flux, sigma_y, used, order, reffreq, clip_sigma, max_clip_frac, bb, tau)
    while True:
        coeffs, cov, chi2, dof = fit_log_poly(freq[used], flux[used], sigma_y[used], order, reffreq,
                                              _sl(tau, used))
        if order == 0 or _edge_ok(freq, flux, used, coeffs, reffreq, freq_all, tau):
            break
        warnings.append(f"order {order} model diverges at the band edges; using order {order - 1}")
        order -= 1
    if dof > 0 and chi2 / dof > 3:
        warnings.append(f"poor fit: chi2_red = {chi2 / dof:.1f} at order {order}")

    tsys_spws = [int(spw[i]) for i in tsys_excluded]
    clipped = [int(s) for s in spw[base & ~used] if int(s) not in tsys_spws]
    if len(clipped):
        warnings.append(f"clipped spws {clipped}")
    resid = _resid_sigma(freq, flux, sigma_y, coeffs, reffreq, tau)
    beta = beta_err = 0.0
    if tau is not None:
        beta, beta_err = float(coeffs[-1]), float(np.sqrt(cov[-1, -1]))
        coeffs, cov = coeffs[:order + 1], cov[:order + 1, :order + 1]
    return SpectralFit(order=order, reffreq_hz=reffreq, coeffs=coeffs, cov=cov, chi2=chi2, dof=dof,
                       spw=spw, freq_hz=freq, flux=flux, err=err, used=used, clipped_spws=clipped,
                       rejected_spws=rejected, tsys_excluded=tsys_spws, resid_sigma=resid,
                       order_scan=scan, warnings=warnings, tau=tau, beta=beta, beta_err=beta_err)


# opacity term: minimum span of the applied zenith opacity over the fitted spws (below it the term is a constant,
# degenerate with the flux scale: L to Ku band), minimum significance, and the physical range of
# x = beta / dairmass, the excess zenith opacity in units of the applied one (true tau = (1 + x) tau_applied). The
# lower limit -0.5 (the applied opacity at most twice the true one; plotweather averages a seasonal model with the
# surface weather) keeps a spectrum peaked near 22 GHz from passing as opacity of the wrong sign; the upper one
# allows an applied opacity 4x too low (23A-324: x ~0.5-1.7)
OPACITY_MIN_TAU_SPAN = 0.01
OPACITY_MIN_SNR = 3.0
OPACITY_X_RANGE = (-0.5, 3.0)


def fit_spectrum_opacity(freq_hz, flux, err, tau=None, dairmass=None, min_dairmass=0.2, delta_bic=10.0,
                         min_tau_span=OPACITY_MIN_TAU_SPAN, min_snr_beta=OPACITY_MIN_SNR, x_range=OPACITY_X_RANGE,
                         **kw):
    """
    fit_spectrum, with the atmospheric opacity term when the data call for it.

    The per-spw fluxscale fluxes of a calibrator at a different airmass from the flux calibrator carry the opacity
    that the applied (weather-model) opacity table missed: S_obs = S(nu) exp(-x tau(nu) dairmass), with tau the
    applied zenith opacity per spw, x the fractional error of that opacity and dairmass = airmass(field) -
    airmass(flux calibrator). At K band the term has the shape of the 22 GHz water line, which a cubic follows
    (23A-324 UGC05101 / J0921+6215, Mrk331 / J0019+2021: dairmass ~0.85, x ~0.5-1.1); set as the model, it is
    transferred to the targets and steepens their spectra. Here the term (beta = x dairmass) is fitted with the
    polynomial and left out of the model (SpectralFit.model; SpectralFit.model_obs includes it).

    The fit without the term (fit_spectrum, unchanged) is returned unless all of: tau is known and spans at least
    min_tau_span over the fitted spws; |dairmass| >= min_dairmass; the fit with the term has a BIC lower by more
    than delta_bic (on the spws both fits use); beta / sigma >= min_snr_beta; x = beta / dairmass within x_range
    (a term of the wrong sign is intrinsic curvature, e.g. a peaked spectrum). The term and polynomial curvature are
    partly degenerate: the BIC-selected order (often 2 with the term) gives the smaller, conservative beta; a
    forced power law (fitorder 1) gives the largest. The decision is recorded in fit.opacity either way.
    """
    fit0 = fit_spectrum(freq_hz, flux, err, delta_bic=delta_bic, **kw)
    if fit0 is None:
        return None
    rec = {'applied': False, 'dairmass': None if dairmass is None else float(dairmass),
           'min_dairmass': float(min_dairmass), 'order_without': int(fit0.order)}
    fit0.opacity = rec
    if tau is None:
        rec['reason'] = 'no opacity table'
        return fit0
    tau = np.asarray(tau, dtype=float)
    tu = tau[fit0.used & np.isfinite(tau)]
    rec['tau_span'] = float(np.ptp(tu)) if tu.size else 0.0
    if dairmass is None or not np.isfinite(dairmass):
        rec['reason'] = 'airmass difference unknown'
        return fit0
    if abs(dairmass) < min_dairmass:
        rec['reason'] = f'|airmass difference| {abs(dairmass):.2f} < {min_dairmass:.2f}'
        return fit0
    if rec['tau_span'] < min_tau_span:
        rec['reason'] = f"opacity flat across the fitted spws (span {rec['tau_span']:.3f} < {min_tau_span:.3f})"
        return fit0
    fit1 = fit_spectrum(freq_hz, flux, err, delta_bic=delta_bic, tau=tau, **kw)
    if fit1 is None:
        rec['reason'] = 'fit with the opacity term failed'
        return fit0
    # both models on the spws both fits use
    common = fit0.used & fit1.used
    n = int(common.sum())
    sig = log_sigma(np.asarray(flux, dtype=float), np.asarray(err, dtype=float) if err is not None else
                    np.full(len(flux), np.nan), kw.get('frac_err_floor', 0.01))
    f_, s_ = np.asarray(freq_hz, dtype=float)[common], np.asarray(flux, dtype=float)[common]
    chi0 = fit_log_poly(f_, s_, sig[common], fit0.order, fit0.reffreq_hz)[2]
    chi1 = fit_log_poly(f_, s_, sig[common], fit1.order, fit1.reffreq_hz, tau[common])[2]
    bic0 = chi0 + _npar(fit0.order, None) * np.log(n)
    bic1 = chi1 + _npar(fit1.order, tau) * np.log(n)
    x = fit1.beta / dairmass
    rec.update({'beta': fit1.beta, 'beta_err': fit1.beta_err, 'x': float(x), 'order_with': int(fit1.order),
                'bic_without': float(bic0), 'bic_with': float(bic1), 'delta_bic': float(bic0 - bic1)})
    snr = abs(fit1.beta) / fit1.beta_err if fit1.beta_err > 0 else np.inf
    if bic0 - bic1 <= delta_bic:
        rec['reason'] = f'not significant (BIC lower by {bic0 - bic1:.1f} <= {delta_bic:.0f})'
        return fit0
    if snr < min_snr_beta:
        rec['reason'] = f'not significant (beta / sigma = {snr:.1f} < {min_snr_beta:.0f})'
        return fit0
    if not (x_range[0] < x <= x_range[1]):
        rec['reason'] = (f'unphysical: x = beta / dairmass = {x:+.2f} outside ({x_range[0]}, {x_range[1]}] '
                         f'(intrinsic curvature, not opacity)')
        return fit0
    rec['applied'] = True
    rec['reason'] = 'applied'
    fit1.opacity = rec
    return fit1


def fit_fluxscale_dict(fluxdict, spw_freqs_hz=None, baseband_of_spw=None, fields=None, tsys_shape_by_field=None,
                       tau_by_spw=None, dairmass_by_field=None, opacity_kw=None, **kw):
    """
    Fit every field of a fluxscale result. Returns (out, fits):
    out  -- a copy of fluxdict where each fitted field has fitFluxd/fitFluxdErr/fitRefFreq/spidx/spidxerr/
            covarMat replaced by the new fit (per-spw entries untouched), plus a 'synphly_fit' summary;
    fits -- {field_id: SpectralFit} (fields that could not be fitted are missing).
    tsys_shape_by_field: {field_id: {spw: Tsys shape factor}} (see fit_spectrum).
    tau_by_spw ({spw: applied zenith opacity}) and dairmass_by_field ({field_id: airmass - airmass of the flux
    calibrator}): fit with fit_spectrum_opacity (opacity_kw: its options); None -> fit_spectrum.
    """
    freqs = np.asarray(spw_freqs_hz if spw_freqs_hz is not None else fluxdict.get('freq'), dtype=float)
    out = {k: v for k, v in fluxdict.items()}
    fits = {}
    for fid, v in spw_fluxes_from_dict(fluxdict).items():
        if fields is not None and fid not in {str(f) for f in fields}:
            continue
        bb = [baseband_of_spw.get(int(s), '') for s in v['spw']] if baseband_of_spw else None
        tshape = (tsys_shape_by_field or {}).get(fid)
        ts = (np.array([tshape.get(int(s), tshape.get(str(int(s)), np.nan)) for s in v['spw']], dtype=float)
              if tshape else None)
        args = (freqs[v['spw']], v['flux'], v['err'])
        kws = dict(spw=v['spw'], num_sol=v['num_sol'], baseband=bb, freq_all_hz=freqs, tsys_shape=ts, **kw)
        if tau_by_spw is not None:
            tau = np.array([tau_by_spw.get(int(s), tau_by_spw.get(str(int(s)), np.nan)) for s in v['spw']],
                           dtype=float)
            fit = fit_spectrum_opacity(*args, tau=tau if np.isfinite(tau).any() else None,
                                       dairmass=(dairmass_by_field or {}).get(fid), **(opacity_kw or {}), **kws)
        else:
            fit = fit_spectrum(*args, **kws)
        if fit is None:
            log.warning(f"fluxboot: no usable spws to fit for field {fid}")
            continue
        fit.field_id = fid
        fit.field_name = str(v['entry'].get('fieldName', fid))
        fits[fid] = fit
        entry = dict(v['entry'])
        entry.update({'fitFluxd': fit.S0, 'fitFluxdErr': fit.S0_err, 'fitRefFreq': fit.reffreq_hz,
                      'spidx': fit.spidx, 'spidxerr': fit.spidxerr, 'covarMat': fit.cov,
                      'synphly_fit': fit.summary()})
        out[fid] = entry
    return out, fits


def baseband_offsets(fit, baseband):
    """
    Diagnostic: refit with a free fractional offset per baseband (relative to the first one).
    Returns {baseband: (offset_frac, err_frac)}; empty with fewer than 2 basebands.
    """
    bb = np.asarray(baseband, dtype=object)
    used = fit.used & (bb != '')
    labels = sorted(set(bb[used]))
    if len(labels) < 2:
        return {}
    sigma_y = log_sigma(fit.flux, fit.err, 0.0)[used]
    A = design_matrix(fit.freq_hz[used], fit.reffreq_hz, fit.order, _sl(fit.tau, used))
    ind = np.stack([(bb[used] == lab).astype(float) for lab in labels[1:]], axis=1)
    A = np.hstack([A, ind]) / sigma_y[:, None]
    b = np.log10(fit.flux[used]) / sigma_y
    if A.shape[0] <= A.shape[1]:
        return {}
    c, *_ = np.linalg.lstsq(A, b, rcond=None)
    dof = A.shape[0] - A.shape[1]
    cov = np.linalg.pinv(A.T @ A) * max(1.0, float(np.sum((A @ c - b) ** 2)) / dof)
    out = {labels[0]: (0.0, 0.0)}
    for j, lab in enumerate(labels[1:]):
        k = _npar(fit.order, fit.tau) + j
        off = 10 ** c[k] - 1
        out[lab] = (float(off), float(LN10 * 10 ** c[k] * np.sqrt(cov[k, k])))
    return out


def decorrelation_check(fd_short, fd_inf, spw_freqs_hz=None):
    """
    Compare the per-spw fluxes of the short- and inf-solint fluxscale results (R = inf / short).

    Amplitude gains solved over long intervals are biased low by phase decorrelation, which grows with
    frequency (ln R ~ k nu^2). Verdict per field: 'ok' if |median R - 1| < 0.05, 'warn' if < 0.15,
    else 'bad'.
    """
    freqs = np.asarray(spw_freqs_hz if spw_freqs_hz is not None else fd_short.get('freq'), dtype=float)
    a, b = spw_fluxes_from_dict(fd_short), spw_fluxes_from_dict(fd_inf)
    out = {}
    for fid in sorted(set(a) & set(b), key=int):
        common = np.intersect1d(a[fid]['spw'], b[fid]['spw'])
        if common.size == 0:
            continue
        fs = a[fid]['flux'][np.searchsorted(a[fid]['spw'], common)]
        fi = b[fid]['flux'][np.searchsorted(b[fid]['spw'], common)]
        R = fi / fs
        nu = freqs[common] / 1e9
        med = float(np.median(R))
        k = np.nan
        if common.size >= 3 and np.ptp(nu) > 0:
            k = float(np.polyfit(nu ** 2, np.log(R), 1)[0])
        dev = abs(med - 1)
        verdict = 'ok' if dev < 0.05 else ('warn' if dev < 0.15 else 'bad')
        # vector averaging with baseline phase rms sigma scales the amplitude by exp(-sigma^2/2), and the
        # fluxscale ratio by exp((sigma_ref^2 - sigma_transfer^2)/2): the excess phase rms of the long solve
        phase_rms = float(np.degrees(np.sqrt(2 * abs(np.log(med))))) if med > 0 else np.nan
        out[fid] = {'ratio_median': med, 'ratio_min': float(R.min()), 'ratio_max': float(R.max()),
                    'k_nu2_per_GHz2': k, 'n_spw': int(common.size), 'verdict': verdict,
                    'excess_phase_rms_deg': phase_rms,
                    'field_name': str(a[fid]['entry'].get('fieldName', fid))}
    return out
