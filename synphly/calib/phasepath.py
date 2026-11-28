"""
synphly.calib.phasepath
=======================
Path-consistent interpolation of the scan-averaged phases between two phase-calibrator visits. Pure numpy.

The targets get the phase calibrator's scan phases (allcal_p_inf), interpolated linearly in time by applycal, each
spw and polarisation on its own and along the shortest arc. A tropospheric path change dL between two visits changes
the phase by 360 deg * nu * dL / c. When that exceeds 180 deg in a spw (dL > lambda / 2: 19 mm at 8 GHz), the
shortest arc is the wrong way round: at the top of the band the interpolated phase runs backwards while at the bottom
it runs forwards. The target then carries a phase step inside the band that grows to 180 deg at mid-scan
(23A-324, C band, A configuration: 11 % of antenna x spw of one target scan).

The change of all spws of one receiver band is fitted with a single path (phase = 2 pi nu L / c, no offset). Over a
wide band the fit is unique, and the number of turns k that the wrapped change of a spw misses follows. A dense
copy of the table, with solutions inserted between the two visits along the path-consistent phase
phi0 + f * (wrapped change + 2 pi k), makes applycal's own linear interpolation follow the right arc.

When the fit is not unique (narrow fractional bandwidth: the neighbouring lobes, one wavelength of path away, fit
almost as well) or not coherent, the antenna is left as it is. A single spw that does not follow the fitted path of
its antenna (an outlier solution) is left as it is too.

fit_path(z, freq_hz) -> (path_m, coherence, unique)
densify(time, field, scan, antenna, spw, cparam, flag, freq_hz, ...) -> (new rows, report)
"""
from __future__ import annotations

import numpy as np

C_M_S = 299792458.0
MAX_PATH_M = 0.15            # search range of the path change between two visits
MIN_COHERENCE = 0.8          # of the single-path fit over the band
MIN_MARGIN = 0.15            # best fit minus the best fit one lobe (or more) away
MAX_STEP_DEG = 45.0          # largest phase step between two consecutive solutions of the dense table
MIN_SPWS = 4
MAX_RESIDUAL_DEG = 60.0      # a spw further than this from the fitted path (after adding its turns) is an outlier


def fit_path(z, freq_hz, max_path_m=MAX_PATH_M, min_coherence=MIN_COHERENCE, min_margin=MIN_MARGIN):
    """
    Fit phase = 2 pi nu L / c (no offset) to the phasors ``z`` of a phase change per spw (nan = no solution).
    Returns (L in m, coherence of the fit, unique). ``unique`` is False when fewer than MIN_SPWS spws are valid,
    the coherence is below ``min_coherence``, or a path at least half a wavelength away fits within ``min_margin``.
    """
    z = np.asarray(z, dtype=complex)
    f = np.asarray(freq_hz, dtype=float)
    ok = np.isfinite(z) & (np.abs(z) > 0) & np.isfinite(f)
    if ok.sum() < MIN_SPWS:
        return 0.0, 0.0, False
    zz = z[ok] / np.abs(z[ok])
    ff = f[ok]
    lam = C_M_S / ff.max()
    grid = np.arange(-max_path_m, max_path_m + lam / 144, lam / 72)        # 5 deg steps at the top of the band
    coh = (np.exp(-2j * np.pi * np.outer(grid, ff) / C_M_S) @ zz).real / ok.sum()
    k = int(coh.argmax())
    best = float(coh[k])
    far = np.abs(grid - grid[k]) > 0.5 * C_M_S / ff.mean()
    second = float(coh[far].max()) if far.any() else -1.0
    unique = bool(best >= min_coherence and best - second >= min_margin)
    return float(grid[k]), best, unique


