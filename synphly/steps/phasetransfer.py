"""
Phase-transfer diagnostic (``[calibrate] do_phase_transfer_diagnostic``): estimate the phase decorrelation of the
targets from the short phase solutions of each phase calibrator (synphly.calib.phasetransfer). Read-only: it reads
the allcal_p_short table; nothing is solved or applied. A failure is a warning.

Output per phase calibrator and pass: ctx.phase_transfer[i][field], calibration/<i>_phase_transfer.json,
plots/<i>_phase_transfer_<name>_<id>.{pdf,png}; with several receiver bands in the MS, one summary per band (keyed
'<field>:<band>', plots <..>_<id>_<band>). A warning when the estimated target coherence at the top of
the band is below TARGET_COHERENCE_WARN.
"""
from __future__ import annotations

import json
import logging
import os

import numpy as np

from ..bands import bands_from_spws
from ..calib import phasetransfer
from ..calib.spectral import vla_baseband_of_spw
from ..casa import open_msmd, open_table
from . import _plots

log = logging.getLogger(__name__)

TARGET_COHERENCE_WARN = 0.95


def diagnose(ctx, table, vis, i):
    if not ctx.cfg.calibrate.do_phase_transfer_diagnostic:
        return
    try:
        from .ms_info import field_model
        from .setjy_fluxcal import spw_mean_freqs
        fm = field_model(ctx)
        with open_table(table) as tb:
            cols = {c: tb.getcol(c) for c in ('FIELD_ID', 'TIME', 'SCAN_NUMBER', 'ANTENNA1', 'SPECTRAL_WINDOW_ID',
                                              'CPARAM', 'FLAG', 'SNR')}
        with open_msmd(vis) as msmd:
            names = list(msmd.namesforspws())
        bb = vla_baseband_of_spw(names)
        freqs = np.asarray(spw_mean_freqs(vis), dtype=float)
        # several receiver bands: one summary per band (the residual-vs-frequency trend is per band)
        bands = bands_from_spws(names, freqs)
        multi = len(bands) > 1
        out = {}
        for fid in fm.ids('phase'):
            m = cols['FIELD_ID'] == fid
            if len(np.unique(cols['SCAN_NUMBER'][m])) < 3:
                log.info(f"Phase-transfer diagnostic: field {fid} has fewer than 3 scans; skipped.")
                continue
            res = phasetransfer.phase_transfer_residuals(
                cols['TIME'][m], cols['SCAN_NUMBER'][m], cols['ANTENNA1'][m], cols['SPECTRAL_WINDOW_ID'][m],
                cols['CPARAM'][:, :, m], cols['FLAG'][:, :, m], snr=cols['SNR'][:, :, m])
            for b, spws_b in bands.items():
                res_b = {k: v for k, v in res.items() if int(k) in set(spws_b)} if multi else res
                s = phasetransfer.summarize(res_b, freqs, bb)
                if not s:
                    continue
                name = fm.records[fid].name + (f' [{b}]' if multi else '')
                s['field_name'] = name
                if multi:
                    s['band'] = b
                out[f'{fid}:{b}' if multi else str(fid)] = s
                out_spw = (f" Outlier spws (left out): {s['outlier_spws']}." if s.get('outlier_spws') else '')
                if s['saturated']:
                    msg = (f"Phase transfer from {name} ({fid}), pass {i}: residual phase between calibrator "
                           f"visits {s['sigma_deg'][0]:.0f}-{s['sigma_deg'][-1]:.0f} deg over the band, hardly "
                           f"growing with frequency: the phases are close to random between visits (saturated). "
                           f"Measured coherence of a held-out calibrator scan {s['coherence_low']:.2f}-"
                           f"{s['coherence_high']:.2f}. Phase referencing at this cycle time has largely failed for "
                           f"its targets: self-calibration is required (no target estimate)." + out_spw)
                    log.warning(msg)
                    ctx.warnings.append(msg)
                else:
                    msg = (f"Phase transfer from {name} ({fid}), pass {i}: residual phase between calibrator "
                           f"visits {s['sigma_ref_deg']:.0f} deg at {s['ref_ghz']:.1f} GHz "
                           f"({s['deg_per_ghz']:.2f} deg/GHz). Target coherence estimate "
                           f"{s['target_coherence_low']:.3f}-{s['target_coherence_high']:.3f} over the band, "
                           f"spectral-index bias {s['target_alpha_bias']:+.3f} (upper limit: coherence "
                           f"{s['coherence_low']:.3f}-{s['coherence_high']:.3f}, bias {s['alpha_bias']:+.3f})."
                           + out_spw)
                if s['saturated']:
                    pass
                elif s['target_coherence_high'] < TARGET_COHERENCE_WARN:
                    msg += " The targets lose flux increasingly with frequency: consider self-calibration."
                    log.warning(msg)
                    ctx.warnings.append(msg)
                else:
                    log.info(msg)
                safe = str(fm.records[fid].name).replace('+', 'p').replace('=', '_').replace(' ', '_')
                safe = safe.replace('/', '_')
                tag = f'{fid}_{b}' if multi else f'{fid}'
                _plots.phase_transfer(ctx, s, os.path.join(ctx.paths.plots, f'{i}_phase_transfer_{safe}_{tag}.pdf'),
                                      title=f'{name} ({fid}), pass {i}: phase transfer to the targets '
                                            f'(from {os.path.basename(table)})')
        ctx.phase_transfer[str(i)] = out
        with open(os.path.join(ctx.paths.calibration, f'{i}_phase_transfer.json'), 'w') as f:
            json.dump(out, f, indent=2)
    except Exception as e:
        log.warning(f"Phase-transfer diagnostic not done for pass {i}: {e}")
