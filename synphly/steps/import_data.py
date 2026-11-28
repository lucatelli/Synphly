"""
Working directory setup and data import (ported from v0.5 ``helper_functions.py``:
set_working_dir, import_data).
"""
from __future__ import annotations

import logging
import os
import time

import numpy as np

from ..casa import hanningsmooth, importasdm, mstransform, open_ms, open_msmd

log = logging.getLogger(__name__)


def set_working_dir(ctx):
    """Create the working directory and its flags/, calibration/ and plots/ sub-directories."""
    working_directory = ctx.paths.working_directory
    if not os.path.exists(working_directory):
        log.info(f"{working_directory} does not exist, making one")
        os.makedirs(working_directory)
    else:
        log.info(f"Working directory {working_directory} already exists")

    for folder in [ctx.paths.flags, ctx.paths.calibration, ctx.paths.plots]:
        if not os.path.exists(folder):
            log.info(f"Dir {folder} does not exist. Will create one")
            os.makedirs(folder)
        else:
            log.info(f"Dir {folder} exists. Will not create one")


def missing_ms_message(vis, asdm_file) -> str:
    """Why neither the MS nor the SDM can be used, with the MSs found in the working directory."""
    wd = os.path.dirname(vis)
    others = sorted(f for f in os.listdir(wd) if f.endswith('.ms')) if os.path.isdir(wd) else []
    msg = (f"The MS {vis} does not exist and the SDM to import it from does not exist either "
           f"(asdm_file = {asdm_file!r}).\nThe MS used is always <working_directory>/<experiment_name>.ms.")
    if others:
        names = ', '.join(f'"{f[:-3]}"' for f in others)
        msg += f"\nMSs in the working directory: {names}. To use one, set experiment_name to its name (without .ms)."
    return msg


def _write_listobs(vis):
    """<vis>_listobs.txt (informational only; a failure is a warning)."""
    listfile = vis.replace(".ms", "_listobs.txt")
    if os.path.exists(listfile):
        log.info(f"Listobs file {listfile} exists")
        return
    try:
        log.info(f"Making {listfile}")
        with open_ms(vis) as ms:
            ms.summary(verbose=True, listfile=listfile)
        if os.path.isfile(listfile):
            log.info("A file containing listobs output is saved.")
        else:
            log.info("The listobs output was not saved in a .list file. Please check the CASA log.")
    except Exception as e:     # the listobs text file is informational only
        log.warning(f"Error {e} occurred when making the listobs file {listfile} (not needed by the run)")


def select_science_spws(cfg, vis):
    """synphly.spwselect.SpwSelection of the imported MS ``vis`` for [globals] science_spws."""
    from ..fields import FieldModel
    from ..spwselect import select_spws
    return select_spws(FieldModel.from_ms(vis), cfg.globals.science_spws,
                       flag_pointing=cfg.flagging.do_flag_pointing_scans)


def cal_ms_name(vis, selected: bool, hanning: bool) -> str:
    """The MS made from the imported ``vis``: <name>[_sci][_hs].ms (_sci: spws left out; _hs: Hanning)."""
    return vis[:-3] + ('_sci' if selected else '') + ('_hs' if hanning else '') + '.ms'


def existing_cal_ms(cfg, vis) -> str:
    """Read-only guess of the MS to calibrate (synphly info, run --dry-run): the first existing one of
    <name>_sci_hs.ms, <name>_sci.ms, <name>_hs.ms, <name>.ms allowed by science_spws and the Hanning switches."""
    from ..config import hanning_requested
    sel = [True, False] if cfg.globals.science_spws != 'all' else [False]
    hs = [True, False] if hanning_requested(cfg) else [False]
    for a in sel:
        for b in hs:
            cand = cal_ms_name(vis, a, b)
            if os.path.exists(cand):
                return cand
    return vis


