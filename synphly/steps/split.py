"""
Split every field of the calibrated MS into ``<wd>/fields/<field>/<field>.calibrated<iter>.ms``
(ported from v0.5 ``helper_functions.split_fields``); with several receiver bands, one MS per field and band,
``<field>/<field>_<band>.calibrated<iter>.ms`` ([calibrate] split_per_band).
"""
from __future__ import annotations

import logging
import os

from ..casa import listobs, split
from .ms_info import get_fields
from .preflag import is_null_selection

log = logging.getLogger(__name__)


def _bands_to_split(ctx, vis):
    """[(band, spw selection)] to split: [('', '')] (one MS with all spws) for a single-band MS, when
    [calibrate] split_per_band is off, or when the bands cannot be read."""
    if not getattr(ctx.cfg.calibrate, 'split_per_band', True):
        return [('', '')]
    try:
        from ..bands import bands_of_ms, spw_selection
        bands = bands_of_ms(vis)
    except Exception as e:
        log.warning(f"Could not read the receiver bands of {vis} ({e}); splitting all spws together.")
        return [('', '')]
    if len(bands) <= 1:
        return [('', '')]
    log.info("Splitting per receiver band: " + ', '.join(f"{b} (spws {spw_selection(s)})" for b, s in bands.items()))
    return [(b, spw_selection(s)) for b, s in bands.items()]


def split_plan(ctx, vis_to_split, iter=''):
    """[(field_id, field_name, band, spw selection, outputvis)] of every split MS (the naming of split_fields)."""
    ms_all = listobs(vis=vis_to_split)
    all_ms_fields_ids, all_ms_fields_names = get_fields(ms_all, 'field')
    bands = _bands_to_split(ctx, vis_to_split)
    plan = []
    for field_id, field_to_split in zip(all_ms_fields_ids, all_ms_fields_names):
        formated_field = field_to_split.replace(' ', '').replace('/', '')
        for band, spw in bands:
            stem = f"{formated_field}_{band}" if band else formated_field
            plan.append((field_id, field_to_split, band, spw,
                         f'{ctx.paths.fields}/{formated_field}/{stem}.calibrated{iter}.ms'))
    return plan


def split_fields(ctx, vis_to_split, iter=''):
    """Split the CORRECTED column of each field (by field ID). Existing outputs are not recreated.
    Several receiver bands (and [calibrate] split_per_band): one MS per field and band,
    ``<field>/<field>_<band>.calibrated<iter>.ms``; otherwise ``<field>/<field>.calibrated<iter>.ms``.
    A field (or field and band) without rows is skipped; any other split failure raises after all were tried.

    Returns [(field_id, outputvis)] of the MSs written or already present (also kept in ``ctx.split_mss[iter]``,
    for statwt)."""
    plan = split_plan(ctx, vis_to_split, iter)

    fields_split_dir = ctx.paths.fields
    if not os.path.exists(fields_split_dir):
        log.info("Creating directory fields/.")
        os.makedirs(fields_split_dir)
    failed, done = [], []
    for field_id, field_to_split, band, spw, outputvis in plan:
        os.makedirs(os.path.dirname(outputvis), exist_ok=True)
        what = f"{field_to_split} (ID {field_id}{f', {band} band' if band else ''})"
        try:
            if os.path.exists(outputvis):
                log.info(f"{os.path.basename(outputvis)} exists. Will not create a new one.")
                done.append((str(field_id), outputvis))
                continue
            log.info(f"Splitting field {what} into -->> {outputvis}")
            kw = {'spw': spw} if spw else {}
            split(vis=vis_to_split, outputvis=outputvis, datacolumn='corrected', field=str(field_id), **kw)
            done.append((str(field_id), outputvis))
        except Exception as e:
            if is_null_selection(e):     # a field ID (or field in a band) without rows: nothing to split
                log.info(f"Field {what} has no rows to split ({e}).")
                continue
            log.error(f"Split of field {what} failed: {e}")
            failed.append(f"{what}: {e}")
    ctx.split_mss[iter] = [list(d) for d in done]
    # (v0.5 logged a failed split and finished the run as if it had worked)
    if failed:
        raise RuntimeError(f"split failed for {len(failed)} field(s): " + '; '.join(failed))
    return done
