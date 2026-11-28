```md
           '                                                
           '                                 .;okOk;        
                                         .;xKWMMMMMMc.      
                .                     .:ONMMMMMMMMMM0:.     
                                    'xNMMMMMMMMMMMMWOO;     
                                 .cKMMMMMMWNNXWMMMMK0Xo.    
                               .dNMMNXXOdx,;..'lXMKWNOk,    
                           ..'l0K0x::.. ,.. . .. 00NWWk;    
                    ,cl,;;';0WXx;.. . .;.  . . .kNX0N0Ol    
                   lKMXxod0Koc::;c;',.;.  . . lN0NWKWKx,    
                  'o :x;k0lo,. . ...clc:.. ..oNNONXKdc,.    
                  k  :xKk.  .,::,..,. ..::ccXWKMWKNKo;;.    
                 d. ,ol.'d    .;00kl,. . lkXNKKkXKNok::     
                :c':.o, .,c  ,oxxc':ldodWNNNXWKMK0;.k''     
               .0c...k . .l,.;x:';:ccO0NNKKNXxKNKllOl'      
               O' . 'd. . :c'. ':::kWMMXNXNXNMK0c.;l'.      
             .k..  .:c ,', . . ..kNOKNNNXx0NNKk .o:'.       
           .dO,. . .k;;.. . . ;OMMMKMXXNN0XNd.X0xc'.        
          ,KXl..,,,,x. . . 'dNKNNNWKNNNXNKXc  0XWX,.        
         lWMMMNNxo;;x . .c0NNMKMMNXOXNWN0;l0c00NK::         
       .xMMMMMMMMMMMWKdo0XWWWXO0XNNMN0o;X..XONWN;;          
      .kMMMMMMMMMMX0KKNMN0NNNNN0NXOddl,.kxk00dxKOx.         
      '0MMMMWNKKK0XX0KKNN0NNNXXx;.;dd,;coKMMMxOMMM0.        
       .,cccx0x0WNKOKXX00xo;co,;c:'..  ;XMMMMxOMMMMX,       
           ...,;'',loc;;.c,'...       lWMMMMMxOMMMMMNc      
                  .                 .xMMMMMMMxOMMMMMMMd.    
                                 .',lddddddddoxddxxxxxxl;,, 
                                           ..',;clodxkO0.   
                             ..',:codkO0XNWMMMMMMMMMMMMM'   
                    .';ldOKWMMMMMMMMMMMMMMMMMMMMMMMMMMMW0do,
```

# Synphly

`Synphly` is a CASA pipeline for standard calibration, plotting and basic imaging of radio interferometric
data from the VLA. It was written to calibrate early EVLA observations, where the official VLA pipeline fails,
and can in principle be used for any VLA observation.

It runs on modular CASA (`casatools` + `casatasks`) in a normal Python environment, with one TOML config file
per observation.

> **Note:** Synphly is under development and has been tested on VLA/EVLA data only. On the test datasets, the
> bootstrapped flux densities agree with the VLA pipeline to within about 5%.

This is the short version of the documentation. For everything else (configuration, calibration strategy,
outputs, imaging), see [`README.md`](README.md).

---

## 1. Download

```bash
git clone https://github.com/lucatelli/Synphly.git
cd Synphly
```

## 2. Environment

Synphly needs Python 3.12 and modular CASA 6.7.3.21. Create the conda environment from the `Synphly`
directory:

```bash
conda env create -f environment.yml      # creates the environment "synphly"
conda activate synphly
```

