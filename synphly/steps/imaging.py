"""
Imaging of the split target MSs, with WSClean (default) or tclean, and a radio map of every image.

The MSs are the final split target MSs (one per target and receiver band with [calibrate] split_per_band; older
all-band splits work too). For each MS:

  geometry   field of view = fov_pb_factor x primary-beam FWHM (1.02 lambda / D), cell = (lambda / B_max) /
             pix_per_beam, at the mean frequency of the MS. Above max_imsize pixels the cell is coarsened to cover
             the same field (fewer pixels per beam; no uv-taper).
  image      <wd>/fields/<field>/images/<ms stem>.<imager>*  (WSClean: -MFS-image.fits, -MFS-image-pb.fits, ...;
             tclean: .image.tt0 etc., exported to FITS). An existing image is not made again.
  map        <wd>/plots/imaging/<ms stem>.<imager>_map.png (synphly.plotting.images.plot_radio_map)
  record     ctx.images (run report)

WSClean runs as an external program (synphly.wsclean: native install or container image).
"""
from __future__ import annotations

import logging
import math
import os
import shutil
import uuid

import numpy as np

from ..casa import exportfits, open_msmd, open_table, tclean

log = logging.getLogger(__name__)

C_LIGHT = 299_792_458.0
RAD2ASEC = 180.0 / math.pi * 3600.0


# ------------------------------------------------------------------------------------------------------
# geometry
# ------------------------------------------------------------------------------------------------------
def ms_geometry(vis: str) -> dict:
    """{freq_hz (mean spw frequency), fmin_hz, fmax_hz, b_max (m, largest distance between the antennas with data),
    dish (m, median DISH_DIAMETER), beam (arcsec, lambda / B_max), pb_fwhm (arcsec, 1.02 lambda / D), band}."""
    from ..bands import bands_of_ms
    with open_msmd(vis) as md:
        freqs = np.array([float(np.mean(md.chanfreqs(s))) for s in range(md.nspw())])
        used = set()
        for scan in md.scannumbers():
            used.update(int(a) for a in md.antennasforscan(int(scan)))
    with open_table(os.path.join(vis, 'ANTENNA')) as tb:
        pos = np.asarray(tb.getcol('POSITION'), dtype=float).T          # (nant, 3), ITRF metres
        diam = np.asarray(tb.getcol('DISH_DIAMETER'), dtype=float)
    idx = sorted(a for a in used if a < len(pos)) or list(range(len(pos)))
    p = pos[idx]
    b_max = float(np.max(np.linalg.norm(p[:, None, :] - p[None, :, :], axis=-1))) if len(p) > 1 else 0.0
    d = diam[idx][diam[idx] > 0]
    dish = float(np.median(d)) if d.size else 25.0
    freq = float(np.mean(freqs))
    lam = C_LIGHT / freq
    try:
        band = '+'.join(bands_of_ms(vis))
    except Exception:                                            # noqa: BLE001 - the band is informative only
        band = ''
    geom = {'freq_hz': freq, 'fmin_hz': float(freqs.min()), 'fmax_hz': float(freqs.max()), 'b_max': b_max,
            'dish': dish, 'beam': lam / b_max * RAD2ASEC if b_max > 0 else float('nan'),
            'pb_fwhm': 1.02 * lam / dish * RAD2ASEC, 'band': band}
    log.info(f"  {os.path.basename(vis)}: band {band or '?'}, nu_mean {freq / 1e9:.3f} GHz, B_max {b_max / 1e3:.2f} km, "
             f"dish {dish:.0f} m -> beam ~{geom['beam']:.3f}\", primary beam FWHM {geom['pb_fwhm'] / 60:.2f}'")
    return geom


def _even(n) -> int:
    n = int(math.ceil(n))
    return n + (n % 2)


def plan_image(geom: dict, fov_pb_factor: float = 1.0, pix_per_beam: float = 5.0, max_imsize: int = 10240) -> dict:
    """{cell (arcsec), imsize (px, even), taper (always '': no uv-taper), fov (arcsec)} for a geometry
    (ms_geometry). Above max_imsize pixels the cell is coarsened to cover the field, without a uv-taper."""
    fov = fov_pb_factor * geom['pb_fwhm']
    cell = geom['beam'] / pix_per_beam
    imsize = _even(fov / cell)
    if imsize > max_imsize:
        imsize = int(max_imsize)
        cell = fov / imsize
        log.info(f"  The field needs more than {max_imsize} px at beam/{pix_per_beam:g}: cell coarsened to "
                 f"{cell:.4f}\" ({geom['beam'] / cell:.1f} px per beam, no uv-taper)")
    plan = {'cell': cell, 'imsize': imsize, 'taper': '', 'fov': fov}
    log.info(f"  Image: FOV {fov / 60:.2f}' ({fov_pb_factor:g} x PB FWHM), cell {cell:.4f}\", {imsize} x {imsize} px")
    return plan


