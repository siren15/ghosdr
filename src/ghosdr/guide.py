"""Curated first-session stops for newcomers."""

from dataclasses import dataclass


@dataclass(frozen=True)
class GuideStop:
    title: str
    band: str
    frequency_mhz: float
    mode: str
    description: str
    tip: str


GUIDE_STOPS = (
    GuideStop(
        "FM broadcast",
        "FM 88–108",
        98.0,
        "FM",
        "Commercial FM is the easiest signal to hear. Wide audio, strong carriers, simple tuning.",
        "Stations sit about 200 kHz apart. If this one is quiet, slide to the nearest strong peak.",
    ),
    GuideStop(
        "Airband voice",
        "Airband 118–137",
        121.5,
        "AM",
        "Aircraft and tower voice uses AM. The crackle is normal; squelch-like bursts are transmissions.",
        "121.5 MHz is the international emergency frequency and is often quiet by design.",
    ),
    GuideStop(
        "NOAA weather",
        "Weather 162–163",
        162.55,
        "FM",
        "Continuous weather broadcasts from fixed transmitters, usually easier to copy than airband.",
        "Coverage is regional; 162.55 MHz is one of three common US channels.",
    ),
    GuideStop(
        "NOAA APT image",
        "NOAA APT 137–138",
        137.62,
        "FM",
        "Weather satellites send rolling grayscale images on a 2.4 kHz subcarrier inside FM audio.",
        "Record 30 s of audio, then open the Decode tab and choose the recording to turn it into an image.",
    ),
    GuideStop(
        "10 m SSB",
        "Ham 10 m 28–30",
        28.4,
        "USB",
        "Ham voice on the 10 m band. Upper sideband narrows the audio to 300–3000 Hz.",
        "SSB needs fine tuning. Use the Hz and kHz buttons to make a voice station intelligible.",
    ),
    GuideStop(
        "2 m simplex",
        "2 m 144–148",
        146.52,
        "FM",
        "The North American 2 m simplex calling frequency; line-of-sight range, often very clear.",
        "Local activity varies. Repeaters are common and use offsets from the published band plan.",
    ),
    GuideStop(
        "70 cm simplex",
        "70 cm 420–450",
        446.0,
        "FM",
        "Short-range UHF voice. Shorter antennas and less skywave than 2 m.",
        "Indoors you may hear little; try near a window or use an outdoor antenna.",
    ),
    GuideStop(
        "ADS-B 1090",
        "ADS-B 1080–1100",
        1090.0,
        "FM",
        "Aircraft transponders. Audio is just data bursts; the Aircraft tab decodes the tracks.",
        "Position needs several CPR frames. Watch the map fill over a few seconds.",
    ),
)
