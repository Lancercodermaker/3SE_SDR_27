"""Gate M2 tests: real GNU Radio 3.10 flowgraph on RM26 captures, dual-RX, and YAML swap drill."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import yaml

from gnuradio.ddc_flowgraph import WidebandParallelDdcFlowgraph, build_pfb_channelizer_placeholder
from gnuradio.receiver_app import run_receiver_offline
from rm27_sdr.l4_tactical import ReceiverRole
from rm27_sdr.paths import configs_dir, datasets_dir
from tx_nanosdr import (
    synthesize_composite_wideband,
    synthesize_info_burst,
    synthesize_jam_key,
)


def _try_datasets_root() -> Path | None:
    try:
        ds = datasets_dir()
    except RuntimeError:
        return None
    return ds if ds.is_dir() else None


def test_pfb_channelizer_reserved_placeholder() -> None:
    with pytest.raises(NotImplementedError):
        build_pfb_channelizer_placeholder(num_channels=4, sample_rate_hz=4_000_000)


@pytest.mark.parametrize(
    ("rel", "fs", "fc", "scale", "start_sample", "max_samples", "stream", "offset_hz", "expected_key", "expected_cmds"),
    [
        ("official_and_samples/RX_BLUE_ganrao_1", 2_000_000, 434_920_000, 1.0, 0, 1_500_000, "jam", 0.0, "fcYqTC", set()),
        ("official_and_samples/RX_BLUE_ganrao_2", 2_000_000, 434_620_000, 1.0, 0, 1_500_000, "jam", 0.0, "fcYqTC", set()),
        ("official_and_samples/RX_BLUE_ganrao_3", 2_000_000, 434_320_000, 1.0, 0, 1_500_000, "jam", 0.0, "fcYqTC", set()),
        ("official_and_samples/disturb_rx_red_level1_20260522_0848_6s.fc32", 1_000_000, 432_200_000, 1.0, 0, 1_500_000, "jam", 0.0, "JzMyK0", set()),
        ("official_and_samples/RX_BLUE (2)", 2_000_000, 433_920_000, 1.0, 0, 2_000_000, "jam", 1_000_000.0, "fcYqTC", set()),
        ("official_and_samples/blue_info_1M/blue_info_1M.fc32", 1_000_000, 433_920_000, 1.0, 0, 2_000_000, "info", 0.0, None, {"0x0A01", "0x0A02", "0x0A03", "0x0A04", "0x0A05"}),
        ("RADAR_RADIO/radio_logs/match_20260805_103042_249600.c64", 1_000_000, 432_200_000, 2048.0, 800_200_000, 1_000_000, "jam", 0.0, "fgN1FR", set()),
        ("RADAR_RADIO/radio_logs/match_20260806_090023_018798.c64", 1_000_000, 432_200_000, 2048.0, 203_600_000, 1_000_000, "info", 0.0, None, {"0x0A03", "0x0A04"}),
        ("RADAR_RADIO/radio_logs/match_20260806_195406_807264.c64", 1_000_000, 432_200_000, 2048.0, 460_200_000, 1_000_000, "info", 0.0, None, {"0x0A02", "0x0A03", "0x0A04"}),
        ("RADAR_RADIO/radio_logs/match_20260807_111711_869013.c64", 1_000_000, 432_200_000, 2048.0, 76_300_000, 1_000_000, "jam", 0.0, "JnpRs8", set()),
        ("RADAR_RADIO/radio_logs/match_20260807_112859_864927.c64", 1_000_000, 432_200_000, 2048.0, 60_800_000, 1_000_000, "jam", 0.0, "gS0Y6v", set()),
        ("raw_data_1_本场己方为红方/raw_data.bin", 1_000_000, 432_200_000, 1.0, 268_200_000, 1_000_000, "jam", 0.0, "PAxlH8", set()),
        ("raw_data_1_本场己方为红方/raw_data.bin", 1_000_000, 432_200_000, 1.0, 914_700_000, 1_000_000, "jam", 0.0, "WAeWf2", set()),
    ],
)
def test_gnuradio_offline_real_rm26_captures(
    rel: str,
    fs: int,
    fc: int,
    scale: float,
    start_sample: int,
    max_samples: int,
    stream: str,
    offset_hz: float,
    expected_key: str | None,
    expected_cmds: set[str],
) -> None:
    ds = _try_datasets_root()
    if ds is None:
        pytest.skip("RM27_ASSETS_ROOT/Datasets is not mounted")
    fp = ds / rel
    if not fp.is_file():
        pytest.skip(f"Missing capture: {rel}")

    rf_prof = configs_dir() / "rf_profiles" / "rm26_433_narrowband_fsm.yaml"
    air_prof = configs_dir() / "air_profiles" / "rm26_gfsk_v1_5.yaml"
    sch = configs_dir() / "protocol_schemas" / "rm26_v1_3_1.yaml"

    role = ReceiverRole.INFO_ONLY if stream == "info" else ReceiverRole.JAM_FSM
    summary = run_receiver_offline(
        source_type="file_replay",
        rf_profile_path=rf_prof,
        air_profile_path=air_prof,
        protocol_schema_path=sch,
        role=role,
        rx_team="blue" if "BLUE" in rel or "blue" in rel else "red",
        jam_level=1,
        file_path=fp,
        sample_rate_hz=fs,
        center_freq_hz=fc,
        full_scale=scale,
        start_sample=start_sample,
        max_samples=max_samples,
        explicit_info_offset_hz=offset_hz if stream == "info" else None,
        explicit_jam_offset_hz=offset_hz if stream == "jam" else None,
    )
    assert summary.frames_ok >= 1
    if expected_key is not None:
        assert expected_key in summary.decoded_keys
    if expected_cmds:
        assert expected_cmds.issubset(set(summary.decoded_cmd_counts))


def test_gnuradio_concurrent_wideband_and_phase_b_c_roles() -> None:
    air_prof = configs_dir() / "air_profiles" / "rm26_gfsk_v1_5.yaml"
    sch = configs_dir() / "protocol_schemas" / "rm27_v1_0_0.yaml"

    info_art = synthesize_info_burst(
        [
            (0x0A01, {"heavy_x_cm": 500, "heavy_y_cm": 600, "sentry_x_cm": 900, "sentry_y_cm": 1200}),
            (0x0A04, {"remaining_gold": 321, "total_gold": 987}),
            (0x0A05, {"sentry_posture": 5, "enemy_fortify_radius_mm": 400}),
        ],
        air_profile_path=air_prof,
        schema_path=sch,
        repeat_bursts=3,
    )
    jam_art = synthesize_jam_key(
        "Rm27Ok",
        air_profile_path=air_prof,
        schema_path=sch,
        repeat_frames=8,
    )
    comp = synthesize_composite_wideband(
        info_art,
        jam_art,
        sample_rate_hz=4_000_000,
        center_freq_hz=434_420_000,
        info_offset_hz=-500_000.0,
        jam_offset_hz=+500_000.0,
        jsr_db=10.0,
        snr_db=28.0,
    )

    # Phase A: single-port wideband parallel decodes BOTH info and jammer simultaneously
    res_a = run_receiver_offline(
        source_type="rf_sim",
        rf_profile_path=configs_dir() / "rf_profiles" / "rm26_433_single_wideband.yaml",
        air_profile_path=air_prof,
        protocol_schema_path=sch,
        role=ReceiverRole.BOTH,
        rx_team="blue",
        jam_level=1,
        sim_vectors=comp.samples,
        sample_rate_hz=4_000_000,
        center_freq_hz=434_420_000,
    )
    assert "Rm27Ok" in res_a.decoded_keys
    assert {"0x0A01", "0x0A04", "0x0A05"}.issubset(set(res_a.decoded_cmd_counts))

    # Phase B: dual-RX split (RX0 jammer, RX1 clean info)
    info_only_shifted = (
        np.resize(
            np.interp(
                np.linspace(0, info_art.samples.size - 1, comp.samples.size),
                np.arange(info_art.samples.size),
                info_art.samples.real,
            )
            + 1j
            * np.interp(
                np.linspace(0, info_art.samples.size - 1, comp.samples.size),
                np.arange(info_art.samples.size),
                info_art.samples.imag,
            ),
            comp.samples.size,
        )
        * np.exp(1j * 2.0 * np.pi * (-500_000.0) * np.arange(comp.samples.size) / 4_000_000.0)
    ).astype(np.complex64)
    dual_iq = np.vstack([comp.samples, info_only_shifted])
    res_b = run_receiver_offline(
        source_type="rf_sim",
        rf_profile_path=configs_dir() / "rf_profiles" / "rm26_433_dual_rx_split.yaml",
        air_profile_path=air_prof,
        protocol_schema_path=sch,
        role=ReceiverRole.BOTH,
        rx_team="blue",
        jam_level=1,
        sim_vectors=dual_iq,
        sample_rate_hz=4_000_000,
        center_freq_hz=434_420_000,
    )
    assert "Rm27Ok" in res_b.decoded_keys
    assert {"0x0A01", "0x0A04", "0x0A05"}.issubset(set(res_b.decoded_cmd_counts))

    # Dynamic L3 narrowing switches single_wideband to narrowband info branch
    res_l3_narrow = run_receiver_offline(
        source_type="rf_sim",
        rf_profile_path=configs_dir() / "rf_profiles" / "rm26_433_single_wideband.yaml",
        air_profile_path=air_prof,
        protocol_schema_path=sch,
        role=ReceiverRole.BOTH,
        rx_team="blue",
        jam_level=3,
        sim_vectors=comp.samples,
        sample_rate_hz=4_000_000,
        center_freq_hz=434_420_000,
        max_jam_break_level=2,
        l3_narrowband_on_key_done=True,
    )
    assert res_l3_narrow.branches_decoded == ["info"]
    assert {"0x0A01", "0x0A04", "0x0A05"}.issubset(set(res_l3_narrow.decoded_cmd_counts))

    # Dual-board roles
    res_info_only = run_receiver_offline(
        source_type="rf_sim",
        rf_profile_path=configs_dir() / "rf_profiles" / "rm26_433_single_wideband.yaml",
        air_profile_path=air_prof,
        protocol_schema_path=sch,
        role=ReceiverRole.INFO_ONLY,
        rx_team="blue",
        jam_level=1,
        sim_vectors=comp.samples,
        sample_rate_hz=4_000_000,
        center_freq_hz=434_420_000,
    )
    assert res_info_only.branches_decoded == ["info"]
    assert "0x0A01" in res_info_only.decoded_cmd_counts

    res_jam_fsm = run_receiver_offline(
        source_type="rf_sim",
        rf_profile_path=configs_dir() / "rf_profiles" / "rm26_433_single_wideband.yaml",
        air_profile_path=air_prof,
        protocol_schema_path=sch,
        role=ReceiverRole.JAM_FSM,
        rx_team="blue",
        jam_level=1,
        sim_vectors=comp.samples,
        sample_rate_hz=4_000_000,
        center_freq_hz=434_420_000,
    )
    assert res_jam_fsm.branches_decoded == ["jam_l1"]
    assert "Rm27Ok" in res_jam_fsm.decoded_keys


def test_yaml_only_freq_and_access_code_swap_drill(tmp_path: Path) -> None:
    """Mandatory Gate M2 exit criterion: swap freqs, ACs, and bit order using YAML ONLY."""
    rf_data = yaml.safe_load((configs_dir() / "rf_profiles" / "rm26_433_single_wideband.yaml").read_text(encoding="utf-8"))
    rf_data["profile_id"] = "rm27_drill_swap"
    rf_data["teams"]["blue"]["info"]["center_freq_hz"] = 435_300_000
    rf_data["teams"]["blue"]["jam_l1"]["center_freq_hz"] = 436_700_000
    rf_yaml = tmp_path / "rf_swap.yaml"
    rf_yaml.write_text(yaml.safe_dump(rf_data), encoding="utf-8")

    air_data = yaml.safe_load((configs_dir() / "air_profiles" / "rm26_gfsk_v1_5.yaml").read_text(encoding="utf-8"))
    air_data["profile_id"] = "rm27_drill_air"
    air_data["framing"]["bit_order"] = "lsb_first"
    air_data["framing"]["access_codes"] = {
        "info": "AABBCCDDEEFF0011",
        "jam": "1122334455667788",
    }
    air_yaml = tmp_path / "air_swap.yaml"
    air_yaml.write_text(yaml.safe_dump(air_data), encoding="utf-8")

    sch_yaml = configs_dir() / "protocol_schemas" / "rm27_v1_0_0.yaml"

    info_art = synthesize_info_burst(
        [
            (0x0A04, {"remaining_gold": 555, "total_gold": 1500}),
            (0x0A05, {"sentry_posture": 6, "heavy_state": 2, "enemy_fortify_radius_mm": 350}),
        ],
        air_profile_path=air_yaml,
        schema_path=sch_yaml,
        center_freq_hz=435_300_000,
        repeat_bursts=3,
    )
    jam_art = synthesize_jam_key(
        "SwAp27",
        air_profile_path=air_yaml,
        schema_path=sch_yaml,
        center_freq_hz=436_700_000,
        repeat_frames=8,
    )
    comp = synthesize_composite_wideband(
        info_art,
        jam_art,
        sample_rate_hz=4_000_000,
        center_freq_hz=436_000_000,
        info_offset_hz=-700_000.0,
        jam_offset_hz=+700_000.0,
        jsr_db=8.0,
        snr_db=30.0,
    )
    iq_file = tmp_path / "rm27_swap.c64"
    comp.samples.tofile(iq_file)

    summary = run_receiver_offline(
        source_type="file_replay",
        rf_profile_path=rf_yaml,
        air_profile_path=air_yaml,
        protocol_schema_path=sch_yaml,
        role=ReceiverRole.BOTH,
        rx_team="blue",
        jam_level=1,
        file_path=iq_file,
        sample_rate_hz=4_000_000,
        center_freq_hz=436_000_000,
        max_samples=comp.samples.size,
    )
    assert "SwAp27" in summary.decoded_keys
    assert {"0x0A04", "0x0A05"}.issubset(set(summary.decoded_cmd_counts))
