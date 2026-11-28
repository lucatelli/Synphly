# Synphly configuration reference

Generated from [`configs/template.toml`](../configs/template.toml) by `docs/gen_config_reference.py`. Do not edit by hand: edit the
template comments and re-run the script.

A dataset config only needs the keys that differ from these defaults. Lists of fields can be written as a
comma-separated string (`"0,2"`) or as a TOML array (`[0, 2]`). Unknown keys are an error.

Sections: [`[globals]`](#globals), [`[sources]`](#sources), [`[flagging]`](#flagging), [`[average]`](#average), [`[calibrate]`](#calibrate), [`[fluxscale]`](#fluxscale), [`[imaging]`](#imaging), [`[plotting]`](#plotting), [`[report]`](#report), [`[pipeline]`](#pipeline).

## [globals]

| Key | Default | Description |
|---|---|---|
| `experiment_name` | `""` | REQUIRED. Name of the measurement set to create/use, WITHOUT the .ms extension. |
| `working_directory` | `""` | REQUIRED. Directory where all data products are written. |
| `asdm_file` | `""` | Path of the ASDM to import. If you have no ASDM, set it equal to the MS name without .ms. |
| `load_data` | `true` | Import the ASDM (importasdm) if the MS does not exist yet. |
| `run_only_ms_info` | `false` | Only import the data and write listobs, then stop (legacy v0.5 switch; prefer `synphly prepare`). |
| `do_hanning` | `false` | Hanning smoothing of the imported data. do_hanning = true forces it on; otherwise hanning_mode decides: "auto" -> on at L and S band (strong narrow RFI rings across whole spws without it: 22A-426 S band, a spw went from 25x the noise to the clean level), off above; "on" / "off" -> every band. The band is [calibrate] band, or guessed from the frequency when empty. |
| `hanning_mode` | `"auto"` | (as above) |
| `science_spws` | `"auto"` | Spectral windows kept in the MS that is calibrated. "auto" -> leave out the spws that are ONLY in setup scans that the intent flagging removes anyway (intents only SYSTEM_CONFIGURATION / UNSPECIFIED, or only CALIBRATE_POINTING when [flagging] do_flag_pointing_scans), e.g. 22B-220: X-band spws 0,1 only in a setup scan. A spw with any other scan, or a scan without intents (early EVLA), is kept; if every spw would go, none is left out. The kept spws are written to <experiment_name>_sci[_hs].ms and renumbered from 0; the imported MS is not changed. "all" -> keep every spw (the v0.7 behaviour). "2~65" or "2,3,10~20" -> keep exactly these spw ids of the imported MS. |
| `use_singularity` | `false` | UNTESTED in Synphly (kept from v0.5): run AOFlagger through a singularity container, and the container path. |
| `singularity_path` | `""` | (as above) |
| `ms_info` | `true` | Read MS metadata (fields, intents, spws). Leave true. |
| `report_verbosity` | `3` | Detail level of the flag reports (integer, 3 = v0.5 default). |

## [sources]

| Key | Default | Description |
|---|---|---|
| `flux_calibrator` | `""` | Field names and/or field IDs, comma-separated (string or TOML array). Empty -> taken from the scan intents of the MS. |
| `bandpass_calibrator` | `""` | (as above) |
| `phase_calibrator` | `""` | (as above) |
| `target` | `""` | (as above) |
| `transfer` | `""` | VALID field IDs used by fluxscale. transfer: fields receiving the flux scale (flux calibrator itself, phase calibrators, bandpass calibrator). reference: field ID of the flux calibrator. Empty -> derived from the field roles (transfer = all calibrators, reference = flux calibrator). |
| `reference` | `""` | (as above) |
| `phasecal_for_target` | `{}` | Optional explicit target -> phase calibrator mapping (names or IDs), e.g. `phasecal_for_target = { NGC4278 = "J1221+2813", NGC3031 = "J0958+6533" }` Several receiver bands with band switching: a table per band, e.g. `phasecal_for_target = { "SN 2004C" = { L = "J1035+5628", S = "J1127+5650", C = "J1127+5650" } }` Empty -> assigned automatically by time adjacency of the scans (per band: the closest phase calibrator observed in that band). |

## [flagging]

| Key | Default | Description |
|---|---|---|
| `do_flagging` | `true` | Master switch for the flagging block run before averaging. |
| `do_pre_flagging` | `true` | Pre-flagging: autocorrelations, shadowing, quack, pointing scans and edge channels. |
| `use_aoflagger` | `false` | UNTESTED in Synphly (kept from v0.5): run AOFlagger (natively, or via singularity if globals.use_singularity = true). A failure is logged and the run continues. |
| `do_tfcrop_raw` | `true` | Run flagdata mode='tfcrop' on the native (DATA column) visibilities. |
| `aoflagger_sif` | `"/singularity_containers/lofar_aoflagger_3.1.0.sif"` | AOFlagger (UNTESTED) singularity image and Lua strategy file. |
| `aoflagger_strategy` | `"./aoflagger_strategies/jvla-default.lua"` | (as above) |
| `manual_file` | `""` | Manual flag command file (one flagdata command per line, e.g. mode='manual' scan='1'). Empty = none. |
| `edge_channel_frac` | `0.2` | Fraction of channels ignored at EACH spw edge for the calibration solves (e.g. 0.3 -> the central 40% of the channels are used). |
| `edge_channel_flag_frac_cals` | `0.06` | Fraction of channels FLAGGED at each spw edge for calibrators / science targets, applied when do_flag_edge_channels_cals / do_flag_edge_channels_science are true. |
| `edge_channel_flag_frac_science` | `0.03` | (as above) |
| `do_flag_edge_channels_cals` | `true` | (as above) |
| `do_flag_edge_channels_science` | `true` | (as above) |
| `do_flag_pointing_scans` | `true` | Flag scans with a *POINTING* intent during pre-flagging. Pointing scans may share a calibrator name and, if left unflagged, enter the gain calibration. Only effective with do_pre_flagging = true. |
| `do_intent_flagging` | `true` | Re-apply the intent flags of pre-flagging (pointing, if do_flag_pointing_scans, UNSPECIFIED and SYSTEM_CONFIGURATION) to the MS that is calibrated, right before initial_corrections (step intent_flagging). Independent of do_flagging / do_pre_flagging. Idempotent with pre-flagging; it protects an .avg.ms that was made from an MS without pre-flagging. |
| `quack_interval_beg` | `1.0` | Quack (seconds) at the beginning / end of every scan, all fields (v0.5: 1 s and 1 s). |
| `quack_interval_endb` | `1.0` | (as above) |
| `quack_extra_flux_beg` | `0.0` | Extra quack (seconds) per field role, on top of the above. 0 = off (v0.5 behaviour). |
| `quack_extra_phase_beg` | `0.0` | (as above) |
| `quack_extra_phase_endb` | `0.0` | (as above) |
| `cals_flag_mode_strategy` | `"rflag"` | Autoflagging of calibrated calibrator / science data: rflag \| tfcrop \| none, on datacolumn corrected \| residual \| data. Calibrators: "residual" (their models match the calibration; phase errors show up in the residual). Science: "corrected" (default since v0.7; the targets have no model, MODEL_DATA is the 1 Jy clearcal default, so "residual" means corrected - 1 Jy). As the EVLA pipeline (hifv_checkflag). |
| `cals_datacolumn_to_flag` | `"residual"` | (as above) |
| `science_flag_mode_strategy` | `"rflag"` | (as above) |
| `science_datacolumn_to_flag` | `"corrected"` | (as above) |
| `ntime` | `"scan"` | tfcrop/rflag parameters (see the CASA flagdata documentation). |
| `combinescans` | `false` | (as above) |
| `tfcrop_timecutoff_cals` | `4.0` | (as above) |
| `tfcrop_freqcutoff_cals` | `4.0` | (as above) |
| `tfcrop_freqcutoff_science` | `4.0` | (as above) |
| `tfcrop_timecutoff_science` | `4.0` | (as above) |
| `rflag_timedevscale_cals` | `4.0` | (as above) |
| `rflag_freqdevscale_cals` | `4.0` | (as above) |
| `rflag_timedevscale_science` | `4.0` | (as above) |
| `rflag_freqdevscale_science` | `4.0` | (as above) |
| `growtime_cals` | `80.0` | Flag extension after rflag/tfcrop (flagdata mode='extend', per scan, pre-existing flags included): a channel is flagged for the whole scan when more than growtime % of its times are flagged, a time when more than growfreq % of its channels are. On a bandpass calibrator observed in one long scan this can remove whole antenna x spw, which the targets then lose too (see report_flag_cascade). growfreq applies to the channels that are not flagged in every row (edge channels and manual masks do not count), so a masked spw is not wiped. |
| `growfreq_cals` | `80.0` | (as above) |
| `growtime_science` | `80.0` | (as above) |
| `growfreq_science` | `80.0` | (as above) |
| `growtime_clip` | `75.0` | The same for the extension after the calibrator clip (clip_corrected_1) and after tfcrop on the raw data. |
| `growfreq_clip` | `75.0` | (as above) |
| `growtime_tfcrop_raw` | `80.0` | (as above) |
| `growfreq_tfcrop_raw` | `80.0` | (as above) |
| `report_flag_cascade` | `true` | Warn (and list in run_report.md) when a step leaves an antenna x spw of the bandpass calibrator >= 95 % flagged: the delay/bandpass has no solution for it in the next pass, and calflagstrict flags it on every target. |
| `maxnpieces` | `5` | (as above) |
| `winsize` | `5` | (as above) |
| `do_clip_data` | `true` | Clip the corrected data of the calibrators outside [clipmin, clipmax] (Jy) after pass-1 calibration. Be careful if any source is brighter than clipmax (50 for safety, instead of 30). |
| `clipmin` | `0.0` | (as above) |
| `clipmax` | `50.0` | (as above) |
| `rfi_census` | `"report"` | Pre-calibration RFI census (step rfi_census, after intent_flagging): per spw and channel, persistent RFI on the calibrators (6-sigma outliers in more than rfi_census_outlier_frac of the samples, in at least rfi_census_persistence of the scans) and, for a noise-dominated target, a steady excess of its amplitude over the bandpass calibrator (satellites; E > rfi_census_steady_excess). A spw is at risk when more than rfi_census_risk_frac of its central (solve) channels are contaminated on the bandpass/flux calibrator; it is hopeless when fewer than max(8, rfi_census_min_clean x nchan) channels are clean on the calibrators. RFI seen only on the target is reported, never flagged. "report" (default) writes rfi_census/ and a run_report section with a suggested mask (usable as manual_file) and changes no flags; "apply" flags the calibrator-contaminated channels of the at-risk spws and the hopeless spws, nothing else; "off" skips the step. rfi_census_max_rows: rows read per field and spw (evenly subsampled). |
| `rfi_census_nsigma` | `6.0` | (as above) |
| `rfi_census_outlier_frac` | `0.05` | (as above) |
| `rfi_census_persistence` | `0.5` | (as above) |
| `rfi_census_steady_excess` | `2.0` | (as above) |
| `rfi_census_risk_frac` | `0.25` | (as above) |
| `rfi_census_min_clean` | `0.15` | (as above) |
| `rfi_census_max_rows` | `40000` | (as above) |

## [average]

| Key | Default | Description |
|---|---|---|
| `do_average` | `true` | Average the data after flagging (flagging is always done on the native data). Skipped if the .avg.ms already exists. |
| `time_avg` | `true` | Time averaging and its bin, e.g. "6s". |
| `timebin_avg` | `"6s"` | (as above) |
| `channel_avg` | `false` | Channel averaging. chan_out_avg is the number of OUTPUT channels per spw (not the averaging factor): 128 channels with chan_out_avg = 64 -> factor 2. Must not exceed the channels of any spw. |
| `chan_out_avg` | `32` | (as above) |

## [calibrate]

| Key | Default | Description |
|---|---|---|
| `do_initial_cal` | `true` | Initial corrections (antenna positions, gain curve, opacity). |
| `do_rq_correction` | `false` | Requantizer gain correction (gencal caltype='rq'), added to the initial corrections when true. Off by default: it gave problems on many early-EVLA and some recent datasets, with equal or better products without it. |
| `do_syspower_diagnostic` | `true` | Diagnostic of the requantizer (rq) and switched-power (swpow) gains, which are not applied (except rq with do_rq_correction): their tables are made with gencal and the flux bias expected between the flux calibrator and each phase calibrator, and between each phase calibrator and its targets, is logged per baseband (calibration/syspower_diagnostic.json and run_report.md). A warning is issued when a bias exceeds syspower_warn_frac (e.g. 23A-324, K band: rq 1.22-1.30 between 3C286 and J1638+5720). |
| `syspower_warn_frac` | `0.05` | (as above) |
| `do_phase_transfer_diagnostic` | `true` | Phase-transfer diagnostic (read-only): each interior phase-calibrator scan is predicted from its neighbours' scan-averaged phases, as a target is, and compared with its own short (all_solint_short_p) solutions. Gives the residual phase between calibrator visits, the expected target coherence vs frequency and the spectral-index bias it causes (plots/<i>_phase_transfer_*, calibration/<i>_phase_transfer.json, run_report.md); warns when the target coherence at the top of the band is below 0.95 (consider self-calibration). |
| `do_phase_path_interp` | `true` | Path-consistent phase interpolation for the targets. applycal interpolates the phase calibrator's scan phases linearly in time, each spw along the shortest arc. When the path change between two visits exceeds half a wavelength in part of the band (19 mm at 8 GHz), the upper spws are interpolated the wrong way round and the target gets a phase step inside the band. The change is fitted with one path per antenna and receiver band; when solutions are aliased, the targets get a dense copy of the phase table (<..>_allcal_p_inf_.._pathinterp.tb) that follows the right arc (a warning and a table in run_report.md list the visits and antennas). Antennas whose fit is not unique (narrow fractional bandwidth) are left as they are. It does not remove the phase wander between visits. false: plain per-spw interpolation of allcal_p_inf. |
| `do_setjy` | `true` | Set the flux calibrator model (Perley-Butler 2017). |
| `do_refant` | `true` | Reference antenna: "None" -> chosen automatically by the fraction of good solutions; otherwise a list such as "ea12,ea13,ea02". |
| `refant` | `"None"` | (as above) |
| `band` | `""` | VLA band letter of the flux model: L, S, C, X, U (= Ku), K, A (= Ka), Q. Note: for Ka band use "A", for Ku band use "U". Empty -> per spw, from the spw name or frequency (several receivers in one MS: per band; v0.8). |
| `bp_solint_K` | `"inf"` | Bandpass-calibrator solves: delay (K), phase (G p), amplitude+phase (G ap), bandpass (BP). Solution intervals are CASA solints: "inf", "int", "<n>s", "<n>min", "<n>s,<n>ch". |
| `minsnr_K` | `3.0` | (as above) |
| `bp_solint_G_p` | `"18s"` | (as above) |
| `minsnr_bp_G_p` | `3.0` | (as above) |
| `bp_solint_G_ap` | `"36s"` | (as above) |
| `bp_solint_BP` | `"inf"` | (as above) |
| `minsnr` | `3.0` | minsnr of the gain solves on all calibrators. |
| `all_solint_short_p` | `"18s"` | Gain solves on all calibrators: short/long phase, short/scan-combined amplitude+phase. |
| `all_solint_short_ap` | `"36s"` | (as above) |
| `all_solint_long_p` | `"inf"` | (as above) |
| `all_solint_inf_ap` | `"inf"` | (as above) |
| `bp_applymode` | `"calflag"` | applycal applymode for the bandpass calibrator, the gain calibrators and the science targets: calflag \| calflagstrict \| trial \| flagonly \| flagonlystrict \| calonly. |
| `ph_ap_applymode` | `"calflag"` | (as above) |
| `science_applymode` | `"calflagstrict"` | (as above) |
| `bp_fillgaps` | `8` | bandpass fillgaps (channels). |
| `do_bandpass_1st_run` | `true` | Pass 1: bandpass, gains, apply to the science targets (and split them, to check pass-1 quality). calwt_1st / calwt_2nd: scale the weights by the gains in applycal. Off since v0.9.0 (v0.5.1: true / false): without switched-power normalisation each spw keeps its raw amplitude scale, so calwt weights are wrong by its square; the targets get noise weights from statwt (do_run_statwt). |
| `do_gain_calibration_1st_run` | `true` | (as above) |
| `do_apply_science_1st_run` | `true` | (as above) |
| `calwt_1st` | `false` | (as above) |
| `all_ap_inf_per_scan` | `false` | fluxboot mode: solve the amplitude table applied to the targets (allcal_ap_inf_fb) once per phase-calibrator scan (combine=''), interpolated linearly onto the targets, instead of once for the whole observation (combine='scan'). Follows gain/opacity drifts over long tracks (the EVLA pipeline solves 46 s amplitudes). |
| `do_bandpass_2nd_run` | `true` | Pass 2 (after autoflagging the pass-1 corrected data). |
| `do_gain_calibration_2nd_run` | `true` | (as above) |
| `calwt_2nd` | `false` | (as above) |
| `reset_target_flags_pass2` | `true` | Before the pass-2 apply to the targets, restore their flags from before the pass-1 apply (target rows only). Flags that came only from failed pass-1 solutions (applymode calflagstrict) are then not carried over where pass 2 has good solutions; nothing else flags the targets between the two applies. |
| `do_apply_science` | `true` | Apply the final calibration to the science targets, then autoflag them. |
| `do_flag_science` | `true` | (as above) |
| `do_run_statwt` | `true` | statwt on the split target MSs (pass-1 *_1 and final), after the science flagging. calwt alone does not give noise weights for VLA data without switched-power normalisation (each spw keeps its raw amplitude scale). The calibrated MS keeps its applycal weights: with false (and a fresh split) the targets keep those weights. |
| `statwt_timebin` | `"12s"` | (as above) |
| `statwt_statalg` | `"classic"` | statalg: classic (default) lets residual RFI lower the weight of the bins it hits; chauvenet rejects outliers before the variance and gives those bins a clean weight (GJ3323 S band: 38.6 against 44.8 uJy; v0.9.1). |
| `do_split` | `true` | Split the calibrated data per field; timebin_longer = timebin of the extra time-averaged copies. |
| `split_per_band` | `true` | Several receiver bands in the calibrated MS (e.g. L+S+C): split each field per band, into fields/<field>/<field>_<band>.calibrated[_1].ms (band letters L S C X U=Ku K A=Ka Q; spws renumbered from 0 in each). A field without data in a band gets no split for it. false -> one MS per field with all spws (v0.7). A single-band MS is not affected. |
| `timebin_longer` | `"6s"` | (as above) |
| `timebin` | `"6s"` | Not used for now. |
| `width` | `1` | (as above) |
| `solint` | `"60s"` | (as above) |

## [fluxscale]

| Key | Default | Description |
|---|---|---|
| `fitorder` | `"auto"` | fluxscale fitorder: "auto" -> 1 if the fractional bandwidth >= fitorder_bw_threshold, else 0 (v0.5 behaviour); or "0" / "1". |
| `fitorder_bw_threshold` | `0.05` | (as above) |
| `incremental` | `false` | fluxscale incremental mode. false (v0.5): the fluxscale table replaces the ap gains when applied. |
| `spectrum_mode` | `"fluxboot"` | How the bootstrapped flux scale reaches the phase calibrators and targets. "fluxboot" (default): fit log S vs log nu to the per-spw fluxscale fluxes (synphly.calib.spectral), set `that spectrum as the model of the secondary calibrators (setjy manual), re-solve the amplitude gains` `against it with the short phases as prior, and apply those (no fluxscale table), as EVLA` `hifv_fluxboot/finalcals and e-MERLIN. Applied: calibrators p_short + ap_short_fb, targets` `p_inf + ap_inf_fb.` "fluxscale_table" (v0.5): the per-spw fluxscale table derived from all_solint_inf_ap is applied. `Per-spw scatter of the fluxscale fluxes shows up as spw/baseband steps in the corrected data, and at` `high frequencies the flux scale can be biased by phase decorrelation (x2-3 at K band on 23A-324).` |
| `fluxboot_source` | `"short"` | fluxboot only: the fluxscale result that is fitted: "short" (all_solint_short_ap) or "inf" (all_solint_inf_ap, combine=scan; can be biased by phase decorrelation at high frequencies). |
| `fluxboot_fitorder` | `"auto"` | fluxboot only: order of the log S - log nu polynomial. "auto" -> the lowest order that no higher order (up to fluxboot_max_order) beats by more than 10 in BIC, so a peaked spectrum gets order 2-3 even when order 1 does not help; "hifv" -> the NRAO pipeline fractional-bandwidth heuristic; or "0".."3". |
| `fluxboot_max_order` | `3` | (as above) |
| `fluxboot_clip_sigma` | `3.0` | fluxboot only: outlier spws are clipped at fluxboot_clip_sigma (MAD-scaled); fractional error added in quadrature to the fluxscale errors; spws with flux/error below fluxboot_min_snr are not fitted. |
| `fluxboot_frac_err_floor` | `0.01` | (as above) |
| `fluxboot_min_snr` | `3.0` | (as above) |
| `fluxboot_tsys_exclusion` | `true` | fluxboot only: leave a spw out of the fit when its deviation from the fit without it (> fluxboot_tsys_frac) is matched by the Tsys excess of the phase calibrator over the flux calibrator in that spw, from the switched-power diagnostic (opposite sign, size within 50 %). E.g. geostationary satellites raising Tsys near the Clarke belt (22A-426 S band, J2246-1206 spw 15: -11 % measured, +12.5 % Tsys). Needs [calibrate] do_syspower_diagnostic. |
| `fluxboot_tsys_frac` | `0.05` | (as above) |
| `fluxboot_band_mode` | `"joint"` | fluxboot only, several receiver bands in one MS (e.g. L+S+C+X): "joint" -> one smooth spectrum over all bands (continuous model and target SED; each band is also fitted alone as a check, and a band more than fluxboot_band_tolerance off the joint model gets its own model); "per_band" -> one fit and one model per band. A single-band MS is not affected. |
| `fluxboot_band_tolerance` | `0.05` | fluxboot_band_mode = "joint": a band whose median residual against the joint model exceeds this fraction gets its own model, and the joint model is refitted without it (22A-426, J2246-1206: L band -18 %) |
| `fluxboot_robust_clip` | `true` | fluxboot: also try the outlier clipping at the lower orders (from a power law up) and keep a lower order's clipping when its fit has less than half the median \|residual\| over all spws. A high order can bend onto a group of RFI spws and clip nothing (22A-426: L-band spws 2-4 and 9; S-band spw 15). false -> the v0.7 clipping. |
| `fluxboot_opacity_term` | `"auto"` | fluxboot: atmospheric opacity term. A calibrator at another airmass than the flux calibrator carries the opacity the weather model missed: exp(-x tau dAM), the 22 GHz water line at K band (23A-324 UGC05101 / J0921+6215, dAM 0.87: a cubic followed it and the target spectral index came out ~0.15 steeper). "auto" fits S(nu) exp(-beta tau) and sets S(nu) as the model when the term is significant (BIC), physical (x = beta/dAM in (-0.5, 3]) and tau varies across the band (K/Ka/Q); "off" -> the v0.8 fit. The BIC-selected order gives the conservative beta; fluxboot_fitorder = "1" (power law + term) gives the largest. |
| `fluxboot_opacity_min_dairmass` | `0.2` | minimum \|airmass(calibrator) - airmass(flux calibrator)\| for the opacity term |

## [imaging]

| Key | Default | Description |
|---|---|---|
| `do_imaging` | `false` | Images of the split target MSs (one per target and receiver band) + a radio map of each (<wd>/plots/imaging/*_map.png). Needs the split step. |
| `imager` | `"wsclean"` | wsclean (default; an external program) \| tclean (mtmfs, nterms 2, auto-multithresh) |
| `wsclean_install` | `"auto"` | Where WSClean comes from. "auto": wsclean_sif, then a native `wsclean` on the PATH, then a container image in $SYNPHLY_WSCLEAN_SIF, $SYNPHLY_CONTAINER_DIR or ~/.synphly/containers; if there is none, the image (~1.6 GB) is downloaded once into ~/.synphly/containers (SYNPHLY_AUTO_FETCH=0 turns that off). "container" / "native" force one. |
| `wsclean_sif` | `""` | path of a WSClean Singularity/Apptainer image (empty: searched as above) |
| `wsclean_container_url` | `""` | download URL of the container image (empty: the registered one, see synphly/wsclean.py) |
| `wsclean_temp_dir` | `""` | directory for the WSClean temporary files (empty: next to the images); fast local disk helps |
| `wsclean_extra_args` | `""` | extra WSClean arguments, appended to the command (do not repeat the ones synphly sets) |
| `fov_pb_factor` | `1.0` | Geometry: field of view = fov_pb_factor x primary-beam FWHM (1.02 lambda/D at the mean frequency); cell = (lambda/B_max) / pix_per_beam. Above max_imsize pixels the cell is coarsened to cover the same field (fewer pixels per beam; no uv-taper). |
| `pix_per_beam` | `5.0` | (as above) |
| `max_imsize` | `10240` | (as above) |
| `robust` | `0.5` | Briggs robust; clean iterations; MFS sub-bands (WSClean -channels-out, -fit-spectral-pol min(3, n)) |
| `niter` | `100000` | (as above) |
| `nchan_out` | `4` | (as above) |
| `multiscale` | `true` | (as above) |
| `nsigma_automask` | `4.0` | WSClean -auto-mask / -auto-threshold (in sigma) |
| `nsigma_autothreshold` | `2.0` | (as above) |
| `apply_primary_beam` | `true` | primary-beam correction (WSClean -apply-primary-beam; tclean pbcor). Not applied at P band. |
| `threads` | `0` | WSClean threads (0 = all cores) |
| `parallel` | `false` | tclean only: parallel = true only under mpicasa |

## [plotting]

| Key | Default | Description |
|---|---|---|
| `plot_backend` | `"python"` | Plot backend: python \| plotms \| none. And what to plot. |
| `plot_caltables` | `true` | (as above) |
| `plot_visibilities` | `true` | (as above) |
| `plot_flag_stats` | `true` | (as above) |
| `plot_bootstrap_breakdown` | `true` | Diagnostic figure per phase calibrator and pass (plots/<i>_bootstrap_breakdown_<name>_<id>.{pdf,png}): the per-spw bootstrapped flux (from the allcal_ap_short gains that fluxscale uses) per antenna and per scan, with the slope inside each baseband. A feature common to all antennas and scans is in the sky or common to the system; one from a subset is instrumental. Reads the gain table only; nothing is solved. |
| `mem_fraction` | `0.5` | Fraction of the available RAM used per data chunk by the visibility plots, in (0, 1]. Larger = faster, more memory. Plotting only; no effect on the calibration. |

## [report]

| Key | Default | Description |
|---|---|---|
| `format` | `"html"` | Run report in the working directory: run_report.json always, plus "html" (run_report.html: overview, warnings, tables and plot galleries; open it in a browser) \| "markdown" (run_report.md) \| "both". |
| `thumbnails` | `true` | small copies of the plots (plots/.thumbs) so the HTML galleries load fast |
| `refresh_each_step` | `true` | rewrite the report after every step: open run_report.html to follow a running pipeline (it reloads every minute) |

## [pipeline]

| Key | Default | Description |
|---|---|---|
| `reuse_tables` | `"auto"` | Calibration table reuse: auto (reuse only if the recorded inputs match) \| always (any existing table with the expected name, v0.5 behaviour) \| never (always recompute). |
