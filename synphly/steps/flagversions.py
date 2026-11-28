"""
Flag-version helpers.

The v0.5 version names are kept (the restore-on-rerun logic and existing working directories depend on them).
``save_flag_version`` deletes an existing version of the same name before saving it: CASA ``flagmanager``
otherwise renames the old one to ``<name>.old.<timestamp>``, and those copies piled up on every re-run
(03 issue 15). Restores are unchanged: every place where v0.5 restores a version before re-saving it still
restores it first; the delete happens only at the (later) save, after which the saved content is the same as
the version CASA would have written.
"""
from __future__ import annotations

import logging
import os

import numpy as np

from ..casa import flagmanager, open_table

log = logging.getLogger(__name__)


def flag_version_exists(vis: str, versionname: str) -> bool:
    return os.path.exists(f"{vis}.flagversions/flags.{versionname}")


def save_flag_version(vis: str, versionname: str, comment: str = '') -> None:
    """flagmanager(mode='save'), replacing an existing version of the same name."""
    if flag_version_exists(vis, versionname):
        log.info(f"Replacing the existing flag version '{versionname}' of {vis}.")
        flagmanager(vis=vis, mode='delete', versionname=versionname)
    flagmanager(vis=vis, mode='save', versionname=versionname, comment=comment)


def restore_field_flags(vis: str, versionname: str, field_ids, chunk_rows: int = 100000) -> int:
    """
    Restore the flags of a saved flag version for the rows of the given fields only (flagmanager can restore only
    the whole MS). The version table has one row per MS row (same order). Returns the number of rows restored.

    The rows are read per DATA_DESC_ID (one FLAG shape each) through row selections: spws with different channel
    counts (e.g. 128 and 256) give FLAG a variable shape, and a getcol over rows of two shapes fails.
    """
    table = f"{vis}.flagversions/flags.{versionname}"
    if not os.path.exists(table):
        raise FileNotFoundError(f"no flag version '{versionname}' for {vis}")
    fids = {int(f) for f in field_ids}
    n_done = 0
    with open_table(vis, nomodify=False) as ms, open_table(table) as fv:
        nrow = ms.nrows()
        if fv.nrows() != nrow:
            raise RuntimeError(f"flag version '{versionname}' has {fv.nrows()} rows, the MS {nrow}")
        sel = np.isin(ms.getcol('FIELD_ID'), list(fids))
        ddid = ms.getcol('DATA_DESC_ID')
        cols = [c for c in ('FLAG', 'FLAG_ROW') if c in fv.colnames()]
        for d in np.unique(ddid[sel]):
            rows = np.flatnonzero(sel & (ddid == d))
            for start in range(0, rows.size, chunk_rows):
                chunk = [int(r) for r in rows[start:start + chunk_rows]]
                msub, fsub = ms.selectrows(chunk), fv.selectrows(chunk)
                try:
                    for col in cols:
                        msub.putcol(col, fsub.getcol(col))
                finally:
                    msub.close()
                    fsub.close()
                n_done += len(chunk)
    return n_done
