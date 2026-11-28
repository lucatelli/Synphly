"""
Index of the plots of a run, for the run report: every file under ``<wd>/plots`` is put in the report section it
belongs to, from its path and name only (no change to the plotting code, so the report also works for older runs).

Sections: flux, phase, flagging, array, caltables, visibilities, images, other (anything not matched, so no plot is
lost). The png / jpg / pdf variants of the same plot are one entry (the raster one is shown, the pdf linked).

Thumbnails (make_thumbnails): <wd>/plots/.thumbs/<path>.jpg, at most 480 px, remade only when the plot is newer.
"""
from __future__ import annotations

import logging
import os
import re

log = logging.getLogger(__name__)

RASTER = ('.png', '.jpg', '.jpeg')
THUMB_DIR = '.thumbs'
THUMB_PX = 480

SECTIONS = ('flux', 'phase', 'flagging', 'array', 'caltables', 'visibilities', 'images', 'other')

_CALTABLE = re.compile(r'^(\d+)_(.+?)_(?:(?:time|chan|freq)_(?:amp|phase|delay|snr)|ant\d+_delay)')
_PASS = re.compile(r'(?:^|_)(?:iter_|cal_|pass_)?(\d)(?:_|$)')


def _classify(rel: str) -> tuple:
    """(section, group, tags) of a plot path relative to <wd>/plots."""
    parts = rel.split('/')
    base = os.path.splitext(parts[-1])[0]
    if parts[0] == 'imaging':
        return 'images', '', {}
    if parts[0] == 'calibration':
        m = _CALTABLE.match(base)
        if m:
            return 'caltables', f"{m.group(1)}_{m.group(2)}", {'pass': m.group(1), 'table': m.group(2)}
        return 'caltables', base, {}
    if parts[0] in ('after', 'before'):
        kind = parts[1] if len(parts) > 2 else 'uv'
        m = re.search(r'_field_(.+?)_(after|before|final|science)', base)
        field = m.group(1) if m else ''
        p = re.search(r'(?:iter|cal)_(\d)$', base)
        tags = {'stage': parts[0], 'kind': kind, 'field': field, 'pass': p.group(1) if p else ''}
        if 'final_science' in base:
            tags['pass'] = 'final'
        return 'visibilities', f"{parts[0]}/{kind}", tags
    if len(parts) == 1:
        if re.search(r'fluxboot_fit|bootstrap_breakdown|flux_density_model|flux_density_bootstrap', base):
            m = re.match(r'^(\d)_', base)
            return 'flux', '', {'pass': m.group(1) if m else ''}
        if 'phase_transfer' in base:
            m = re.match(r'^(\d)_phase_transfer_.+_([A-Za-z]+)$', base)
            return 'phase', '', {'pass': m.group(1) if m else '', 'band': m.group(2) if m else ''}
        if base.startswith('flag_stats'):
            return 'flagging', '', {}
        if base.startswith('_plotant') or base.endswith('_weather'):
            return 'array', '', {}
    return 'other', parts[0] if len(parts) > 1 else '', {}


def _caption(key: str) -> str:
    """A caption from the plot path without its extension."""
    return os.path.basename(key).replace('_', ' ').strip()


def index_plots(plots_dir: str, wd: str) -> list:
    """[{section, group, caption, tags, path, pdf, thumb}] of the plots under ``plots_dir``; paths relative to
    ``wd``. ``path`` is the raster file ('' when there is only a pdf), ``pdf`` the pdf variant ('' if none)."""
    if not os.path.isdir(plots_dir):
        return []
    stems = {}
    for root, dirs, files in os.walk(plots_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.'))
        for fn in sorted(files):
            ext = os.path.splitext(fn)[1].lower()
            if ext not in RASTER + ('.pdf',):
                continue
            full = os.path.join(root, fn)
            rel_plot = os.path.relpath(full, plots_dir).replace(os.sep, '/')
            key = os.path.splitext(rel_plot)[0]
            d = stems.setdefault(key, {'raster': '', 'pdf': ''})
            if ext == '.pdf':
                d['pdf'] = full
            elif not d['raster'] or ext == '.png':
                d['raster'] = full
    out = []
    for key, d in sorted(stems.items()):
        section, group, tags = _classify(key + os.path.splitext(d['raster'] or d['pdf'])[1])
        rel = lambda p: os.path.relpath(p, wd).replace(os.sep, '/') if p else ''      # noqa: E731
        out.append({'section': section, 'group': group, 'caption': _caption(key), 'tags': tags,
                    'path': rel(d['raster']), 'pdf': rel(d['pdf']), 'thumb': ''})
    return out


def thumb_path(wd: str, rel_path: str) -> str:
    """<wd>/plots/.thumbs/<path under plots, '/' -> '__'>.jpg"""
    sub = rel_path[len('plots/'):] if rel_path.startswith('plots/') else rel_path
    return os.path.join(wd, 'plots', THUMB_DIR, sub.replace('/', '__').rsplit('.', 1)[0] + '.jpg')


def make_thumbnails(index: list, wd: str) -> int:
    """Set entry['thumb'] (relative to wd) for every raster plot, making missing or outdated thumbnails with Pillow.
    A plot whose thumbnail cannot be made keeps thumb = its own path. Returns the number of thumbnails made."""
    try:
        from PIL import Image
    except ImportError:
        Image = None
    made = 0
    for e in index:
        if not e['path']:
            continue
        src = os.path.join(wd, e['path'])
        dst = thumb_path(wd, e['path'])
        try:
            if Image is None:
                raise ImportError('Pillow is not installed')
            if not os.path.exists(dst) or os.path.getmtime(dst) < os.path.getmtime(src):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with Image.open(src) as im:
                    im = im.convert('RGB')
                    im.thumbnail((THUMB_PX, THUMB_PX))
                    im.save(dst, 'JPEG', quality=82)
                made += 1
            e['thumb'] = os.path.relpath(dst, wd).replace(os.sep, '/')
        except Exception as ex:                                  # noqa: BLE001 - the original is shown instead
            log.debug(f"thumbnail of {src}: {ex}")
            e['thumb'] = e['path']
    return made
