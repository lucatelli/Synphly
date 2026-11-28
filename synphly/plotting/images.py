"""
Radio maps of the images of the imaging step (WSClean or tclean FITS images).

plot_radio_map(image, pb_image, residual, outfile, title) draws two panels:
  left   the full field, from the flat-noise image (block-averaged for display), offsets in arcmin, with a box
         around the zoom;
  right  a zoom of ~64 beams on the phase centre, from the primary-beam-corrected image (the flat one if there
         is none), offsets in arcsec, contours from 0.9 x peak down to 6 sigma, 5 sigma, -5 sigma dashed,
         the restoring beam and the rms / peak / beam.
The rms is the MAD standard deviation of the FLAT-NOISE residual (WSClean -MFS-residual.fits, tclean .residual.tt0;
of the flat image when there is no residual). Never of the primary-beam-corrected residual (-MFS-residual-pb.fits):
WSClean's pb products have spikes at the edges of each output channel, which inflate a MAD rms a lot. The
pb-corrected IMAGE is still what the zoom panel, the contours and the peak use.
"""
from __future__ import annotations

import logging
import math
import os

import numpy as np

log = logging.getLogger(__name__)

ZOOM_BEAMS = 64          # width of the zoom panel in beams
MAX_DISPLAY_PX = 2048    # the full-field panel is block-averaged to at most this size


def load_plane(path: str):
    """(2-D float32 array, header info) of a FITS image: cell and centre from the WCS keywords, the restoring
    beam in arcsec, the frequency in GHz."""
    from astropy.io import fits
    with fits.open(path, memmap=True) as hdul:
        hdr = hdul[0].header
        data = hdul[0].data
        while data.ndim > 2:
            data = data[0]
        data = np.asarray(data, dtype=np.float32)
    freq = None
    for i in range(3, int(hdr.get('NAXIS', 2)) + 1):
        if str(hdr.get(f'CTYPE{i}', '')).upper().startswith('FREQ'):
            freq = float(hdr[f'CRVAL{i}']) / 1e9
    info = {'cdelt1': float(hdr.get('CDELT1', -1 / 3600.)) * 3600.0,     # arcsec, signed (RA decreases)
            'cdelt2': float(hdr.get('CDELT2', 1 / 3600.)) * 3600.0,
            'x0': float(hdr.get('CRPIX1', data.shape[1] / 2 + 1)) - 1.0,
            'y0': float(hdr.get('CRPIX2', data.shape[0] / 2 + 1)) - 1.0,
            'bmaj': float(hdr.get('BMAJ', 0.0)) * 3600.0, 'bmin': float(hdr.get('BMIN', 0.0)) * 3600.0,
            'bpa': float(hdr.get('BPA', 0.0)), 'freq_ghz': freq,
            'object': str(hdr.get('OBJECT', '')).strip()}
    return data, info


def mad_std(a, max_samples: int = 4_000_000) -> float:
    """Robust standard deviation 1.4826 x median|a - median(a)| of the finite values (subsampled when large)."""
    v = np.asarray(a, dtype=np.float32).ravel()
    if v.size > max_samples:
        v = v[::int(math.ceil(v.size / max_samples))]
    v = v[np.isfinite(v)]
    v = v[v != 0] if np.count_nonzero(v) > 0.5 * v.size else v     # blanked (zero) pixels outside the beam
    if v.size == 0:
        return 0.0
    return float(1.4826 * np.median(np.abs(v - np.median(v))))


def _zoom_box(shape, info):
    """(y_lo, y_hi, x_lo, x_hi) of the zoom: ZOOM_BEAMS beams centred on the phase centre, inside the image."""
    ny, nx = shape
    cell = abs(info['cdelt2']) or 1.0
    width = int(ZOOM_BEAMS * info['bmaj'] / cell) if info['bmaj'] > 0 else 256
    width = int(min(max(width, 64), nx, ny))
    half = width // 2
    xc = int(round(min(max(info['x0'], half), nx - half)))
    yc = int(round(min(max(info['y0'], half), ny - half)))
    return yc - half, yc - half + width, xc - half, xc - half + width


def _extent(info, y_lo, y_hi, x_lo, x_hi, scale):
    """imshow extent of the pixel box in offsets from the phase centre (arcsec / scale); RA increases to the left."""
    return [(x_lo - 0.5 - info['x0']) * info['cdelt1'] / scale, (x_hi - 0.5 - info['x0']) * info['cdelt1'] / scale,
            (y_lo - 0.5 - info['y0']) * info['cdelt2'] / scale, (y_hi - 0.5 - info['y0']) * info['cdelt2'] / scale]


