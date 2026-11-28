"""
synphly.wsclean
===============
Find and run WSClean, an external program: a native ``wsclean`` on the PATH, or a Singularity/Apptainer
container image.

Where WSClean comes from (resolve_wsclean), the first match wins:
  1. ``[imaging] wsclean_sif``                      a container image given explicitly
  2. ``wsclean`` on the PATH                         ``wsclean_install = "native"``, or "auto" when it is installed
  3. ``$SYNPHLY_WSCLEAN_SIF``                        full path to a container image
  4. ``$SYNPHLY_CONTAINER_DIR/<image>``              a directory holding container images
  5. ``~/.synphly/containers/<image>``               the shared cache
  6. otherwise the image is downloaded once into ``~/.synphly/containers`` (resumable, checksum-verified).
     ``SYNPHLY_AUTO_FETCH=0`` turns the download off; the step then fails with the paths it searched.

Container images (~1.6 GB) are not part of the Python package. To fetch the image ahead of a run (e.g. on a
cluster login node)::

    python -m synphly.wsclean --fetch     # download the default image into ~/.synphly/containers
    python -m synphly.wsclean --where     # print the image that would be used

In a container, every directory WSClean needs (the MS, the image directory, the temp directory) is bound at the
same path, so no path translation is needed.
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import subprocess
import sys

log = logging.getLogger(__name__)

# Known container images. url: direct download; sha256: checksum of the image (None: not verified);
# size: bytes (progress note only).
DEFAULT_CONTAINER = 'wsclean36_cpu_portable_emerlin.sif'
CONTAINERS = {
    'wsclean36_cpu_portable_emerlin.sif': {
        'url': 'https://github.com/lucatelli/ph4ser/releases/download/v0.13/wsclean36_cpu_portable_emerlin.sif',
        'sha256': '54268390b2de7e11072529fe04cbab0fe30d7def90d334efee4c551c289b8373',
        'size': 1631297536,
        'description': 'WSClean 3.6, CPU, portable build (wgridder, IDG, EveryBeam).',
    },
}

# bands without a primary-beam model in WSClean/EveryBeam for the VLA (P/4 band) and unknown bands
NO_PRIMARY_BEAM_BANDS = ('P', '')


def cache_dir() -> str:
    return os.path.join(os.path.expanduser('~'), '.synphly', 'containers')


def auto_fetch_enabled() -> bool:
    return os.environ.get('SYNPHLY_AUTO_FETCH', '1').strip().lower() not in ('0', 'false', 'no', 'off')


def container_runtime() -> str:
    """'singularity' or 'apptainer' (whichever is on the PATH; '' if neither)."""
    for exe in ('singularity', 'apptainer'):
        if shutil.which(exe):
            return exe
    return ''


def container_search_path(name: str = DEFAULT_CONTAINER) -> list:
    """[(path, origin)] of the container images looked for, most specific first (without the explicit one)."""
    out = []
    env_sif = os.environ.get('SYNPHLY_WSCLEAN_SIF')
    if env_sif:
        out.append((os.path.abspath(os.path.expanduser(env_sif)), '$SYNPHLY_WSCLEAN_SIF'))
    env_dir = os.environ.get('SYNPHLY_CONTAINER_DIR')
    if env_dir:
        out.append((os.path.join(os.path.abspath(os.path.expanduser(env_dir)), name), '$SYNPHLY_CONTAINER_DIR'))
    out.append((os.path.join(cache_dir(), name), 'cache ~/.synphly/containers'))
    return out


def resolve_wsclean(icfg, name: str = DEFAULT_CONTAINER, fetch: bool = True):
    """('native', None) or ('container', path of the image) for an [imaging] config section (see module doc).
    Raises FileNotFoundError when nothing is found and nothing could be downloaded."""
    install = getattr(icfg, 'wsclean_install', 'auto')
    explicit = (getattr(icfg, 'wsclean_sif', '') or '').strip()
    if explicit and install != 'native':
        path = os.path.abspath(os.path.expanduser(explicit))
        if not os.path.isfile(path):
            raise FileNotFoundError(f"[imaging] wsclean_sif: no container image at {path}")
        log.info(f"WSClean container: {path} ([imaging] wsclean_sif)")
        return 'container', path
    if install in ('native', 'auto') and shutil.which('wsclean'):
        log.info(f"WSClean: native install {shutil.which('wsclean')}")
        return 'native', None
    if install == 'native':
        raise FileNotFoundError("[imaging] wsclean_install = 'native' but 'wsclean' is not on the PATH")
    for path, origin in container_search_path(name):
        if os.path.isfile(path):
            log.info(f"WSClean container: {path} ({origin})")
            return 'container', path

    url = (getattr(icfg, 'wsclean_container_url', '') or '').strip() or CONTAINERS.get(name, {}).get('url', '')
    blocked = ('not requested' if not fetch else 'SYNPHLY_AUTO_FETCH is off' if not auto_fetch_enabled()
               else f'no download URL for {name}' if not url else '')
    if not blocked:
        size = CONTAINERS.get(name, {}).get('size')
        log.warning(f"WSClean is not installed and no container image was found: downloading {name}"
                    + (f" ({size / 1024 ** 3:.2f} GiB)" if size else '') + f" into {cache_dir()} (once). "
                    "Set SYNPHLY_AUTO_FETCH=0 to disable, or [imaging] wsclean_sif to use an existing image.")
        try:
            return 'container', fetch_container(name=name, url=url)
        except Exception as e:                                   # noqa: BLE001 - reported below
            log.error(f"Container download failed: {e}")
            blocked = f'the download failed ({e})'
    searched = '\n'.join(f'    - {p}   [{o}]' for p, o in container_search_path(name))
    raise FileNotFoundError(
        f"WSClean not found ('wsclean' is not on the PATH and there is no container image), and the image was not "
        f"downloaded: {blocked}.\n  Searched:\n{searched}\n"
        f"  Fetch it with `python -m synphly.wsclean --fetch`, or set [imaging] wsclean_sif to an existing image.")


def sha256sum(path: str, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(chunk), b''):
            digest.update(block)
    return digest.hexdigest()


def fetch_container(name: str = DEFAULT_CONTAINER, dest: str = None, url: str = None, force: bool = False) -> str:
    """Download a container image into ``dest`` (default ~/.synphly/containers). Resumable: the transfer goes to
    ``<image>.part`` and is moved into place only after the checksum matched (checked when the URL is the one
    registered for the image). Returns the image path."""
    entry = CONTAINERS.get(name, {})
    url = url or entry.get('url')
    if not url:
        raise ValueError(f"no download URL for {name}; pass one with --url or [imaging] wsclean_container_url")
    dest = os.path.abspath(os.path.expanduser(dest or cache_dir()))
    os.makedirs(dest, exist_ok=True)
    target = os.path.join(dest, name)
    if os.path.isfile(target) and not force:
        return target
    partial = target + '.part'
    if shutil.which('curl'):
        cmd = ['curl', '-L', '--fail', '-C', '-', '-o', partial, url]
    elif shutil.which('wget'):
        cmd = ['wget', '-c', '-O', partial, url]
    else:
        raise RuntimeError('neither curl nor wget is available to download the container image')
    log.info(f"Downloading {url} -> {target}")
    try:
        subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"download failed ({e}); the partial file {partial} is kept, run again to resume") from e
    expected = entry.get('sha256') if url == entry.get('url') else None
    if expected:
        found = sha256sum(partial)
        if found != expected:
            raise RuntimeError(f"checksum mismatch for {name}: expected {expected}, found {found}; the partial "
                               f"file {partial} is kept for inspection (delete it and retry)")
        log.info("Checksum OK.")
    else:
        log.info("No checksum for this URL; the image is not verified.")
    os.replace(partial, target)
    log.info(f"Container ready: {target}")
    return target


# ------------------------------------------------------------------------------------------------------
# the WSClean command
# ------------------------------------------------------------------------------------------------------
def output_names(prefix: str, nchan_out: int) -> dict:
    """The image files of a WSClean run with ``-name prefix`` (MFS images when nchan_out > 1)."""
    mfs = '-MFS' if nchan_out > 1 else ''
    return {k: f"{prefix}{mfs}-{suffix}.fits" for k, suffix in
            (('image', 'image'), ('pb_image', 'image-pb'), ('residual', 'residual'), ('model', 'model'),
             ('psf', 'psf'))}


def wsclean_args(ms: str, prefix: str, plan: dict, icfg, temp_dir: str, threads: int = 0, band: str = '') -> list:
    """The WSClean argument list (without the program name) to image ``ms`` into ``prefix``-*.fits.

    plan: synphly.steps.imaging.plan_image (imsize, cell [arcsec], taper [arcsec or '']); band: receiver band
    letter(s) of the MS (no primary-beam correction for P band and unknown bands)."""
    threads = int(threads) or (os.cpu_count() or 1)
    nc = max(1, int(icfg.nchan_out))
    n = str(int(plan['imsize']))
    a = ['-name', prefix, '-size', n, n, '-scale', f"{plan['cell']:.6g}asec",
         '-niter', str(int(icfg.niter)), '-mgain', '0.6', '-gain', '0.1', '-nmiter', '30',
         '-weight', 'briggs', f'{icfg.robust:g}',
         '-auto-mask', f'{icfg.nsigma_automask:g}', '-auto-threshold', f'{icfg.nsigma_autothreshold:g}']
    if icfg.multiscale:
        a += ['-multiscale', '-multiscale-scale-bias', '0.75', '-multiscale-gain', '0.1',
              '-multiscale-convolution-padding', '1.3', '-multiscale-max-scales', '6']
    a += ['-padding', '1.3', '-clean-border', '1']
    if nc > 1:
        a += ['-channels-out', str(nc), '-join-channels', '-no-mf-weighting',
              '-fit-spectral-pol', str(min(3, nc)), '-deconvolution-channels', str(nc)]
    a += ['-gridder', 'wgridder', '-wgridder-accuracy', '1e-5', '-parallel-gridding', '8',
          '-j', str(threads), '-deconvolution-threads', str(threads), '-parallel-reordering', str(threads),
          '-parallel-deconvolution', '2048',
          '-weighting-rank-filter', '3', '-weighting-rank-filter-size', '128']
    if icfg.apply_primary_beam:
        bands = [b for b in str(band).split('+')] if band else ['']
        if any(b in NO_PRIMARY_BEAM_BANDS for b in bands):
            log.warning(f"Imaging {os.path.basename(ms)}: no primary-beam correction for band "
                        f"{band or '(unknown)'} (no VLA beam model for it in WSClean)")
        else:
            a += ['-apply-primary-beam']
    if plan.get('taper'):
        a += ['-taper-gaussian', f"{float(plan['taper']):.6g}asec"]
    a += ['-data-column', 'DATA', '-field', '0', '-log-time', '-no-update-model-required', '-temp-dir', temp_dir]
    extra = (getattr(icfg, 'wsclean_extra_args', '') or '').split()
    return a + extra + [ms]


def full_command(args: list, runtime: str, sif: str = None, binds=()) -> list:
    """The command to run: ``wsclean <args>`` natively, or ``<singularity|apptainer> exec --bind d:d ... <sif>
    wsclean <args>`` with every directory of ``binds`` bound at the same path."""
    if runtime == 'native':
        return ['wsclean'] + list(args)
    exe = container_runtime()
    if not exe:
        raise FileNotFoundError("a WSClean container image is set, but neither 'singularity' nor 'apptainer' is "
                                "on the PATH")
    cmd = [exe, 'exec']
    for d in dict.fromkeys(os.path.abspath(b) for b in binds if b):
        cmd += ['--bind', f'{d}:{d}']
    return cmd + [sif, 'wsclean'] + list(args)


def run_wsclean(cmd: list, logfile: str, tail: int = 20) -> None:
    """Run a WSClean command, its output to ``logfile``. Raises RuntimeError (with the last lines) on failure."""
    os.makedirs(os.path.dirname(logfile) or '.', exist_ok=True)
    env = dict(os.environ, OPENBLAS_NUM_THREADS='1')
    log.info(f"WSClean command (output in {logfile}):\n    " + ' '.join(cmd))
    with open(logfile, 'w') as f:
        rc = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, env=env).returncode
    if rc != 0:
        try:
            with open(logfile, errors='replace') as f:
                last = f.readlines()[-tail:]
        except OSError:
            last = []
        raise RuntimeError(f"WSClean failed (exit code {rc}); last lines of {logfile}:\n" + ''.join(last))


def main(argv=None) -> int:
    import argparse
    p = argparse.ArgumentParser(prog='python -m synphly.wsclean',
                                description='Locate or download the WSClean container image used by synphly.')
    p.add_argument('--where', action='store_true', help='print the image that would be used, download nothing')
    p.add_argument('--fetch', action='store_true', help='download the image (if it is not there yet)')
    p.add_argument('--name', default=DEFAULT_CONTAINER, help=f'image name (default {DEFAULT_CONTAINER})')
    p.add_argument('--url', default=None, help='download URL (default: the registered one)')
    p.add_argument('--dest', default=None, help='directory for the image (default ~/.synphly/containers)')
    p.add_argument('--force', action='store_true', help='download again even if the image is present')
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    if args.fetch:
        try:
            print(fetch_container(args.name, dest=args.dest, url=args.url, force=args.force))
        except (ValueError, RuntimeError) as e:
            print(e, file=sys.stderr)
            return 1
        return 0
    for path, origin in container_search_path(args.name):
        if os.path.isfile(path):
            print(f'{path}   [{origin}]')
            return 0
    if shutil.which('wsclean'):
        print(f"native: {shutil.which('wsclean')}")
        return 0
    print(f"No WSClean found. Searched: {', '.join(p for p, _ in container_search_path(args.name))}",
          file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
