# Beginner SDR roadmap

Goal: make the first ten minutes with ghosdr successful. A newcomer should be able to find a real signal, hear it, understand what it is, and know what to try next.

## Constraints

- RTL2838/R820T covers roughly 24–1700 MHz. HF below 24 MHz needs an upconverter or direct-sampling firmware.
- Sample rate is fixed at 2 MS/s. Mode S decoding depends on that rate.
- Current app already has spectrum, waterfall, bookmarks, aircraft tracking, FM/AM/USB/LSB/CW audio, and 1 Hz tuning.
- Digital modes (FT8, RTTY, etc.) need dedicated decoders; out of scope unless a specific decoder is added.

## Phases

### Phase 1 — Discovery

1. **Guided first session** — done
   - Curated one-click stops: FM broadcast, airband, weather radio, 10 m SSB, 2 m, 70 cm, ADS-B.
   - Each stop selects band, frequency, and audio mode, then shows a short explanation and tip.
   - Acceptance: clicking a stop visibly changes band, tuned frequency, mode, and explanation; stops stay inside known bands.

2. **Signal finder / band scan** — done
   - Sweep the selected band, rank spectral peaks, and list them as clickable candidates.
   - Suggest likely service and mode from frequency plus measured bandwidth.
   - Implemented with capped 1 MHz steps (max 80) and ranked peaks from each 2 MS/s snapshot.
   - Acceptance: scan completes without retuning on every peak; clicking a result tunes once to its frequency.

3. **Band-plan overlay** — done
   - Shade allocations and label them on the spectrum plot.
   - Show common sub-bands (FM, airband, NOAA weather, ham allocations, ADS-B).
   - Toggleable via **Band plan overlay**; only allocations overlapping the current 2 MHz view are shaded and labeled.
   - Acceptance: overlay can be toggled and does not hide the noise floor.

4. **Signal explainer panel** — partial
   - Selected frequency shows typical bandwidth, mode, what the sound means, and receive-only notes.
   - Guided-stop text is implemented in the Spectrum panel; arbitrary-frequency lookup is still pending.
   - Acceptance: every guided stop has a non-empty explanation and tip.

### Phase 2 — Understanding

5. **S-meter and gain guide** — done
   - Derive signal strength from IQ power; show relative dBFS/SNR, not calibrated dBm.
   - Manual gain steps plus Auto, with clear weak-signal and overload hints.
   - Acceptance: meter responds to a strong signal; gain changes are reflected in the meter without needing a retune.

6. **Audio/IQ recording and playback** — done
   - Records 30 s of demodulated audio as WAV and 10 s of raw IQ as `.npy` in `~/.ghosdr/recordings`.
   - WAV plays in-browser; IQ replay feeds the existing spectrum/waterfall path, or downloads as a file.
   - Acceptance: a recording can be replayed with no dongle attached; file size and duration are shown.

### Phase 3 — Decode

7. **NOAA APT weather images** — done (Decode tab)
   - Tune 137 MHz, record 30 s of FM audio, then decode the 2.4 kHz subcarrier into 2080-pixel image lines.
   - NOAA 15/18/19 chips, **Record + decode 30 s**, a saved-recording list, and a guided APT stop all live in the Decode tab; weak or noisy audio reports a clear error.
   - Acceptance: synthetic APT lines decode with correct brightness order in tests; no-sync audio raises a visible UI error. Live rolling decode is deferred.

8. **FM RDS decode** — done (offline IQ capture)
   - FM-demodulate IQ to MPX, recover the 57 kHz subcarrier from the 19 kHz pilot, decode 1187.5 bit/s RDS groups.
   - Decode tab shows PI, PS, programme type, and RadioText; **Decode live 10 s** captures the tuned station, or decode a saved FM-band IQ recording.
   - Acceptance: synthetic RDS groups and MPX/IQ round-trips decode station text in tests; missing RDS leaves the display empty.

## Delivery order

1. Guided first session and signal explainer text.
2. Signal finder, so quiet curated frequencies have a fallback.
3. Band-plan overlay and S-meter.
4. Recording/playback.
5. APT and RDS decoders.

Keep each slice small: one UI surface, one data source, tests with fake inputs, and a startup smoke check.