# ------------------------------------------------------------------------------------------------------
# what to image
# ------------------------------------------------------------------------------------------------------
def imaging_mss(ctx) -> list:
    """The final split MSs of the target fields: those of this run (ctx.split_mss), else those on disk."""
    from .statwt import existing_split_mss, target_split_mss
    rec = ctx.split_mss.get('')
    if rec is None:
        rec = existing_split_mss(ctx, '')
    return [ms for ms in target_split_mss(ctx, rec) if os.path.isdir(ms)]


def _stem(ms: str) -> str:
    b = os.path.basename(os.path.normpath(ms))
    return b[:-3] if b.endswith('.ms') else b


# ------------------------------------------------------------------------------------------------------
# imagers
# ------------------------------------------------------------------------------------------------------
def image_wsclean(ctx, ms, plan, geom, wsclean):
    """Image ``ms`` with WSClean; returns the product files (synphly.wsclean.output_names)."""
    from .. import wsclean as ws
    icfg = ctx.cfg.imaging
    img_dir = os.path.join(os.path.dirname(os.path.abspath(ms)), 'images')
    os.makedirs(img_dir, exist_ok=True)
    prefix = os.path.join(img_dir, f'{_stem(ms)}.wsclean')
    out = ws.output_names(prefix, int(icfg.nchan_out))
    if os.path.exists(out['image']):
        log.warning(f"Image {out['image']} exists. Will not image again (delete it to re-image).")
        return out
    tmp_base = icfg.wsclean_temp_dir or img_dir
    tmp = os.path.join(tmp_base, f'wsclean_tmp_{uuid.uuid4().hex[:12]}')
    os.makedirs(tmp, exist_ok=True)
    runtime, sif = wsclean
    try:
        args = ws.wsclean_args(os.path.abspath(ms), prefix, plan, icfg, tmp, threads=icfg.threads,
                               band=geom.get('band', ''))
        cmd = ws.full_command(args, runtime, sif, binds=(os.path.dirname(os.path.abspath(ms)), img_dir, tmp))
        ws.run_wsclean(cmd, os.path.join(ctx.paths.logs, f'wsclean_{_stem(ms)}.log'))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out


def image_tclean(ctx, ms, plan, geom, _wsclean=None):
    """Image ``ms`` with tclean (mtmfs, nterms 2, auto-multithresh), exported to FITS; returns the product files."""
    icfg = ctx.cfg.imaging
    img_dir = os.path.join(os.path.dirname(os.path.abspath(ms)), 'images')
    os.makedirs(img_dir, exist_ok=True)
    imagename = os.path.join(img_dir, f'{_stem(ms)}.tclean')
    out = {'image': imagename + '.image.tt0.fits', 'pb_image': imagename + '.image.tt0.pbcor.fits',
           'residual': imagename + '.residual.tt0.fits', 'model': '', 'psf': ''}
    if os.path.exists(imagename + '.image.tt0'):
        log.warning(f"Image {imagename}.image.tt0 exists. Will not image again (delete it to re-image).")
    else:
        tclean(vis=ms, imagename=imagename, field='', spw='', specmode='mfs', deconvolver='mtmfs', nterms=2,
               scales=[0, 5, 20] if icfg.multiscale else [0], smallscalebias=0.75, gridder='standard',
               imsize=int(plan['imsize']), cell=f"{plan['cell']:.6g}arcsec", weighting='briggs', robust=icfg.robust,
               uvtaper=[f"{plan['taper']:.6g}arcsec"] if plan.get('taper') else [], niter=int(icfg.niter),
               cycleniter=200, gain=0.1, usemask='auto-multithresh', sidelobethreshold=3.0, noisethreshold=6.0,
               lownoisethreshold=4.0, minbeamfrac=0.2, growiterations=75, negativethreshold=0.0,
               pblimit=-0.1, pbcor=bool(icfg.apply_primary_beam), datacolumn='data', interactive=False,
               parallel=icfg.parallel, savemodel='none')
    for ext, key in (('.image.tt0', 'image'), ('.image.tt0.pbcor', 'pb_image'), ('.residual.tt0', 'residual')):
        if os.path.exists(imagename + ext) and not os.path.exists(out[key]):
            exportfits(imagename=imagename + ext, fitsimage=out[key], velocity=True)
    return out


