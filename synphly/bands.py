"""
synphly.bands
=============
Receiver band of every spectral window, for observations with several VLA receivers in one MS (e.g. L + S + C + X).
A single-band MS gives one band with all its spws, and every per-band path then reduces to the single-band one.

The band comes from the spw name ('EVLA_X#A1C1#64' -> 'X'; the K, Ka and Ku receivers map to the flux-model letters
K, A and U), or from the spw frequency when the name has no receiver (synphly.prepare.guess_band).

band_of_spw(names, freqs_hz) -> {spw: band}
bands_from_spws(names, freqs_hz) -> {band: [spws]}   (ordered by frequency)
bands_of_ms(vis) -> {band: [spws]}
"""
from __future__ import annotations

import re

import numpy as np

# receiver name in the VLA spw names -> flux-model band letter (synphly.config.VALID_BANDS)
_RECEIVER_BAND = {'4': 'P', 'P': 'P', 'L': 'L', 'S': 'S', 'C': 'C', 'X': 'X', 'KU': 'U', 'U': 'U', 'K': 'K',
                  'KA': 'A', 'A': 'A', 'Q': 'Q'}


def _guess(freq_hz):
    from .prepare import guess_band
    return guess_band(freq_hz)


def band_of_spw(names, freqs_hz):
    """{spw: band} from the spw names (receiver prefix), else from the spw mean frequency."""
    out = {}
    names = list(names) if names is not None else []
    for spw, f in enumerate(np.asarray(freqs_hz, dtype=float)):
        band = ''
        if spw < len(names):
            m = re.match(r'EVLA_([A-Za-z0-9]+)#', str(names[spw]))
            if m:
                band = _RECEIVER_BAND.get(m.group(1).upper(), '')
        out[spw] = band or _guess(f)
    return out


def bands_from_spws(names, freqs_hz):
    """{band: [spws]}, bands ordered by their lowest frequency, spws in id order."""
    freqs = np.asarray(freqs_hz, dtype=float)
    groups = {}
    for spw, band in band_of_spw(names, freqs).items():
        groups.setdefault(band, []).append(spw)
    def lowest(spws):
        f = freqs[spws]
        return float(np.nanmin(f)) if np.isfinite(f).any() else np.inf
    return dict(sorted(groups.items(), key=lambda kv: lowest(kv[1])))


def bands_of_ms(vis):
    """{band: [spws]} of a measurement set (read only)."""
    from .casa import open_msmd
    with open_msmd(vis) as msmd:
        try:
            names = list(msmd.namesforspws())
        except AttributeError:          # (test doubles without spw names: bands from the frequencies)
            names = []
        freqs = [float(np.mean(msmd.chanfreqs(s))) for s in range(msmd.nspw())]
    return bands_from_spws(names, freqs)


def spw_names(vis):
    """The spw names of a measurement set, or [] if they cannot be read (bands then come from the frequencies)."""
    from .casa import open_msmd
    try:
        with open_msmd(vis) as msmd:
            return list(msmd.namesforspws())
    except Exception:
        return []


def spw_selection(spws):
    """CASA spw selection string for a list of spw ids ('' for an empty list)."""
    return ','.join(str(int(s)) for s in spws)
