"""
HTML run report: one self-contained page (inline CSS and JS from synphly/reporting/assets, no external resources),
written to <wd>/run_report.html. Plots are linked by relative path (thumbnails from plots/.thumbs), so the page
stays small and works when the working directory is copied or served.

Sections: overview (status, key numbers, step timeline), attention (report warnings, log warnings/errors per
step), data & fields, flagging, flux scale, phase, calibration tables, calibrated visibilities, images, other plots,
steps & logs. The tables come from synphly.reporting.sections (shared with the Markdown report).
"""
from __future__ import annotations

import html
import os
import re
from urllib.parse import quote

from . import sections as S

_ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets')
GALLERY_FIRST = 24          # plots shown before "show more"
ROLE_CHIPS = ('flux', 'bandpass', 'phase', 'target')


def E(x) -> str:
    return html.escape('' if x is None else str(x), quote=True)


def U(path: str) -> str:
    """A relative file path as a URL ('#', '+', '=' and spaces in field names are encoded)."""
    return quote(path or '', safe='/')


def _asset(name: str) -> str:
    with open(os.path.join(_ASSETS, name), encoding='utf-8') as f:
        return f.read()


def inline(text: str) -> str:
    """Escape, then the inline Markdown of the section texts: `code`, **bold**, *italic*, [text](link)."""
    t = E(text)
    t = re.sub(r'`([^`]+)`', r'<code>\1</code>', t)
    t = re.sub(r'\*\*([^*]+)\*\*', r'<strong>\1</strong>', t)
    t = re.sub(r'(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])', r'<em>\1</em>', t)
    t = re.sub(r'\[([^\]]+)\]\(([^)\s]+)\)', lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>', t)
    return t


def _fmt_dur(s) -> str:
    s = float(s or 0)
    if s < 60:
        return f'{s:.0f} s'
    if s < 3600:
        return f'{s / 60:.1f} min'
    return f'{s / 3600:.2f} h'


def _flux(v) -> str:
    if v is None:
        return '-'
    a = abs(v)
    return f'{v * 1e6:.3g} µJy' if a < 1e-3 else f'{v * 1e3:.4g} mJy' if a < 1 else f'{v:.4g} Jy'


# ------------------------------------------------------------------------------------------------------
# generic pieces
# ------------------------------------------------------------------------------------------------------
class _Ids:
    def __init__(self):
        self.n = 0

    def __call__(self, prefix='t'):
        self.n += 1
        return f'{prefix}{self.n}'


def _details(summary_html: str, body_html: str, open_=False, cls='') -> str:
    return (f'<details{" open" if open_ else ""}{f" class={chr(34)}{cls}{chr(34)}" if cls else ""}>'
            f'<summary>{summary_html}</summary><div class="body">{body_html}</div></details>')


def _status_chip(st) -> str:
    st = str(st or '')
    cls = 'ok' if st in ('done', 'finished') else 'bad' if st == 'failed' else 'warn' if st == 'running' else ''
    return f'<span class="chip {cls}">{E(st)}</span>'


def _cell(kind, col, value) -> str:
    """One table cell, decorated per table kind."""
    v = '' if value is None else str(value)
    if kind == 'fields' and col == 'Roles':
        chips = [f'<span class="chip r-{E(r)}">{E(r)}</span>' for r in v.split(',') if r and r != '-']
        return f'<td>{"".join(chips) or "-"}</td>'
    if kind == 'flag_fractions' and col != 'Step' and v.endswith('%'):
        try:
            f = float(v[:-1]) / 100
            return f'<td class="heat" style="--a:{0.08 + 0.72 * f:.2f}" data-v="{f:.4f}">{E(v)}</td>'
        except ValueError:
            pass
    if kind == 'tables' and col == 'Unflagged' and v.endswith('%'):
        try:
            f = float(v[:-1])
            return (f'<td data-v="{f}"><span class="ubar"><span style="width:{f:.0f}%"></span></span>'
                    f'{E(v)}</td>')
        except ValueError:
            pass
    if kind == 'tables' and col == 'Reused':
        return f'<td><span class="chip{" ok" if v.startswith("yes") else ""}">{E(v)}</span></td>'
    if kind == 'steps' and col == 'Status':
        return f'<td>{_status_chip(v)}</td>'
    if kind == 'rfi' and col == 'Verdict':
        cls = {'hopeless': 'bad', 'mask': 'warn', 'advisory': ''}.get(v, '')
        return f'<td><span class="chip {cls}">{E(v)}</span></td>'
    if kind == 'images' and col in ('Image', 'Map') and v:
        return f'<td><a href="{U(v)}">{E(os.path.basename(v))}</a></td>'
    if kind == 'fluxboot_bands' and col == 'Fit' and 'applied' in v:
        return f'<td><span class="chip warn">{E(v)}</span></td>'
    num = bool(re.match(r'^[-+]?\d[\d.,eE+\-]*\s*%?$', v))
    return f'<td{" class=" + chr(34) + "num" + chr(34) if num else ""}>{E(v)}</td>'


def table_html(head, rows, kind='', ids=None, filter_min=15) -> str:
    if not rows:
        return '<p class="muted">(none)</p>'
    tid = ids('tbl') if ids else ''
    out = []
    if len(rows) > filter_min and tid:
        out.append(f'<input class="tfilter" type="search" placeholder="Filter {len(rows)} rows…" '
                   f'data-for="{tid}">')
    out.append('<div class="tablewrap"><table class="sortable"' + (f' id="{tid}"' if tid else '') + '><thead><tr>'
               + ''.join(f'<th>{E(h)}</th>' for h in head) + '</tr></thead><tbody>')
    for r in rows:
        out.append('<tr>' + ''.join(_cell(kind, head[i] if i < len(head) else '', c) for i, c in enumerate(r))
                   + '</tr>')
    out.append('</tbody></table></div>')
    return ''.join(out)


_TAG_LABELS = {'pass': 'pass', 'field': 'field', 'band': 'band', 'kind': 'plot', 'table': 'table', 'stage': 'data'}


def gallery_html(entries, ids, large=False, filters=('field', 'pass', 'band', 'kind', 'table')) -> str:
    if not entries:
        return ''
    gid = ids('gal')
    out = []
    groups = []
    for key in filters:
        vals = sorted({str(e['tags'].get(key, '')) for e in entries} - {''},
                      key=lambda x: (not x.isdigit(), x))
        if len(vals) > 1:
            groups.append((key, vals))
    if groups:
        out.append(f'<div class="filters" data-for="{gid}">')
        for key, vals in groups:
            label = _TAG_LABELS.get(key, key)
            if len(vals) <= 8:
                out.append(f'<div class="grp" data-key="{E(key)}"><span>{E(label)}</span>'
                           f'<button class="on" data-v="">all</button>'
                           + ''.join(f'<button data-v="{E(v)}">{E(v)}</button>' for v in vals) + '</div>')
            else:
                out.append(f'<div class="grp" data-key="{E(key)}"><span>{E(label)}</span><select>'
                           f'<option value="">all ({len(vals)})</option>'
                           + ''.join(f'<option value="{E(v)}">{E(v)}</option>' for v in vals) + '</select></div>')
        out.append('</div>')
    out.append(f'<div class="gallery{" large" if large else ""}" id="{gid}">')
    for i, e in enumerate(entries):
        attrs = ''.join(f' data-{E(k)}="{E(v)}"' for k, v in e['tags'].items() if k in filters)
        extra = i >= GALLERY_FIRST and not groups
        out.append(f'<figure class="plot{" extra" if extra else ""}"{attrs}{" hidden" if extra else ""}>')
        if e['path']:
            src = e['path'] if large else (e.get('thumb') or e['path'])     # few, important plots: full size
            out.append(f'<a class="zoom" href="{U(e["path"])}" data-caption="{E(e["caption"])}"'
                       + (f' data-pdf="{U(e["pdf"])}"' if e['pdf'] else '') +
                       f'><img loading="lazy" src="{U(src)}" alt="{E(e["caption"])}"></a>')
        else:
            out.append(f'<a class="pdfonly" href="{U(e["pdf"])}" target="_blank">PDF</a>')
        out.append(f'<figcaption>{E(e["caption"])}'
                   + (f' <a href="{U(e["pdf"])}" target="_blank">pdf</a>' if e['pdf'] and e['path'] else '')
                   + '</figcaption></figure>')
    out.append('</div>')
    if len(entries) > GALLERY_FIRST and not groups:
        out.append(f'<button class="iconbtn more" data-for="{gid}">Show all {len(entries)} plots</button>')
    return ''.join(out)


def _short_table_names(rep, rows):
    """Calibration-table rows without the MS name in the table and prior names (shown once above the table)."""
    stem = os.path.basename(str(rep.get('vis_for_cal') or ''))
    stem = stem[:-3] if stem.endswith('.ms') else stem
    if not stem:
        return rows, ''

    def short(name):
        return name.replace('_' + stem, '').replace(stem + '_', '').replace(stem, '\u2026').replace('.tb', '')
    out = []
    for r in rows:
        r = list(r)
        r[0] = short(str(r[0]))
        if len(r) > 4 and r[4]:
            r[4] = ', '.join(short(x.strip()) for x in str(r[4]).split(','))
        out.append(r)
    return out, f'<p class="muted">Table names without the MS name <code>{E(stem)}</code> and <code>.tb</code>.</p>'


def grouped_gallery_html(entries, ids) -> str:
    """One collapsed gallery per plot group (calibration table), in pass and table order."""
    groups = {}
    for e in entries:
        groups.setdefault(e['group'] or e['caption'], []).append(e)
    if not groups:
        return ''
    out = [f'<h3>Plots <span class="muted">({len(entries)} in {len(groups)} tables)</span></h3>']
    for g, items in groups.items():
        out.append(_details(f'<code>{E(g)}</code> <span class="muted">{len(items)} plot{"s" if len(items) != 1 else ""}'
                            f'</span>', gallery_html(items, ids, filters=())))
    return ''.join(out)


def blocks_html(rep, blocks, ids, large_plots=False) -> str:
    out = []
    for b in blocks:
        t = b['t']
        if t == 'h':
            out.append(f'<h3>{E(b["text"])}</h3>')
        elif t == 'p':
            if b['text'] != 'Per spw:':                  # the HTML puts that table in a <details>
                out.append(f'<p>{inline(b["text"])}</p>')
        elif t == 'list':
            out.append('<ul>' + ''.join(f'<li>{inline(x)}</li>' for x in b['items']) + '</ul>')
        elif t == 'table':
            rows, note = b['rows'], ''
            if b.get('kind') == 'tables':
                rows, note = _short_table_names(rep, rows)
            tab = note + table_html(b['head'], rows, b.get('kind', ''), ids)
            if b.get('kind') == 'flux_spw' and b['rows']:
                tab = _details(f'Per-spw flux densities <span class="muted">({len(b["rows"])} rows)</span>', tab)
            out.append(tab)
        elif t == 'plots' and b['section'] == 'caltables':
            out.append(grouped_gallery_html(S.match_plots(rep, 'caltables', b.get('match')), ids))
        elif t == 'plots':
            out.append(gallery_html(S.match_plots(rep, b['section'], b.get('match')), ids,
                                    large=large_plots or b['section'] in ('flux', 'phase', 'images')))
    return ''.join(out)


# ------------------------------------------------------------------------------------------------------
# sections
# ------------------------------------------------------------------------------------------------------
def _read(wd, rel, limit=400_000) -> str:
    if not rel:
        return ''
    try:
        with open(os.path.join(wd, rel), encoding='utf-8', errors='replace') as f:
            return f.read(limit)
    except OSError:
        return ''


def _log_html(text: str) -> str:
    out = []
    for line in text.splitlines():
        e = E(line)
        if ' ERROR ' in line or ' CRITICAL ' in line:
            e = f'<span class="le">{e}</span>'
        elif ' WARNING ' in line:
            e = f'<span class="lw">{e}</span>'
        out.append(e)
    return '<pre class="log">' + '\n'.join(out) + '</pre>'


def _step_log(rep, wd, name, tail_lines=None) -> str:
    from ..logs import read_log_span
    v = (rep.get('steps') or {}).get(name) or {}
    lg = v.get('log') or {}
    if not lg.get('file'):
        return ''
    path = lg['file'] if os.path.isabs(lg['file']) else os.path.join(wd, lg['file'])
    text = read_log_span(path, int(lg.get('start', 0)), int(lg.get('end', 0)))
    if tail_lines:
        text = '\n'.join(text.splitlines()[-tail_lines:])
    return text


def _overview(rep, wd) -> str:
    out = []
    if rep.get('status') == 'failed':
        failed = [k for k, v in (rep.get('steps') or {}).items() if v.get('status') == 'failed']
        out.append('<div class="banner"><strong>Run failed</strong>'
                   + (f' in step <code>{E(failed[-1])}</code>' if failed else '')
                   + (f': {E(rep.get("error"))}' if rep.get('error') else '') + '</div>')
        if failed:
            tail = _step_log(rep, wd, failed[-1], tail_lines=60)
            if tail:
                out.append(_details(f'Last log lines of <code>{E(failed[-1])}</code>', _log_html(tail), open_=True))
    k = []

    def kpi(label, value, detail='', cls=''):
        k.append(f'<div class="kpi {cls}"><div class="label">{E(label)}</div><div class="value">{value}</div>'
                 + (f'<div class="detail">{detail}</div>' if detail else '') + '</div>')

    roles = [(r, S.role_names(rep, r)) for r in ROLE_CHIPS]
    nfields = len((rep.get('fields') or {}).get('fields', []))
    kpi('Fields', E(nfields), '<br>'.join(f'<span class="chip r-{r}">{r}</span> {E(", ".join(n))}'
                                          for r, n in roles if n))
    if rep.get('bands'):
        kpi('Receiver bands', E(' · '.join(rep['bands'])))
    kpi('Reference antenna', E((rep.get('ref_antenna') or '-').split(',')[0]),
        E(rep.get('ref_antenna') or '') if ',' in (rep.get('ref_antenna') or '') else '')
    for c in S.calibrator_fluxes(rep)[:4]:
        kpi(c['name'], E(_flux(c['S0'])) + (f' <span class="muted" style="font-size:13px">± {E(_flux(c["err"]))}'
                                            f'</span>' if c.get('err') else ''),
            E(f"at {c['ref_ghz']:.3f} GHz" if c.get('ref_ghz') else '') +
            (E(f", α = {c['alpha']:+.3f}") if c.get('alpha') is not None else '') + f'<br>{E(c["source"])}')
    ff = S.final_flags(rep)
    if ff:
        worst = max(v for _, v in ff)
        kpi('Target data flagged', E(f'{100 * worst:.1f} %' if len(ff) == 1 else f'≤ {100 * worst:.1f} %'),
            E(', '.join(f'{n} {100 * v:.1f} %' for n, v in ff)), 'bad' if worst > 0.5 else 'warn' if worst > 0.3 else '')
    nw = len(rep.get('warnings') or [])
    ev = rep.get('events') or []
    ne = sum(1 for e in ev if e.get('level') in ('ERROR', 'CRITICAL'))
    kpi('Attention', E(nw) + ' <span class="muted" style="font-size:13px">warnings</span>',
        E(f'{len(ev)} log warnings/errors' + (f' ({ne} errors)' if ne else '')),
        'bad' if ne or rep.get('status') == 'failed' else 'warn' if nw else '')
    if rep.get('images'):
        kpi('Images', E(len(rep['images'])), E(', '.join(f"{r['field']} {r['band']}" for r in rep['images'][:6])))
    out.append('<div class="kpis">' + ''.join(k) + '</div>')

    steps = rep.get('steps') or {}
    durs = [float(v.get('duration_s') or 0) for v in steps.values()]
    if steps:
        mx = max(durs + [1.0])
        rows = []
        for (name, v), d in zip(steps.items(), durs):
            st = v.get('status', '')
            rows.append(f'<div class="name" title="{E(name)}"><a href="#step-{E(name)}">{E(name)}</a></div>'
                        f'<div class="bar" title="{E(st)}"><span class="{E(st)}" style="width:{100 * d / mx:.1f}%">'
                        f'</span></div><div class="dur">{E(_fmt_dur(d))}</div>')
        out.append('<h3>Steps</h3><div class="timeline">' + ''.join(rows) + '</div>')
    return ''.join(out)


def _attention(rep) -> str:
    out = []
    w = rep.get('warnings') or []
    if w:
        out += [f'<div class="alert{" bad" if re.search(r"fail|error|required", x, re.I) else ""}">{inline(x)}</div>'
                for x in w]
    else:
        out.append('<p class="muted">No report warnings.</p>')
    ev = rep.get('events') or []
    if ev:
        by = {}
        for e in ev:
            by.setdefault(e.get('step') or '(outside steps)', []).append(e)
        out.append(f'<h3>Log warnings and errors by step <span class="muted">({len(ev)})</span></h3>')
        for step, items in by.items():
            ne = sum(1 for e in items if e.get('level') in ('ERROR', 'CRITICAL'))
            summ = (f'<code>{E(step)}</code> <span class="chip warn">{len(items) - ne} warning'
                    f'{"s" if len(items) - ne != 1 else ""}</span>'
                    + (f'<span class="chip bad">{ne} error{"s" if ne != 1 else ""}</span>' if ne else ''))
            rows = [(e.get('time', '')[11:], e.get('level', ''), e.get('logger', ''), e.get('message', ''))
                    for e in items]
            out.append(_details(summ, table_html(['Time', 'Level', 'Logger', 'Message'], rows, 'events')))
        if rep.get('events_dropped'):
            out.append(f'<p class="muted">{E(rep["events_dropped"])} more log warnings are not listed; see the log.</p>')
    return ''.join(out)


def _data(rep, wd, ids) -> str:
    kv = [('Config', f'<code>{E(rep.get("config"))}</code>'),
          ('Working directory', f'<code>{E(rep.get("working_directory"))}</code>'),
          ('Imported MS', f'<code>{E(rep.get("vis"))}</code>'),
          ('Calibrated MS', f'<code>{E(rep.get("vis_for_cal"))}</code>')]
    for t in rep.get('spws_left_out') or []:
        kv.append(('Spectral windows', inline(t)))
    logs = rep.get('logs') or {}
    kv.append(('Logs', ' · '.join(f'<a href="{U(p)}">{E(p)}</a>' for p in (logs.get('synphly'), logs.get('casa'))
                                       if p) or '-'))
    if rep.get('listobs'):
        kv.append(('listobs', ' · '.join(f'<a href="{U(p)}">{E(os.path.basename(p))}</a>' for p in rep['listobs'])))
    out = ['<dl class="kv">' + ''.join(f'<dt>{E(k)}</dt><dd>{v}</dd>' for k, v in kv) + '</dl>']
    fr = _read(wd, rep.get('fields_report'))
    if fr:
        out.append(_details('Fields report (<code>synphly prepare</code>)', f'<pre class="log">{E(fr)}</pre>'))
    out.append(blocks_html(rep, S.sec_fields(rep)['blocks'], ids))
    arr = S.match_plots(rep, 'array')
    if arr:
        out.append('<h3>Array and weather</h3>' + gallery_html(arr, ids))
    return ''.join(out)


def _sections_html(rep, secs, ids, large_plots=False) -> str:
    out = []
    for s in secs:
        if s:
            out.append(f'<h3>{E(s["title"])}</h3>' + blocks_html(rep, s['blocks'], ids, large_plots))
    return ''.join(out)


def _steps(rep, wd, ids) -> str:
    out = [blocks_html(rep, S.sec_steps(rep)['blocks'], ids)]
    for name, v in (rep.get('steps') or {}).items():
        text = _step_log(rep, wd, name)
        n_ev = sum(1 for e in rep.get('events') or [] if e.get('step') == name)
        summ = (f'<code id="step-{E(name)}">{E(name)}</code> {_status_chip(v.get("status"))}'
                f'<span class="muted">{E(v.get("start") or "")} · {E(_fmt_dur(v.get("duration_s")))}</span>'
                + (f'<span class="chip warn">{n_ev} log warnings</span>' if n_ev else ''))
        body = (f'<p class="alert bad">{E(v["error"])}</p>' if v.get('error') else '') + \
            (_log_html(text) if text else '<p class="muted">No log span recorded for this step (older run).</p>')
        out.append(_details(summ, body, open_=v.get('status') == 'failed'))
    cfg = _read(wd, rep.get('config_resolved'))
    if cfg:
        out.append(_details(f'Resolved configuration <span class="muted">({E(rep["config_resolved"])})</span>',
                            f'<pre class="log">{E(cfg)}</pre>'))
    return ''.join(out)


def to_html(rep: dict, wd: str = '') -> str:
    wd = wd or rep.get('working_directory') or '.'
    ids = _Ids()
    status = rep.get('status', '')
    by_id = {s['id']: s for s in S.sections(rep)}
    nwarn = len(rep.get('warnings') or [])
    nerr = sum(1 for e in rep.get('events') or [] if e.get('level') in ('ERROR', 'CRITICAL'))
    failed_steps = sum(1 for v in (rep.get('steps') or {}).values() if v.get('status') == 'failed')

    flux_body = _sections_html(rep, [by_id.get('flux'), by_id.get('syspower')], ids)
    flux_body = flux_body.replace('<h3>Flux densities</h3>', '', 1)
    phase_secs = [by_id.get('phase_transfer'), by_id.get('phase_path')]
    flag_secs = [by_id.get('flag_fractions'), by_id.get('flag_cascade'), by_id.get('rfi_census')]
    other = S.match_plots(rep, 'other')

    pages = [
        ('overview', 'Overview', _overview(rep, wd), ''),
        ('attention', 'Attention', _attention(rep), (nwarn + nerr, 'bad' if nerr else 'warn' if nwarn else '')),
        ('data', 'Data & fields', _data(rep, wd, ids), ''),
        ('flagging', 'Flagging', _sections_html(rep, flag_secs, ids), ''),
        ('flux', 'Flux scale', flux_body, ''),
        ('phase', 'Phase', _sections_html(rep, phase_secs, ids) if any(phase_secs) else
         gallery_html(S.match_plots(rep, 'phase'), ids), ''),
        ('tables', 'Calibration tables', blocks_html(rep, by_id['tables']['blocks'], ids), ''),
        ('visibilities', 'Calibrated visibilities', gallery_html(S.match_plots(rep, 'visibilities'), ids), ''),
        ('images', 'Images', blocks_html(rep, by_id['images']['blocks'], ids, large_plots=True)
         if 'images' in by_id else '', ''),
        ('other', 'Other plots', gallery_html(other, ids) if other else '', ''),
        ('steps', 'Steps & logs', _steps(rep, wd, ids), (failed_steps, 'bad') if failed_steps else ''),
    ]
    pages = [p for p in pages if p[2]]
    nav = []
    for pid, title, _, badge in pages:
        b = ''
        if badge and badge[0]:
            b = f'<span class="count {badge[1]}">{badge[0]}</span>'
        nav.append(f'<li><a href="#{pid}">{E(title)}{b}</a></li>')
    body = ''.join(f'<section class="card" id="{pid}"><h2>{E(title)}</h2>{content}</section>'
                   for pid, title, content, _ in pages)
    meta = (f'synphly {E(rep.get("synphly_version"))} · generated {E(rep.get("generated"))} · '
            f'total {E(_fmt_dur(rep.get("total_duration_s")))}')
    return f'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="synphly {E(rep.get("synphly_version"))}">
<title>Synphly report · {E(rep.get("experiment"))}</title>
<style>
{_asset('report.css')}
</style>
</head>
<body data-status="{E(status)}">
<header class="top">
  <div class="brand">Synphly</div>
  <div class="title"><h1 title="{E(rep.get("experiment"))}">{E(rep.get("experiment"))}</h1><div class="meta">{meta}</div></div>
  <span class="badge st-{E(status)}">{E(status)}</span>
  <button class="iconbtn" id="theme" type="button" aria-label="Colour theme">◐ auto</button>
</header>
<div class="layout">
<nav class="side" aria-label="Sections">
<ul>{''.join(nav)}</ul>
<div class="navtools"><button class="iconbtn" data-details="open" type="button">Expand all</button><button class="iconbtn" data-details="close" type="button">Collapse all</button></div>
</nav>
<main>
{body}
</main>
</div>
<div id="lightbox" hidden><button class="close" type="button" aria-label="Close">×</button><button class="nav prev" type="button" aria-label="Previous">‹</button><img alt=""><div class="cap"></div><button class="nav next" type="button" aria-label="Next">›</button></div>
<script>
{_asset('report.js')}
</script>
</body>
</html>
'''