def run_imaging(ctx) -> list:
    """Image the split target MSs (see module doc). Returns the image records (also in ctx.images)."""
    icfg = ctx.cfg.imaging
    mss = imaging_mss(ctx)
    if not mss:
        msg = ("Imaging: no split target MS found (fields/<target>/<target>*.calibrated.ms); the imaging step needs "
               "the split step ([calibrate] do_split = true).")
        log.warning(msg)
        ctx.warnings.append(msg)
        return []
    wsclean = None
    if icfg.imager == 'wsclean':
        from ..wsclean import resolve_wsclean
        wsclean = resolve_wsclean(icfg)
        imager = image_wsclean
    else:
        imager = image_tclean
    log.info(f"Imaging {len(mss)} target MS(s) with {icfg.imager}: " + ', '.join(os.path.basename(m) for m in mss))
    records, errors = [], []
    for ms in mss:
        field = os.path.basename(os.path.dirname(os.path.abspath(ms)))
        log.info(f" ++==>> Imaging {ms}")
        try:
            geom = ms_geometry(ms)
            plan = plan_image(geom, icfg.fov_pb_factor, icfg.pix_per_beam, icfg.max_imsize)
            out = imager(ctx, ms, plan, geom, wsclean)
        except Exception as e:                                   # noqa: BLE001 - collected and raised below
            log.error(f"Imaging of {ms} failed: {type(e).__name__}: {e}")
            errors.append(f"{os.path.basename(ms)}: {type(e).__name__}: {e}")
            continue
        rec = {'field': field, 'band': geom.get('band', ''), 'ms': ms, 'imager': icfg.imager,
               'image': out['image'] if os.path.exists(out['image']) else '',
               'pb_image': out['pb_image'] if os.path.exists(out['pb_image']) else '',
               # the flat-noise residual (not -residual-pb): the rms of the map and the report is measured on it
               'residual': out['residual'] if os.path.exists(out['residual']) else '',
               'map': '', 'imsize': int(plan['imsize']), 'cell_arcsec': float(plan['cell']),
               'taper_arcsec': plan['taper'] or None, 'fov_arcmin': plan['fov'] / 60.0,
               'freq_ghz': geom['freq_hz'] / 1e9, 'rms_jy': None, 'peak_jy': None, 'beam_arcsec': None}
        if rec['image']:
            try:
                from ..plotting.images import image_stats, plot_radio_map
                if ctx.cfg.plotting.plot_backend != 'none':
                    mapfile = os.path.join(ctx.paths.plots, 'imaging', f"{_stem(ms)}.{icfg.imager}_map.png")
                    stats = plot_radio_map(rec['image'], rec['pb_image'], rec['residual'], mapfile,
                                           title=f"{field} ({rec['band'] or '?'} band, {icfg.imager})")
                    rec['map'] = mapfile
                else:
                    stats = image_stats(rec['image'], rec['pb_image'], rec['residual'])
                rec.update(rms_jy=stats['rms_jy'], peak_jy=stats['peak_jy'], beam_arcsec=stats['beam_arcsec'])
                log.info(f"  {field} {rec['band']}: rms {1e6 * stats['rms_jy']:.1f} uJy/beam, "
                         f"peak {1e3 * stats['peak_jy']:.3g} mJy/beam" + (f", map {rec['map']}" if rec['map'] else ''))
            except Exception as e:                               # noqa: BLE001 - the map is optional
                log.warning(f"Could not make the map of {rec['image']}: {type(e).__name__}: {e}")
        else:
            errors.append(f"{os.path.basename(ms)}: no image was written ({out['image']})")
        records.append(rec)
    done = {r['ms'] for r in records}
    ctx.images = [r for r in (getattr(ctx, 'images', None) or []) if r.get('ms') not in done] + records
    if errors:
        raise RuntimeError(f"Imaging failed for {len(errors)} of {len(mss)} MS(s):\n  - " + '\n  - '.join(errors))
    return records