def _block_mean(data, factor):
    if factor <= 1:
        return data
    ny, nx = (data.shape[0] // factor) * factor, (data.shape[1] // factor) * factor
    d = np.nan_to_num(data[:ny, :nx])
    return d.reshape(ny // factor, factor, nx // factor, factor).mean(axis=(1, 3))


def _norm(data, rms, peak):
    """asinh stretch from 3 sigma to half the peak (morphology-friendly), as in the morphen maps."""
    from astropy.visualization import simple_norm
    vmin = 3.0 * rms if rms > 0 else float(np.nanpercentile(data, 50))
    vmax = max(0.5 * peak, 6.0 * rms, vmin * 1.01 + 1e-12)
    try:
        return simple_norm(data, stretch='asinh', asinh_a=0.075, vmin=vmin, vmax=vmax)
    except TypeError:                          # astropy < 6.1
        return simple_norm(data, stretch='asinh', asinh_a=0.075, min_cut=vmin, max_cut=vmax)


def _unit(v):
    """(scale, unit) to show a flux density v [Jy]: uJy below 1 mJy, mJy below 1 Jy, else Jy."""
    v = abs(v)
    return (1e-6, '\u00b5Jy') if v < 1e-3 else (1e-3, 'mJy') if v < 1.0 else (1.0, 'Jy')


def _flux(v) -> str:
    scale, unit = _unit(v)
    return f'{v / scale:.3g} {unit}'


def _cmap(name='magma_r'):
    """The colour map, transparent below vmin: the grey underlay shows the noise there."""
    import matplotlib
    cmap = matplotlib.colormaps[name].copy()
    cmap.set_under((0, 0, 0, 0))
    cmap.set_bad((0, 0, 0, 0))
    return cmap


def _underlay(ax, data, extent):
    from matplotlib.colors import Normalize
    finite = data[np.isfinite(data)]
    lo, hi = (np.percentile(finite, [0.5, 99.5]) if finite.size else (0, 1))
    ax.imshow(data, origin='lower', cmap='gray', norm=Normalize(lo, hi if hi > lo else lo + 1), alpha=0.5,
              extent=extent, interpolation='nearest')


def flat_residual(path: str) -> str:
    """The flat-noise residual for a primary-beam-corrected one ('<x>-residual-pb.fits' -> '<x>-residual.fits')
    when that file exists; any other path unchanged."""
    if path and path.endswith('-residual-pb.fits'):
        flat = path[:-len('-residual-pb.fits')] + '-residual.fits'
        if os.path.exists(flat):
            return flat
    return path


def _rms(image_data, residual: str = '') -> float:
    """MAD rms of the flat-noise residual (see module doc); of ``image_data`` (the flat image) without a residual."""
    res = flat_residual(residual)
    if res and os.path.exists(res):
        if res.endswith('-pb.fits') or res.endswith('.pbcor.fits'):
            log.warning(f"Only a primary-beam-corrected residual is available ({res}): its edge spikes inflate the rms.")
        return mad_std(load_plane(res)[0])
    return mad_std(image_data)


def image_stats(image: str, pb_image: str = '', residual: str = '') -> dict:
    """{'rms_jy', 'peak_jy' (in the zoom of the pb-corrected image), 'beam_arcsec', 'freq_ghz'} of an image."""
    data, info = load_plane(image)
    rms = _rms(data, residual)
    zdata = load_plane(pb_image)[0] if pb_image and os.path.exists(pb_image) else data
    y_lo, y_hi, x_lo, x_hi = _zoom_box(zdata.shape, info)
    zoom = zdata[y_lo:y_hi, x_lo:x_hi]
    peak = float(np.nanmax(zoom)) if np.isfinite(zoom).any() else float('nan')
    return {'rms_jy': rms, 'peak_jy': peak, 'beam_arcsec': [info['bmaj'], info['bmin'], info['bpa']],
            'freq_ghz': info['freq_ghz']}


def plot_radio_map(image: str, pb_image: str = '', residual: str = '', outfile: str = '', title: str = '') -> dict:
    """Two-panel radio map (see module doc) saved to ``outfile`` (png). Returns image_stats()."""
    import matplotlib
    matplotlib.use('Agg', force=False)
    import matplotlib.pyplot as plt
    from matplotlib.patches import Ellipse, Rectangle
    from mpl_toolkits.axes_grid1 import make_axes_locatable

    data, info = load_plane(image)
    rms = _rms(data, residual)
    has_pb = bool(pb_image) and os.path.exists(pb_image)
    zdata = load_plane(pb_image)[0] if has_pb else data
    y_lo, y_hi, x_lo, x_hi = _zoom_box(data.shape, info)
    zoom = zdata[y_lo:y_hi, x_lo:x_hi]
    peak_full = float(np.nanmax(data)) if np.isfinite(data).any() else 0.0
    peak = float(np.nanmax(zoom)) if np.isfinite(zoom).any() else 0.0

    fig, (ax_f, ax_z) = plt.subplots(1, 2, figsize=(14, 6.6))

    # full field (flat noise), block-averaged for display
    factor = int(math.ceil(max(data.shape) / MAX_DISPLAY_PX))
    shown = _block_mean(data, factor)
    ny, nx = shown.shape[0] * factor, shown.shape[1] * factor
    ext_f = _extent(info, 0, ny, 0, nx, 60.0)
    _underlay(ax_f, shown, ext_f)
    ax_f.imshow(shown, origin='lower', cmap=_cmap(), norm=_norm(shown, rms, peak_full), extent=ext_f,
                interpolation='nearest')
    zx = _extent(info, y_lo, y_hi, x_lo, x_hi, 60.0)
    ax_f.add_patch(Rectangle((min(zx[0], zx[1]), min(zx[2], zx[3])), abs(zx[1] - zx[0]), abs(zx[3] - zx[2]),
                             fill=False, edgecolor='#1f77b4', linewidth=1.2))
    ax_f.set_xlabel(r'$\Delta\alpha$ [arcmin]')
    ax_f.set_ylabel(r'$\Delta\delta$ [arcmin]')
    ax_f.set_title('full field' + ('' if not has_pb else ' (flat noise)'), fontsize=11)

    # zoom (primary-beam corrected)
    ext_z = _extent(info, y_lo, y_hi, x_lo, x_hi, 1.0)
    _underlay(ax_z, zoom, ext_z)
    im = ax_z.imshow(zoom, origin='lower', cmap=_cmap(), norm=_norm(zoom, rms, peak), extent=ext_z,
                     interpolation='nearest')
    if rms > 0:
        try:
            ax_z.contour(zoom, levels=[-5 * rms], colors='k', linewidths=0.8, linestyles='dashed', extent=ext_z)
            ax_z.contour(zoom, levels=[5 * rms], colors='brown', linewidths=0.9, extent=ext_z)
            if 0.9 * peak > 6 * rms:
                ax_z.contour(zoom, levels=np.geomspace(6 * rms, 0.9 * peak, 6),
                             colors=['#000000', '#333333', '#555555', '#777777', '#cccccc', '#ffffff'],
                             linewidths=1.1, extent=ext_z)
        except Exception as e:                                   # noqa: BLE001 - contours are cosmetic
            log.debug(f"contours of {image}: {e}")
    if info['bmaj'] > 0:
        w, h = abs(ext_z[1] - ext_z[0]), abs(ext_z[3] - ext_z[2])
        bx = ext_z[0] - np.sign(ext_z[0] - ext_z[1]) * (0.06 * w + info['bmaj'] / 2)
        by = min(ext_z[2], ext_z[3]) + 0.06 * h + info['bmaj'] / 2
        ax_z.add_patch(Ellipse((bx, by), width=info['bmin'], height=info['bmaj'], angle=-info['bpa'],
                               facecolor='#1f77b4', edgecolor='#0b3d66', alpha=0.85, linewidth=1.0))
    ax_z.set_xlabel(r'$\Delta\alpha$ [arcsec]')
    ax_z.set_ylabel(r'$\Delta\delta$ [arcsec]')
    ax_z.set_title('centre' + (' (primary-beam corrected)' if has_pb else ''), fontsize=11)
    cax = make_axes_locatable(ax_z).append_axes('right', size='4%', pad=0.06)
    cb = fig.colorbar(im, cax=cax)
    scale, unit = _unit(max(abs(peak), 3 * rms))
    cb.set_label(f'{unit}/beam')
    cb.formatter = matplotlib.ticker.FuncFormatter(lambda v, _: f'{v / scale:.3g}')
    cb.update_ticks()
    txt = [f'rms {_flux(rms)}/beam', f'peak {_flux(peak)}/beam']
    if info['bmaj'] > 0:
        txt.append(f"beam {info['bmaj']:.3g}″ × {info['bmin']:.3g}″, PA {info['bpa']:.0f}°")
    if rms > 0:
        txt.append(f'peak / rms {peak / rms:.0f}')
    ax_z.text(0.03, 0.97, '\n'.join(txt), transform=ax_z.transAxes, va='top', ha='left', fontsize=9,
              bbox=dict(boxstyle='round', facecolor='white', alpha=0.8, edgecolor='0.7'))
    if title or info['freq_ghz']:
        fig.suptitle(' — '.join(x for x in (title, f"{info['freq_ghz']:.3f} GHz" if info['freq_ghz'] else '')
                                     if x), fontsize=13)
    fig.tight_layout()
    if outfile:
        os.makedirs(os.path.dirname(outfile) or '.', exist_ok=True)
        fig.savefig(outfile, dpi=200, bbox_inches='tight')
    plt.close(fig)
    return {'rms_jy': rms, 'peak_jy': peak, 'beam_arcsec': [info['bmaj'], info['bmin'], info['bpa']],
            'freq_ghz': info['freq_ghz']}
