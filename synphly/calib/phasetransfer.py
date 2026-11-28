"""
synphly.calib.phasetransfer
===========================
Phase-transfer diagnostic: how much phase decorrelation do the targets suffer? Pure numpy.

The targets get the phase calibrator's scan-averaged phases, interpolated linearly in time between its scans
(allcal_p_inf). Phase wander between two calibrator visits is not removed and decorrelates the target. This
estimates it from the short (e.g. 18 s) phase solutions of the phase calibrator: each interior calibrator scan is
treated as a pseudo-target, its phases are predicted from the scan-averaged phases of the neighbouring scans (as a
target gets them), and the residual is compared with its own short solutions.

Per spw: the baseline residual phase rms sigma (the reference antenna cancels in antenna differences), the
expected coherence of the target visibilities C = exp(-sigma^2 / 2), and with sigma proportional to frequency the
spectral-index bias of the targets d ln C / d ln nu = -sigma^2 (radians). The thermal noise of the short solutions
(from their SNR) is subtracted. The held-out scan is twice as far from its neighbours as a target is, so these
numbers are an upper limit; for tropospheric (Kolmogorov) phase wander the rms grows as gap^(5/6), and the target
estimate is the upper limit scaled by 2^(-5/6) = 0.56.

The coherence of the held-out scan is also measured directly, <cos(baseline residual)> corrected for the thermal
noise, which stays valid when the residuals are not small or not Gaussian. When the residual is large (> 60 deg) or
does not grow with frequency as a tropospheric phase does, the phases between visits are close to random
(saturated; fully random wrapped phases give 104 deg): the exp(-sigma^2/2) model and the target scaling do not
apply, no target estimate is given, and phase referencing at this cycle time has largely failed.

phase_transfer_residuals(time, scan, antenna, spw, cparam, flag, snr=None) -> {spw: {'sigma_rad', 'n'}}
summarize(res, spw_freq_hz, baseband_of_spw=None) -> dict
"""
from __future__ import annotations

import numpy as np

KOLMOGOROV_TARGET_SCALE = 2 ** (-5 / 6)      # target gap = half the held-out gap; rms ~ gap^(5/6)
SATURATION_DEG = 60.0                        # above this the residual phases are far from small/Gaussian


def _scan_means(t, ph, sc):
    """Per scan: mean time and vector-mean phase."""
    out = {}
    for s in np.unique(sc):
        m = sc == s
        z = np.exp(1j * ph[m]).mean()
        if abs(z) > 0:
            out[int(s)] = (float(t[m].mean()), np.angle(z))
    return out


def phase_transfer_residuals(time, scan, antenna, spw, cparam, flag, snr=None):
    """
    Residual phases of each interior phase-calibrator scan with respect to the prediction from its neighbouring
    scans, per (spw, time), as baseline (antenna-difference) statistics.
    Inputs are columns of a phase-only gain table restricted to ONE field (cparam/flag: npol x 1 x nrow).
    Returns {spw: {'sigma_rad': baseline residual rms, 'coherence': <cos(baseline residual)> (noise corrected),
    'n': number of (time, baseline) samples}}.
    """
    time = np.asarray(time, dtype=float)
    scan = np.asarray(scan).astype(int)
    antenna = np.asarray(antenna).astype(int)
    spw = np.asarray(spw).astype(int)
    c = np.asarray(cparam)
    f = np.asarray(flag, dtype=bool)
    q = None if snr is None else np.asarray(snr, dtype=float)
    if c.ndim == 3:
        c, f = c[:, 0, :], f[:, 0, :]
        q = None if q is None else q[:, 0, :]
    out = {}
    for s in np.unique(spw):
        resid = {}                                   # (pol, rounded time) -> {antenna: residual phase}
        noise = []                                   # per-solution phase noise variance 1/SNR^2 (rad^2)
        for pol in range(c.shape[0]):
            for a in np.unique(antenna[spw == s]):
                m = (spw == s) & (antenna == a) & ~f[pol]
                if m.sum() < 3:
                    continue
                t, ph, sc = time[m], np.angle(c[pol, m]), scan[m]
                means = _scan_means(t, ph, sc)
                order = sorted(means, key=lambda k: means[k][0])
                for j in range(1, len(order) - 1):
                    (t0, p0), (t1, p1) = means[order[j - 1]], means[order[j + 1]]
                    dp = np.angle(np.exp(1j * (p1 - p0)))            # unwrapped step between the neighbours
                    sel = sc == order[j]
                    pred = p0 + dp * (t[sel] - t0) / (t1 - t0)
                    r = np.angle(np.exp(1j * (ph[sel] - pred)))
                    for tt, rr in zip(np.round(t[sel], 1), r):
                        resid.setdefault((pol, tt), {})[int(a)] = rr
                    if q is not None:
                        qs = q[pol, m][sel]
                        noise.extend((1.0 / qs[qs > 0] ** 2).tolist())
        d2, cs, n = [], [], 0
        for _, by_ant in resid.items():
            r = np.array(list(by_ant.values()))
            if r.size < 2:
                continue
            z = np.exp(1j * r)
            # mean over antenna pairs of the squared wrapped difference
            diff = np.angle(z[:, None] * np.conj(z[None, :]))
            iu = np.triu_indices(r.size, 1)
            d2.append(np.mean(diff[iu] ** 2))
            cs.append(np.mean(np.cos(diff[iu])))
            n += iu[0].size
        if d2:
            # a baseline difference carries the noise of two antenna solutions (variance 2 v, coherence exp(-v))
            v = np.mean(noise) if noise else 0.0
            var = np.mean(d2) - 2 * v
            coh = float(min(1.0, np.mean(cs) / np.exp(-v)))
            out[int(s)] = {'sigma_rad': float(np.sqrt(max(var, 0.0))), 'coherence': coh, 'n': int(n)}
    return out