This environment is a reduced version of the [morphen](https://github.com/lucatelli/morphen) environment,
with only the packages Synphly uses. If you already have the morphen environment (`morphen312_v1_0`),
Synphly runs in it as well, with nothing else to install.

Synphly itself is not installed. Run every command from the `Synphly` directory with `python -m synphly`:

```bash
python -m synphly --version
```

CASA needs its runtime data (`casadata`). The first time CASA is imported, it may download or update this
data, so check that `python -c "import casatasks"` works before starting a long run.

## 3. Run a dataset

You need one config file per observation. In the examples, `<exp>` is the experiment name: the MS name without
`.ms`.

**1. Make a config file.**

```bash
python -m synphly init <exp> --wd /path/to/workdir/ --asdm /path/to/<exp>
```

This writes `configs/datasets/<exp>.toml`. If you already have the MS, put it in the working directory as
`<workdir>/<exp>.ms` and leave out `--asdm`. Useful options are `--band K`, to set the band (otherwise it is
guessed from the frequency), and `--hanning`, to Hanning-smooth the data after the import.

**2. Import the data and look at the fields.**

```bash
python -m synphly prepare configs/datasets/<exp>.toml
```

This imports the SDM (if the MS does not exist yet), writes the listobs, and prints the field table with a
suggested `[sources]` block. Nothing is flagged or calibrated.

If the MS already exists, this prints the same report and writes nothing:

```bash
python -m synphly info configs/datasets/<exp>.toml
```

**3. Check the sources.** For recent VLA data with correct scan intents, you usually don't need to change
anything. For early EVLA data, set the calibrators and targets in the `[sources]` section of the config. Use
the block printed by `prepare` as a starting point.

**4. Run.**

```bash
python -m synphly run configs/datasets/<exp>.toml --dry-run    # show what would run; changes nothing
python -m synphly run configs/datasets/<exp>.toml              # full run (can take several hours)
```

**5. Look at the results.** Open `<workdir>/run_report.html` in a web browser. It shows warnings, flux
densities, flag fractions, plots and logs for each step. The calibrated data of each field is in
`<workdir>/fields/`.

## 4. Continue or repeat part of a run

Synphly saves its progress in `<workdir>/synphly_state.json`. You can continue from a step or repeat steps
without starting again:

```bash
python -m synphly steps                                                  # list the step names, in order
python -m synphly run configs/datasets/<exp>.toml --from gains_1         # continue from a step
python -m synphly run configs/datasets/<exp>.toml --only split,statwt    # run only these steps
python -m synphly run configs/datasets/<exp>.toml --force bandpass_1     # recompute these steps' tables
python -m synphly report configs/datasets/<exp>.toml --open              # rebuild the report and open it
```

- A plain `python -m synphly run` reuses calibration tables whose inputs have not changed, so running it again after a
  stop also continues where it left off.
- `--from` and `--only` need the earlier steps to have finished in a previous run.
- `--force all` recomputes everything.

## Command summary

| Command | What it does |
|---|---|
| `python -m synphly init NAME --wd DIR [--asdm PATH] [--band B] [--hanning]` | Write a starter config for a new dataset. |
| `python -m synphly prepare CFG` | Import the data if needed, write the listobs and show the fields. |
| `python -m synphly info CFG` | Same report as `prepare`, for an existing MS; writes nothing. |
| `python -m synphly run CFG [--dry-run]` | Run the pipeline. |
| `python -m synphly run CFG --from STEP` | Continue from a step. |
| `python -m synphly run CFG --only STEP[,STEP]` | Run only some steps. |
| `python -m synphly run CFG --force STEP[,STEP]\|all` | Recompute steps even if nothing changed. |
| `python -m synphly report CFG [--open]` | Rebuild the run report from the saved state. |
| `python -m synphly steps` | List the pipeline steps. |

Every config option, with its default and an explanation, is in
[`configs/template.toml`](configs/template.toml) and [`docs/config_reference.md`](docs/config_reference.md).

## Citation and license

If you use Synphly, please cite it with the Zenodo DOI
[10.5281/zenodo.24088378](https://doi.org/10.5281/zenodo.24088378), or use the "Cite this repository" button
on GitHub (from [`CITATION.cff`](CITATION.cff)).

Synphly is distributed under the GNU General Public License v3.0 (see [`LICENSE`](LICENSE)).
