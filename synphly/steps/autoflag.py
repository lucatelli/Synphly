"""
Automatic flagging of calibrated data (clip, rflag, tfcrop) and flag reporting.

Ported from v0.5 ``flagging.py`` (clip_data, run_rflag, apply_tfcrop, report_flag).
"""
from __future__ import annotations

import logging
import os

from ..casa import flagdata, flagmanager

log = logging.getLogger(__name__)


def report_flag(summary, axis):
    log.info("  ++==>> Reporting flag statistics.")
    try:
        for id, stats in summary[axis].items():
            log.info('%s %s: %5.1f percent flagged' % (
                axis, id, 100. * stats['flagged'] / stats['total']))
    except Exception as e:
        log.info(f"Exception {e} while reporting flags")


def record_flags(ctx, key, summary):
    """Store a flagdata summary in ``ctx.flag_data_steps[key]`` (as v0.5) and the per-field fractions
    in ``ctx.flag_fractions[key]`` (persisted)."""
    ctx.flag_data_steps[key] = summary.copy()
    try:
        ctx.flag_fractions[key] = {f: (s['flagged'] / s['total'] if s['total'] else 0.0)
                                   for f, s in summary.get('field', {}).items()}
    except (AttributeError, KeyError, TypeError) as e:
        log.debug(f"Could not compute the flag fractions for {key}: {e}")


def static_mask_fractions(vis, field) -> dict:
    """{spw id (str): fraction of its channels flagged in every row of ``field``} (a static channel mask: edge
    channels, a manual mask, a channel lost for the whole observation). {} when the summary has no per-channel
    counts."""
    try:
        s = flagdata(vis=vis, mode='summary', field=field, spwchan=True)
        chans = (s or {}).get('spw:channel', {})
    except Exception as e:
        log.warning(f"Could not read the per-channel flags of {vis} ({e}); growfreq is not adjusted.")
        return {}
    n, full = {}, {}
    for key, c in chans.items():
        spw = str(key).split(':')[0]
        n[spw] = n.get(spw, 0) + 1
        if c.get('total', 0) and c.get('flagged', 0) >= c['total']:
            full[spw] = full.get(spw, 0) + 1
    return {spw: full.get(spw, 0) / n[spw] for spw in n}


def extend_masked(vis, field, growtime, growfreq, **kw):
    """flagdata(mode='extend') whose growfreq applies to the channels that are not statically masked.

    CASA's growfreq counts the flagged channels among all channels, so a spw with a fraction f of its channels
    always flagged (edge channels, manual or census mask) is wiped as soon as f exceeds growfreq, even when the
    preceding step added nothing (GJ3323: spws 33 and 49, 78-81 % masked, lost at clip_corrected_1). Each spw
    gets g' = 100 f + growfreq (1 - f): the same fraction of its unmasked channels. Spws with the same g' share one
    call. Without any static mask (or per-channel counts) this is the single call with spw=''."""
    fr = static_mask_fractions(vis, field)
    groups = {}
    for spw, f in fr.items():
        groups.setdefault(round(100.0 * f + growfreq * (1.0 - f), 1) if f > 0 else float(growfreq), []).append(spw)
    if not fr or set(groups) == {float(growfreq)}:
        flagdata(vis=vis, mode='extend', field=field, spw='', growtime=growtime, growfreq=growfreq, **kw)
        return
    raised = {g: s for g, s in groups.items() if g != float(growfreq)}
    log.info(f"  extend: growfreq {growfreq} applied to the unmasked channels; raised for "
             + '; '.join(f"spw {','.join(sorted(s, key=int))} -> {g}" for g, s in sorted(raised.items())))
    for g, spws in sorted(groups.items()):
        flagdata(vis=vis, mode='extend', field=field, spw=','.join(sorted(spws, key=int)), growtime=growtime,
                 growfreq=g, **kw)