def import_data(ctx):
    """
    Make the measurement set from the SDM (if it does not exist), write its listobs, leave out the spws that are
    only in setup scans ([globals] science_spws, synphly.spwselect), optionally Hanning-smooth, and write the
    listobs of the MS to calibrate. Returns the MS to calibrate:
      nothing left out:  ``<name>.ms`` or ``<name>_hs.ms`` (as before v0.8);
      spws left out:     ``<name>_sci.ms`` or ``<name>_sci_hs.ms`` (one mstransform: spw selection + Hanning).
    The imported MS is never modified. Raises if importasdm, the selection or the smoothing fails (v0.5 logged and
    continued; 03 bug 11).
    """
    vis = ctx.vis
    asdm_file = ctx.cfg.globals.asdm_file
    importasdm_starttime = time.time()
    if not os.path.exists(vis):
        if not asdm_file or not os.path.exists(asdm_file):
            raise FileNotFoundError(missing_ms_message(vis, asdm_file))
        try:
            log.info(f"Making {vis}")
            importasdm(asdm=asdm_file, vis=vis,
                       process_syspower=True, process_caldevice=True, process_pointing=True,
                       process_flags=True, applyflags=True, savecmds=True, flagbackup=True,
                       verbose=True, with_pointing_correction=True,
                       outfile=vis.replace('.ms', '.flagonline.txt'))
        except Exception as e:
            log.critical(f"{vis} not made due to error:{e}")
            raise
    else:
        log.info(f"{vis} exists, will not make a new one")

    # the listobs of the imported MS: every scan and spw, also those left out below
    _write_listobs(vis)

    sel = select_science_spws(ctx.cfg, vis)
    ctx.spw_selection = sel.to_dict()
    if sel.warning:
        log.warning(f"science_spws: {sel.warning}")
    hanning = _hanning_enabled(ctx, vis, spws=sel.kept)

    if sel.dropped:
        vis_for_cal = cal_ms_name(vis, True, hanning)
        for line in sel.describe():
            log.info(f"Left out of the calibration: {line}")
        if os.path.exists(vis_for_cal):
            log.info(f"{vis_for_cal} exists. Will not make it again")
        else:
            log.info(f"Making {vis_for_cal}: spws {sel.kept_selection} of {vis}"
                     f"{' with Hanning smoothing' if hanning else ''} (renumbered: {sel.renumbering()})")
            try:
                mstransform(vis=vis, outputvis=vis_for_cal, spw=sel.kept_selection, datacolumn='all',
                            hanning=hanning, keepflags=True, reindex=True)
            except Exception as e:
                log.critical(f"Error {e} occurred when making {vis_for_cal}.")
                raise
        _check_nspw(vis_for_cal, len(sel.kept))
    elif hanning:
        vis_hs = cal_ms_name(vis, False, True)
        if not os.path.exists(vis_hs):
            try:
                log.info(f"Running Hanning smoothing on {vis}")
                hanningsmooth(vis=vis, outputvis=vis_hs)
                log.info(f"Hanning smoothing done on {vis}")
                log.info("Setting to vis file to Hanning smoothed version [*_hs.ms]")
            except Exception as e:
                log.critical(f"Error {e} occurred when running hanningsmooth.")
                raise
        else:
            log.info(f"{vis_hs} exists. Will not run hanningsmooth")
        vis_for_cal = vis_hs
    else:
        vis_for_cal = vis

    if vis_for_cal != vis:
        _write_listobs(vis_for_cal)

    importasdm_endtime = time.time()
    log.info(f"Exec time for data handle/conversion took "
             f"{(importasdm_endtime - importasdm_starttime) / 60:.2f} minutes")
    return vis_for_cal


def _check_nspw(vis, expected):
    try:
        with open_msmd(vis) as msmd:
            n = int(msmd.nspw())
    except Exception as e:
        log.warning(f"Could not read the spws of {vis} ({e})")
        return
    if n != expected:
        log.warning(f"{vis} has {n} spws, {expected} were selected: the spw renumbering in the log is not exact "
                    f"(check its listobs).")


def _hanning_enabled(ctx, vis, spws=None) -> bool:
    """
    config.hanning_for_band with the band from [calibrate] band, or the bands of the MS (synphly.bands): with
    hanning_mode 'auto' it is on if ANY band of the MS asks for it (an L+S+C+X MS is smoothed as a whole; harmless
    for the continuum of the C/X spws). spws: only the bands of these spws count (the spws kept by science_spws).
    """
    from ..bands import bands_of_ms
    from ..config import hanning_for_band
    band = ctx.cfg.calibrate.band
    bands = [band]
    if not band and ctx.cfg.globals.hanning_mode == 'auto' and not ctx.cfg.globals.do_hanning:
        try:
            bands = [b for b, s in bands_of_ms(vis).items() if spws is None or set(s) & set(spws)]
        except Exception as e:
            log.warning(f"Could not find the bands of {vis} for hanning_mode = 'auto' ({e}); no Hanning smoothing.")
            return False
    on = any(hanning_for_band(ctx.cfg, b) for b in bands)
    log.info(f"Hanning smoothing: {'on' if on else 'off'} (do_hanning = {ctx.cfg.globals.do_hanning}, "
             f"hanning_mode = '{ctx.cfg.globals.hanning_mode}', band(s) {', '.join(b or '?' for b in bands)})")
    return on