def densify(time, field, scan, antenna, spw, cparam, flag, freq_hz, fields=None, groups=None,
            max_step_deg=MAX_STEP_DEG):
    """
    Rows to insert into a per-scan phase table so that linear interpolation follows the path-consistent phase.

    Inputs are the columns of the table (cparam/flag: npol x 1 x nrow); ``freq_hz`` the mean frequency per spw id;
    ``fields`` the field ids to treat (default all); ``groups`` {name: [spws]} fitted separately (receiver bands;
    default one group with every spw). A field/group is skipped when a scan has more than one solution per
    (antenna, spw): the table must be scan-averaged.

    Returns (new, report):
      new     {'time': (n,), 'template': (n,) row to copy the other columns from, 'cparam': (npol, 1, n),
               'flag': (npol, 1, n)}; n = 0 when nothing is aliased
      report  list of {'field', 'group', 'scans': [s0, s1], 'gap_s', 'n_aliased' (antenna x spw x pol),
               'n_inserted' (solution times), 'antennas': {ant: {'path_mm', 'n_spw'}}, 'not_unique': [ant]}
              one entry per pair of visits with aliased solutions
    """
    time = np.asarray(time, dtype=float)
    field = np.asarray(field).astype(int)
    scan = np.asarray(scan).astype(int)
    antenna = np.asarray(antenna).astype(int)
    spw = np.asarray(spw).astype(int)
    g = np.asarray(cparam)[:, 0, :]
    fl = np.asarray(flag, dtype=bool)[:, 0, :]
    freq = np.asarray(freq_hz, dtype=float)
    npol = g.shape[0]
    if groups is None:
        groups = {'': sorted(set(spw.tolist()))}
    if fields is None:
        fields = sorted(set(field.tolist()))

    new_t, new_tpl, new_g, new_f, report = [], [], [], [], []
    for fid in fields:
        for gname, gspws in groups.items():
            gspws = np.asarray(sorted(gspws), dtype=int)
            m = (field == fid) & np.isin(spw, gspws)
            if not m.any():
                continue
            rows = np.where(m)[0]
            scans = np.unique(scan[rows])
            # row index per (scan, antenna, spw); more than one solution per scan -> not a per-scan table
            index, t_scan, ok_table = {}, {}, True
            for s in scans:
                r = rows[scan[rows] == s]
                key = antenna[r].astype(np.int64) * 100000 + spw[r]
                if len(np.unique(key)) != len(key):
                    ok_table = False
                    break
                index[int(s)] = dict(zip(zip(antenna[r].tolist(), spw[r].tolist()), r.tolist()))
                t_scan[int(s)] = float(np.median(time[r]))
            if not ok_table:
                continue
            order = sorted(index, key=lambda s: t_scan[s])
            for s0, s1 in zip(order[:-1], order[1:]):
                i0, i1 = index[s0], index[s1]
                ants = sorted({a for a, _ in i0} & {a for a, _ in i1})
                turns = {}                    # (ant, spw) -> k per pol
                ants_rep, not_unique, n_aliased, max_change = {}, [], 0, 0.0
                for a in ants:
                    d = np.full((npol, gspws.size), np.nan + 0j)
                    for j, s in enumerate(gspws.tolist()):
                        r0, r1 = i0.get((a, s)), i1.get((a, s))
                        if r0 is None or r1 is None:
                            continue
                        bad = fl[:, r0] | fl[:, r1] | (np.abs(g[:, r0]) == 0) | (np.abs(g[:, r1]) == 0)
                        x = g[:, r1] * np.conj(g[:, r0])
                        d[:, j] = np.where(bad, np.nan, x / np.where(np.abs(x) > 0, np.abs(x), 1))
                    valid = np.isfinite(d)
                    if not valid.any():
                        continue
                    dm = np.where(valid, d, 0).sum(axis=0)
                    dm = np.where(valid.any(axis=0), dm, np.nan)
                    path, coh, unique = fit_path(dm, freq[gspws])
                    wrapped = np.angle(np.where(valid, d, 1))
                    max_change = max(max_change, float(np.abs(wrapped[valid]).max()))
                    if not unique:
                        if coh > 0 and np.abs(wrapped[valid]).max() > np.pi / 2:
                            not_unique.append(int(a))
                        continue
                    true = 2 * np.pi * freq[gspws] * path / C_M_S
                    k = np.where(valid, np.round((true[None, :] - wrapped) / (2 * np.pi)), 0)
                    # an outlier solution (far from the fitted path also after adding its turns) is left alone
                    k = np.where(np.abs(true[None, :] - wrapped - 2 * np.pi * k) > np.radians(MAX_RESIDUAL_DEG), 0, k)
                    if (k != 0).any():
                        n_aliased += int((k != 0).sum())
                        ants_rep[int(a)] = {'path_mm': round(1e3 * path, 2), 'n_spw': int((k != 0).any(axis=0).sum())}
                        for j, s in enumerate(gspws.tolist()):
                            if (k[:, j] != 0).any():
                                turns[(a, s)] = k[:, j]
                                max_change = max(max_change, float(np.abs(wrapped[:, j] + 2 * np.pi * k[:, j]).max()))
                if not turns:
                    continue
                n_int = int(np.ceil(np.degrees(max_change) / max_step_deg))
                fracs = np.arange(1, n_int) / n_int
                for (a, s), r0 in i0.items():
                    r1 = i1.get((a, s))
                    if r1 is None:
                        continue
                    k = turns.get((a, s), np.zeros(npol))
                    x = g[:, r1] * np.conj(g[:, r0])
                    change = np.angle(x) + 2 * np.pi * k
                    a0, a1 = np.abs(g[:, r0]), np.abs(g[:, r1])
                    bad = fl[:, r0] | fl[:, r1]
                    for f in fracs:
                        new_t.append(time[r0] + f * (time[r1] - time[r0]))
                        new_tpl.append(r0)
                        new_g.append((a0 + f * (a1 - a0)) * np.exp(1j * (np.angle(g[:, r0]) + f * change)))
                        new_f.append(bad)
                report.append({'field': int(fid), 'group': gname, 'scans': [int(s0), int(s1)],
                               'gap_s': round(t_scan[s1] - t_scan[s0], 1), 'n_aliased': n_aliased,
                               'n_inserted': int(len(fracs)), 'antennas': ants_rep, 'not_unique': not_unique})
    n = len(new_t)
    new = {'time': np.asarray(new_t, dtype=float), 'template': np.asarray(new_tpl, dtype=int),
           'cparam': (np.asarray(new_g, dtype=complex).T.reshape(npol, 1, n) if n
                      else np.zeros((npol, 1, 0), complex)),
           'flag': (np.asarray(new_f, dtype=bool).T.reshape(npol, 1, n) if n else np.zeros((npol, 1, 0), bool))}
    return new, report