def clip_data(ctx, vis, field,
              datacolumn='data', clipminmax=(0, 20),
              i=1):
    log.info(" ++==>> Flagging the data with clip mode...")
    log.info(f"        Clipping data in the range {clipminmax}")
    log.info(f" ++==>> Fields to be flagged: {field}")
    flagdata(vis=vis, mode='clip', field=field, spw='',
             datacolumn=datacolumn, clipzeros=True, clipoutside=True,
             extendflags=False,
             clipminmax=list(clipminmax),
             action='apply', flagbackup=False, savepars=False)
    fl = ctx.cfg.flagging
    extend_masked(vis, field, fl.growtime_clip, fl.growfreq_clip,
                  action='apply', datacolumn=datacolumn,
                  combinescans=False, flagbackup=False, extendpols=True)
    summary_after_clip_corrected = flagdata(vis=vis, mode='summary')
    record_flags(ctx, f'clip_corrected_{i}', summary_after_clip_corrected)


def run_rflag(ctx, vis, field, datacolumn_to_flag='corrected',
              timedevscale=4.0, freqdevscale=5.0,
              versionname='applycal_before_rflag',
              i=1, growtime=80.0, growfreq=80.0):
    log.info("Running rflag")

    if os.path.exists(f"{vis}.flagversions/flags.{versionname}/"):
        log.info(f" --==>> Restoring flags from {vis}.flagversions/flags.{versionname}/")
        flagmanager(vis=vis, mode='restore', versionname=versionname)
    else:
        log.info('    ** Creating flag backup before rflag...')
        flagmanager(vis=vis, mode='save',
                    versionname=versionname,
                    comment='Applycal before rflag.')

    summary_before_rflag = flagdata(vis=vis, mode='summary')
    report_flag(summary_before_rflag, 'field')

    try:
        log.info(f" ++==>> Flagging column {datacolumn_to_flag}")
        flagdata(vis=vis, mode='rflag', field=field, spw='', display='report',
                 datacolumn=datacolumn_to_flag, ntime='scan', combinescans=False,
                 extendflags=False, winsize=5, maxnpieces=5,
                 timedevscale=timedevscale, freqdevscale=freqdevscale,
                 flagnearfreq=False, flagneartime=False, growaround=False,
                 action='apply', flagbackup=False, savepars=True
                 )

        extend_masked(vis, field, growtime, growfreq,
                      datacolumn=datacolumn_to_flag, ntime='scan',
                      action='apply', display='report',
                      flagbackup=False, extendpols=True)
    except Exception as e:
        # (v0.5 logged this and continued, leaving the data unflagged without any other sign)
        log.error(f"Exception {e} occurred while running flagdata (rflag) on field(s) {field} of {vis}")
        raise

    summary_after_rflag = flagdata(vis=vis, mode='summary')
    record_flags(ctx, f'cal_rflag_{i}', summary_after_rflag)
    report_flag(summary_after_rflag, 'field')


