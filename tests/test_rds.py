import numpy as np

from ghosdr.rds import (
    BIT_RATE,
    MPX_RATE,
    PILOT_HZ,
    SUBCARRIER_HZ,
    checkword,
    correct_block,
    decode_bitstream,
    decode_iq,
    decode_mpx,
    make_block,
    match_offset,
    syndrome,
)


def _group_bits(groups: list[tuple[int, int, int, int]]) -> list[int]:
    offsets = ("A", "B", "C", "D")
    bits: list[int] = []
    for words in groups:
        for info, offset in zip(words, offsets):
            block = make_block(info, offset)
            bits.extend((block >> shift) & 1 for shift in range(25, -1, -1))
    return bits


def _ps_groups(
    text: str = "RADIO 1 ", repeats: int = 1
) -> list[tuple[int, int, int, int]]:
    groups = []
    for index in range(4):
        first, second = text[index * 2 : index * 2 + 2].ljust(2)
        header = (10 << 5) | (1 << 4) | index
        groups.append((0xC201, header, 0, (ord(first) << 8) | ord(second)))
    return groups * repeats


def _synth_mpx(bits: list[int], rate: float = MPX_RATE) -> np.ndarray:
    encoded: list[int] = []
    previous = 0
    for bit in bits:
        previous ^= int(bit)
        encoded.append(previous)
    wave = np.concatenate([
        np.concatenate((
            np.full(72, 1 if bit else -1),
            np.full(72, -1 if bit else 1),
        ))
        for bit in encoded
    ]).astype(float)
    time = np.arange(wave.size) / rate
    carrier = np.cos(2 * np.pi * SUBCARRIER_HZ * time)
    pilot = np.cos(2 * np.pi * PILOT_HZ * time)
    return 0.5 * wave * carrier + 0.5 * pilot


def test_offsets_and_single_bit_correction() -> None:
    block = make_block(0x1234, "A")
    assert syndrome(block) == 0x0FC
    assert match_offset(block) == "A"
    assert match_offset(block ^ (1 << 25)) is None
    for position in (0, 7, 15, 25):
        info, valid = correct_block(block ^ (1 << position), "A")
        assert valid
        assert info == 0x1234
    assert checkword(0x1234, "B") == 0x10E
    assert BIT_RATE == SUBCARRIER_HZ / 48


def test_group_parsing_ps_rt_and_flags() -> None:
    groups = _ps_groups()
    for index, chunk in enumerate(("HELL", "O RD", "S", "   ")):
        text = chunk.ljust(4)
        header = (2 << 12) | (1 << 10) | (10 << 5) | index
        third = (ord(text[0]) << 8) | ord(text[1])
        fourth = (ord(text[2]) << 8) | ord(text[3])
        groups.append((0xC201, header, third, fourth))

    state = decode_bitstream(_group_bits(groups))

    assert state["pi"] == "C201"
    assert state["ps"] == "RADIO 1"
    assert state["pty"] == "Pop Music"
    assert state["tp"] == 1
    assert state["rt"] == "HELLO RDS"


def test_clock_time_and_alternate_frequencies() -> None:
    mjd, hour, minute = 60310, 12, 34
    clock_header = (4 << 12) | ((mjd >> 15) & 3)
    clock_third = ((mjd & 0x7FFF) << 1) | ((hour >> 4) & 1)
    clock_fourth = ((hour & 0xF) << 12) | (minute << 6)
    af_header = (10 << 5)
    state = decode_bitstream(_group_bits([
        (0xC201, clock_header, clock_third, clock_fourth),
        (0xC201, af_header, (12 << 8) | 100, 0),
    ]))
    assert state["ct"] == "2024-01-01 12:34 +00:00"
    assert state["af"] == [88.7, 97.5]


def test_mpx_modem_roundtrip() -> None:
    bits = [0, *_group_bits(_ps_groups(repeats=3))]
    mpx = _synth_mpx(bits)

    assert decode_mpx(mpx)["ps"] == "RADIO 1"


def test_iq_decode_recovers_station_name() -> None:
    bits = [0, *_group_bits(_ps_groups("FM TEST ", repeats=3))]
    mpx = _synth_mpx(bits)
    iq = np.exp(1j * 2 * np.pi * np.cumsum(mpx) / MPX_RATE)

    assert decode_iq(iq, MPX_RATE)["ps"] == "FM TEST"