def summarize(res, spw_freq_hz, baseband_of_spw=None):
    """
    Per spw: frequency, sigma (deg), coherence; a fit sigma = s * nu (phase noise scaling with frequency, as for
    tropospheric phases); the coherence at the band edges and the spectral-index bias -sigma^2 at the log-mean
    frequency. Returns a JSON-safe dict (empty if nothing was measured).
    """
    if not res:
        return {}
    spws = np.array(sorted(res), dtype=int)
    freq = np.asarray(spw_freq_hz, dtype=float)[spws]
    order = np.argsort(freq)
    spws, freq = spws[order], freq[order]
    sig = np.array([res[int(s)]['sigma_rad'] for s in spws])
    w = np.array([res[int(s)]['n'] for s in spws], dtype=float)
    coh_direct = np.array([res[int(s)].get('coherence', np.nan) for s in spws])
    fg = freq / 1e9
    # outlier spws (e.g. RFI: 22A-426 S band spws 1-2) are left out of the trend and of the saturation test: more
    # than 3 MAD from a trend through the origin, iterated once
    good = np.ones(sig.size, dtype=bool)
    for _ in range(2):
        slope = float(np.sum((w * sig * fg)[good]) / np.sum((w * fg ** 2)[good]))
        dev = sig - slope * fg
        mad = 1.4826 * np.median(np.abs(dev[good] - np.median(dev[good])))
        good = np.abs(dev - np.median(dev[good])) <= max(3 * mad, np.radians(2.0))
    slope = float(np.sum((w * sig * fg)[good]) / np.sum((w * fg ** 2)[good]))  # least squares through the origin
    nu_ref = float(10 ** np.mean(np.log10(fg)))
    sig_ref = slope * nu_ref
    coh = np.exp(-sig ** 2 / 2)
    lo, hi = fg.min(), fg.max()
    bbs = {}
    for s, c in zip(spws, coh):
        bbs.setdefault((baseband_of_spw or {}).get(int(s), 'all'), []).append(float(c))
    k = KOLMOGOROV_TARGET_SCALE
    # saturation: large residual, or one that does not grow with frequency (tropospheric phase ~ nu); the growth
    # test compares the lowest and highest quarter of the band, only where the residual is clearly above the noise
    sig_deg = np.degrees(sig)
    sg, fgg, cg = sig[good], fg[good], coh_direct[good]
    q = max(1, sg.size // 4)
    growth = np.nan
    if sg.size >= 4 and np.median(np.degrees(sg)) > 20:
        f_lo, f_hi = fgg[:q].mean(), fgg[-q:].mean()
        growth = float((sg[-q:].mean() / sg[:q].mean() - 1) / (f_hi / f_lo - 1))
    saturated = bool(np.median(np.degrees(sg)) > SATURATION_DEG or (np.isfinite(growth) and growth < 0.5))
    lo_q, hi_q = cg[:q], cg[-q:]
    out = {'spw': spws.tolist(), 'freq_ghz': fg.tolist(), 'sigma_deg': sig_deg.tolist(),
           'coherence': coh.tolist(), 'coherence_direct': coh_direct.tolist(),
           'deg_per_ghz': float(np.degrees(slope)), 'ref_ghz': nu_ref, 'sigma_ref_deg': float(np.degrees(sig_ref)),
           'growth_vs_nu': growth, 'saturated': saturated,
           'outlier_spws': [int(s) for s in spws[~good]],
           # held-out calibrator scan (upper limit for the targets); measured coherence at the band edges
           'coherence_low': float(np.nanmean(lo_q)) if saturated else float(np.exp(-(slope * lo) ** 2 / 2)),
           'coherence_high': float(np.nanmean(hi_q)) if saturated else float(np.exp(-(slope * hi) ** 2 / 2)),
           'alpha_bias': None if saturated else float(-sig_ref ** 2),
           # target estimate (Kolmogorov scaling to half the gap); not defined when saturated
           'target_coherence_low': None if saturated else float(np.exp(-(k * slope * lo) ** 2 / 2)),
           'target_coherence_high': None if saturated else float(np.exp(-(k * slope * hi) ** 2 / 2)),
           'target_alpha_bias': None if saturated else float(-(k * sig_ref) ** 2),
           'coherence_by_baseband': {k_: float(np.mean(v)) for k_, v in sorted(bbs.items())}}
    return out