def apply_tfcrop(ctx, vis, field, datacolumn_to_flag='corrected',
                 winsize=5, maxnpieces=5,
                 timecutoff=4.0, freqcutoff=4.0,
                 versionname='applycal_before_tfcrop',
                 i=1, growtime=80.0, growfreq=80.0):
    log.info("  ++==>> Applying tfcrop...")
    log.info(f"  ++==>> Using {datacolumn_to_flag} column for flagging")
    log.info("  ++==>> Creating flag backup before tfcrop...")

    if os.path.exists(f"{vis}.flagversions/flags.{versionname}/"):
        log.info(f" --==>> Restoring flags from {vis}.flagversions/flags.{versionname}/")
        flagmanager(vis=vis, mode='restore', versionname=versionname)
    else:
        log.info(' ++==>> Creating flag backup before tfcrop...')
        flagmanager(vis=vis, mode='save',
                    versionname=versionname,
                    comment='Applycal before tfcrop.')

    summary_before_tfcrop = flagdata(vis=vis, mode='summary')
    report_flag(summary_before_tfcrop, 'field')

    if datacolumn_to_flag == 'residual' or datacolumn_to_flag == 'RESIDUAL':
        log.info(" ++==>> The residual column is selected for flagging. Setting freqfit to line.")
        freqfit = 'line'
    else:
        freqfit = 'poly'

    flagdata(vis=vis, mode='tfcrop', field=field, spw='',
             datacolumn=datacolumn_to_flag, ntime='scan', combinescans=False,
             extendflags=False, winsize=winsize, maxnpieces=maxnpieces,
             flagnearfreq=False,
             flagneartime=False, growaround=True,
             timecutoff=timecutoff, freqcutoff=freqcutoff,
             freqfit=freqfit,
             action='apply', flagbackup=False, savepars=False,
             )
    log.info('  ++==>> Extending flags from tfcrop...')
    extend_masked(vis, field, growtime, growfreq,
                  datacolumn=datacolumn_to_flag, ntime='scan',
                  action='apply', display='report',
                  flagbackup=False, growaround=True, extendpols=False)

    summary_after_tfcrop = flagdata(vis=vis, mode='summary')
    record_flags(ctx, f'cal_tfcrop_{i}', summary_after_tfcrop)
    report_flag(summary_after_tfcrop, 'field')


def flag_calibrators(ctx, i):
    """The v0.5 main.py block run after cal_phases_amplitudes(i): tfcrop or rflag on the calibrators."""
    cfg = ctx.cfg.flagging
    if cfg.cals_flag_mode_strategy == 'tfcrop':
        apply_tfcrop(ctx, vis=ctx.vis_for_cal, field=ctx.calibrators_all,
                     datacolumn_to_flag=cfg.cals_datacolumn_to_flag,
                     timecutoff=cfg.tfcrop_timecutoff_cals,
                     freqcutoff=cfg.tfcrop_freqcutoff_cals,
                     versionname=f'tfcrop_gains_apply_{i}',
                     i=i, growtime=cfg.growtime_cals, growfreq=cfg.growfreq_cals)
    if cfg.cals_flag_mode_strategy == 'rflag':
        run_rflag(ctx, vis=ctx.vis_for_cal, field=ctx.calibrators_all,
                  datacolumn_to_flag=cfg.cals_datacolumn_to_flag,
                  timedevscale=cfg.rflag_timedevscale_cals,
                  freqdevscale=cfg.rflag_freqdevscale_cals,
                  versionname=f'rflag_gains_apply_{i}',
                  i=i, growtime=cfg.growtime_cals, growfreq=cfg.growfreq_cals)


def flag_science(ctx):
    """The v0.5 main.py ``do_flag_science`` block (flagging part): tfcrop or rflag on the targets."""
    cfg = ctx.cfg.flagging
    if cfg.science_flag_mode_strategy == 'tfcrop':
        apply_tfcrop(ctx, vis=ctx.vis_for_cal, field=ctx.target,
                     datacolumn_to_flag=cfg.science_datacolumn_to_flag,
                     timecutoff=cfg.tfcrop_timecutoff_science,
                     freqcutoff=cfg.tfcrop_freqcutoff_science,
                     versionname='tfcrop_science',
                     i='final', growtime=cfg.growtime_science, growfreq=cfg.growfreq_science)
    if cfg.science_flag_mode_strategy == 'rflag':
        run_rflag(ctx, vis=ctx.vis_for_cal, field=ctx.target,
                  datacolumn_to_flag=cfg.science_datacolumn_to_flag,
                  timedevscale=cfg.rflag_timedevscale_science,
                  freqdevscale=cfg.rflag_freqdevscale_science,  # v0.5 passed the time threshold (03 bug 2)
                  versionname='rflag_science',
                  i='final', growtime=cfg.growtime_science, growfreq=cfg.growfreq_science)


def report_science_flags(ctx):
    log.info(' ++==> Reporting data flagged final.')
    summary_final = flagdata(vis=ctx.vis_for_cal, mode='summary', field=ctx.target)
    report_flag(summary_final, 'field')
