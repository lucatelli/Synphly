"""
synphly.spwselect
=================
Spectral windows that carry no calibratable data and are left out of the MS that is calibrated.

VLA schedules often start with setup scans in a spectral setup that is never used again (22B-220: spws 0,1 at X band
only in scan 1, SYSTEM_CONFIGURATION), and high-frequency schedules have reference-pointing scans in X-band spws.
Intent flagging flags these scans, so such spws end up 100 % flagged, but they stay in the MS: every solve then warns
"Spectral window(s) 0, 1 could not be solved", and synphly.bands counts them as an extra receiver band.

[globals] science_spws:
  "auto" (default)  drop a spw when EVERY scan that has it is a setup scan that intent flagging removes anyway:
                    intents only SYSTEM_CONFIGURATION / UNSPECIFIED, or only CALIBRATE_POINTING (+ those) when
                    [flagging] do_flag_pointing_scans. A scan without intents (early EVLA) is never a setup scan;
                    a spw with any other scan is kept. If every spw would go, nothing is dropped (warning).
  "all"             keep every spw.
  "2~65", "2,3,10~20"
                    keep exactly these spws (ids of the imported MS).

The selection is applied once, when the MS to calibrate is made (synphly.steps.import_data): the kept spws are
written to <name>_sci[_hs].ms and renumbered from 0; the imported <name>.ms is not modified.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

SETUP_INTENTS = frozenset({'SYSTEM_CONFIGURATION', 'UNSPECIFIED'})
POINTING = 'CALIBRATE_POINTING'
_EXPLICIT = re.compile(r'^\s*\d+(\s*~\s*\d+)?(\s*,\s*\d+(\s*~\s*\d+)?)*\s*$')


def valid_science_spws(value: str) -> bool:
    return value in ('auto', 'all') or bool(_EXPLICIT.match(value or ''))


def parse_spw_list(value: str, nspw: int = None) -> list:
    """'2~5,9' -> [2, 3, 4, 5, 9]. Raises ValueError on a bad string or an id >= nspw."""
    if not _EXPLICIT.match(value or ''):
        raise ValueError(f"science_spws = {value!r}: expected 'auto', 'all' or spw ids like '2~65' or '2,3,10~20'")
    out = set()
    for tok in value.split(','):
        a, _, b = tok.strip().partition('~')
        lo, hi = int(a), int(b) if b else int(a)
        if hi < lo:
            raise ValueError(f"science_spws = {value!r}: range {tok.strip()} is reversed")
        out.update(range(lo, hi + 1))
    if nspw is not None and out and max(out) >= nspw:
        raise ValueError(f"science_spws = {value!r}: the MS has spws 0-{nspw - 1}")
    return sorted(out)


def spw_ranges(spws) -> str:
    """[2, 3, 4, 7] -> '2~4,7' (CASA spw selection)."""
    spws = sorted(int(s) for s in spws)
    out, i = [], 0
    while i < len(spws):
        j = i
        while j + 1 < len(spws) and spws[j + 1] == spws[j] + 1:
            j += 1
        out.append(str(spws[i]) if i == j else f'{spws[i]}~{spws[j]}')
        i = j + 1
    return ','.join(out)


def is_setup_scan(intents, flag_pointing: bool = True) -> bool:
    """A scan that intent flagging removes and that holds no other data: intents (without the '#...' sub-intent)
    only SYSTEM_CONFIGURATION / UNSPECIFIED, or only CALIBRATE_POINTING (+ those) when pointing scans are flagged.
    No intents at all (early EVLA) -> False."""
    ints = {str(i).split('#')[0].strip() for i in intents} - {''}
    if not ints:
        return False
    if ints <= SETUP_INTENTS:
        return True
    return bool(flag_pointing) and POINTING in ints and ints <= SETUP_INTENTS | {POINTING}


def scan_layout(fm) -> dict:
    """{scan: (set of intents, set of spws)} from a synphly.fields.FieldModel (only scans with known spws)."""
    out = {}
    for rec in fm.records.values():
        for scan, spws in rec.scan_spws.items():
            ints, sp = out.setdefault(int(scan), (set(), set()))
            ints.update(rec.scan_intents.get(scan, ()))
            sp.update(int(s) for s in spws)
    return out


def setup_only_spws(layout: dict, flag_pointing: bool = True):
    """(dropped spws, {spw: [scans]}, warning) for a scan layout (see scan_layout). Spws in no scan are kept."""
    scans_of, real = {}, set()
    for scan in sorted(layout):
        ints, spws = layout[scan]
        setup = is_setup_scan(ints, flag_pointing)
        for s in spws:
            scans_of.setdefault(s, []).append(scan)
            if not setup:
                real.add(s)
    dropped = sorted(s for s in scans_of if s not in real)
    if dropped and len(dropped) == len(scans_of):
        return [], scans_of, ("every spw is only in setup scans (SYSTEM_CONFIGURATION / UNSPECIFIED"
                              f"{' / pointing' if flag_pointing else ''}): the intents look wrong, no spw is "
                              "left out. Set [globals] science_spws explicitly if needed.")
    return dropped, scans_of, ''


@dataclass
class SpwSelection:
    mode: str = 'all'                 # auto | all | explicit
    nspw: int = 0
    kept: list = field(default_factory=list)
    dropped: list = field(default_factory=list)
    scans: dict = field(default_factory=dict)      # dropped spw -> scans (auto)
    intents: dict = field(default_factory=dict)    # dropped spw -> intents of those scans (auto)
    bands: dict = field(default_factory=dict)      # dropped spw -> receiver band
    warning: str = ''

    @property
    def kept_selection(self) -> str:
        return spw_ranges(self.kept)

    def to_dict(self) -> dict:
        d = asdict(self)
        for k in ('scans', 'intents', 'bands'):
            d[k] = {str(s): v for s, v in d[k].items()}
        return d

    @classmethod
    def from_dict(cls, d: dict) -> 'SpwSelection':
        d = dict(d or {})
        for k in ('scans', 'intents', 'bands'):
            d[k] = {int(s): v for s, v in (d.get(k) or {}).items()}
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})

    def describe(self) -> list:
        """One line per dropped spw group (spws with the same band, scans and intents)."""
        if self.mode == 'explicit':
            return [f"spws {spw_ranges(self.dropped)}: not in [globals] science_spws = \"{self.kept_selection}\""]
        groups = {}
        for s in self.dropped:
            key = (self.bands.get(s, ''), tuple(self.scans.get(s, ())), tuple(self.intents.get(s, ())))
            groups.setdefault(key, []).append(s)
        out = []
        for (band, scans, ints), spws in groups.items():
            out.append(f"spws {spw_ranges(spws)}{f' ({band} band)' if band else ''}: only in scan"
                       f"{'s' if len(scans) > 1 else ''} {spw_ranges(scans)} ({', '.join(ints) or 'no intent'})")
        return out

    def renumbering(self) -> str:
        """'spws 2~65 of the imported MS are 0~63 here' (contiguous runs listed separately)."""
        parts, new = [], 0
        for run in spw_ranges(self.kept).split(','):
            a, _, b = run.partition('~')
            n = int(b or a) - int(a) + 1
            parts.append(f"{run} -> {spw_ranges(range(new, new + n))}")
            new += n
        return ', '.join(parts)


def select_spws(fm, science_spws: str = 'auto', flag_pointing: bool = True) -> SpwSelection:
    """The spws to keep for a FieldModel of the imported MS (synphly.fields.FieldModel.from_ms)."""
    nspw = int(fm.nspw)
    allspw = list(range(nspw))
    mode = (science_spws or 'auto').strip()
    if mode == 'all' or nspw == 0:
        return SpwSelection(mode='all', nspw=nspw, kept=allspw)
    if mode != 'auto':
        kept = parse_spw_list(mode, nspw)
        return SpwSelection(mode='explicit', nspw=nspw, kept=kept,
                            dropped=[s for s in allspw if s not in kept])
    layout = scan_layout(fm)
    dropped, scans_of, warning = setup_only_spws(layout, flag_pointing)
    intents = {s: sorted({i for sc in scans_of[s] for i in layout[sc][0]}) for s in dropped}
    return SpwSelection(mode='auto', nspw=nspw, kept=[s for s in allspw if s not in dropped], dropped=dropped,
                        scans={s: scans_of[s] for s in dropped}, intents=intents,
                        bands={s: fm.spw_band.get(s, '') for s in dropped}, warning=warning)


def report_lines(sel: SpwSelection, cal_vis: str = '', applied: bool = True) -> list:
    """The 'Spectral windows left out' section of synphly prepare / info (empty when nothing is left out)."""
    lines = []
    if sel is None:
        return lines
    if sel.warning:
        lines += [f'WARNING (science_spws): {sel.warning}', '']
    if not sel.dropped:
        return lines
    head = ('Spectral windows left out of the MS that is calibrated' if applied else
            f'Spectral windows that science_spws = "{sel.mode if sel.mode != "explicit" else sel.kept_selection}" '
            f'will leave out (made by `synphly prepare` / `run`)')
    lines.append(head + (f' ({cal_vis}):' if applied and cal_vis else ':'))
    lines += ['  ' + t for t in sel.describe()]
    lines.append(f'  kept spws renumbered from 0: {sel.renumbering()}')
    lines.append('  (the imported MS is unchanged; its listobs shows every scan. [globals] science_spws = "all" '
                 'keeps every spw)')
    lines.append('')
    return lines
