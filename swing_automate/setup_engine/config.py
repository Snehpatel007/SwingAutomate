"""Configurable numerical hypotheses for Milestone 4 Setup Detection Engine.

Centralizes all numerical thresholds for VCP, Pole & Flag, IPO Base, Flat Base / Tight Shelf,
and lifecycle state machine rules. Every parameter has an explicit unit, default baseline,
and documented sensitivity testing range for Milestone 7 quantitative tuning.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SetupEngineConfig:
    """Numerical parameters and hypothesis baselines for setup pattern detection."""

    # ---------------------------------------------------------
    # 1. Volatility Contraction Pattern (VCP) Parameters
    # ---------------------------------------------------------
    vcp_min_contractions: int = 2  # Minimum distinct swing waves (unit: count, range: [2, 3])
    vcp_max_contractions: int = 4  # Maximum contractions permitted (unit: count, range: [3, 5])
    vcp_contraction_ratio_max: float = 0.70  # Successive wave depth ratio D(k)/D(k-1) (unit: ratio, range: [0.55, 0.80])
    vcp_initial_depth_min: float = 12.0  # Minimum depth for T1 contraction (unit: %, range: [10.0, 15.0])
    vcp_initial_depth_max: float = 35.0  # Maximum depth for T1 without deep allowance (unit: %, range: [30.0, 40.0])
    vcp_deep_allowance_depth_max: float = 45.0  # Maximum depth for T1 with M3 deep allowance (unit: %, range: [40.0, 45.0])
    vcp_terminal_depth_max: float = 8.0  # Maximum depth of final coiling wave T_final (unit: %, range: [5.0, 10.0])
    vcp_terminal_depth_exemplary: float = 5.0  # Depth threshold for exemplary tight coil (unit: %, range: [3.0, 6.0])
    vcp_terminal_vdry_max: float = 0.80  # Terminal SMA5(vol) / SMA20(vol) ratio (unit: ratio, range: [0.65, 0.85])
    vcp_terminal_vdry_exemplary: float = 0.65  # Terminal V_dry for exemplary rating (unit: ratio, range: [0.50, 0.70])
    vcp_upper_base_location_ratio: float = 0.85  # Low(L_final) >= High_base * ratio (unit: ratio, range: [0.80, 0.90])
    vcp_cheat_pivot_proximity_max: float = 10.0  # High(H_final) >= High_base * (1 - pct/100) (unit: %, range: [7.0, 15.0])

    # ---------------------------------------------------------
    # 2. Pole & Flag (Bull Flag / High & Tight Flag) Parameters
    # ---------------------------------------------------------
    pole_min_advance_pct: float = 30.0  # Minimum impulse advance for standard bull flag (unit: %, range: [25.0, 40.0])
    high_tight_flag_pole_pct: float = 50.0  # Minimum impulse advance for High & Tight Flag (unit: %, range: [45.0, 65.0])
    pole_min_duration: int = 10  # Minimum sessions required for impulse pole (unit: sessions, range: [8, 15])
    pole_max_duration: int = 40  # Maximum sessions permitted for impulse pole (unit: sessions, range: [25, 50])
    pole_volume_spike_mult: float = 2.00  # Multiplier over 20d SMA volume on surge days (unit: mult, range: [1.75, 2.50])
    pole_min_spike_days: int = 2  # Minimum high-volume accumulation days in pole (unit: count, range: [1, 3])
    pole_spike_close_pos: float = 0.50  # Range position (C-L)/(H-L) required on pole surge days (unit: ratio, range: [0.40, 0.65])
    flag_duration_min: int = 5  # Minimum consolidation sessions for flag (unit: sessions, range: [4, 8])
    flag_duration_max: int = 25  # Maximum consolidation sessions for flag (unit: sessions, range: [20, 30])
    flag_depth_min: float = 4.0  # Minimum consolidation depth for flag pause (unit: %, range: [3.0, 5.0])
    flag_depth_max: float = 18.0  # Maximum depth before flag reclassifies to base (unit: %, range: [12.0, 20.0])
    tight_flag_depth_max: float = 12.0  # Maximum depth for tight / high & tight flag (unit: %, range: [8.0, 14.0])
    flag_min_slope: float = -0.60  # Maximum downward normalized slope (%/day, range: [-0.80, -0.40])
    flag_max_slope: float = 0.10  # Ceiling normalized slope to prevent wedging (%/day, range: [0.0, 0.20])
    flag_to_pole_volume_ratio: float = 0.70  # Mean flag volume / Mean pole volume ratio (unit: ratio, range: [0.60, 0.80])

    # ---------------------------------------------------------
    # 3. Specialized IPO Base Parameters
    # ---------------------------------------------------------
    ipo_listing_min_days: int = 15  # Minimum trading days required before base evaluation (unit: sessions, range: [10, 20])
    ipo_listing_max_days: int = 150  # Cutoff after which equity is treated as mature (unit: sessions, range: [120, 200])
    ipo_base_duration_min: int = 10  # Minimum duration for young IPO base (unit: sessions, range: [8, 15])
    ipo_base_duration_max: int = 50  # Maximum duration for young IPO base (unit: sessions, range: [40, 65])
    ipo_base_depth_min: float = 8.0  # Minimum depth for IPO consolidation (unit: %, range: [5.0, 10.0])
    ipo_base_depth_max: float = 35.0  # Maximum depth tolerated for IPO base (unit: %, range: [25.0, 40.0])
    ipo_broken_threshold_ratio: float = 0.85  # Low_base >= ratio * Low_listing_day (unit: ratio, range: [0.80, 0.90])
    ipo_min_accumulation_days: int = 2  # Days with Vol >= 1.5x BaselineVolume and upper close (unit: count, range: [1, 3])
    ipo_accumulation_vol_mult: float = 1.50  # Volume multiplier for IPO accumulation days (unit: mult, range: [1.30, 2.00])
    ipo_accumulation_close_pos: float = 0.60  # Range position (C-L)/(H-L) for accum day (unit: ratio, range: [0.50, 0.70])

    # ---------------------------------------------------------
    # 4. Flat Base / Tight Shelf & Micro-Handle Parameters
    # ---------------------------------------------------------
    shelf_prior_advance_min: float = 20.0  # Minimum prior runup before flat shelf (unit: %, range: [15.0, 25.0])
    shelf_min_duration: int = 15  # Minimum duration for independent flat shelf (unit: sessions, range: [10, 20])
    shelf_depth_min: float = 3.0  # Minimum depth for independent base (<3% internal handle) (unit: %, range: [2.0, 4.0])
    shelf_depth_max: float = 15.0  # Maximum depth for flat shelf consolidation (unit: %, range: [10.0, 18.0])
    ultra_tight_shelf_depth_max: float = 8.0  # Maximum depth for ultra-tight variant (unit: %, range: [5.0, 10.0])
    shelf_coiling_window: int = 8  # Bars in upper half for shelf coiling verification (unit: sessions, range: [5, 12])
    shelf_coiling_floor_ratio: float = 0.92  # Low_t >= High_shelf * ratio in coiling window (unit: ratio, range: [0.88, 0.95])
    micro_handle_max_depth: float = 8.0  # Maximum depth for internal micro-handle (unit: %, range: [5.0, 10.0])
    micro_handle_min_bars: int = 5  # Minimum bars for internal micro-handle (unit: sessions, range: [3, 8])
    micro_handle_location_ratio: float = 0.85  # Low >= ratio * High_base for micro-handle component (unit: ratio, range: [0.80, 0.90])

    # ---------------------------------------------------------
    # 5. Lifecycle, Breakout & Failure Parameters
    # ---------------------------------------------------------
    near_trigger_proximity_pct: float = 3.0  # Distance to pivot for NEAR_TRIGGER (unit: %, range: [2.0, 4.5])
    near_trigger_pullback_pct: float = 5.0  # Dip from pivot triggering return to FORMING (unit: %, range: [4.0, 7.0])
    breakout_volume_mult: float = 1.50  # Multiplier over baseline volume for confirmation (unit: mult, range: [1.30, 2.00])
    breakout_close_range_pos: float = 0.50  # Minimum range position for breakout bar (unit: ratio, range: [0.40, 0.65])
    support_breakdown_buffer_pct: float = 2.0  # Close < Low_base * (1 - buffer) fails setup (unit: %, range: [1.0, 3.0])
    post_breakout_stop_pct: float = 7.0  # Close < Pivot * (1 - stop) within window fails setup (unit: %, range: [5.0, 8.0])
    post_breakout_window: int = 10  # Evaluation window for rapid post-breakout collapse (unit: sessions, range: [8, 15])
    scanner_stale_window: int = 10  # Sessions after which unconfirmed scanner hit is stale (unit: sessions, range: [8, 15])
    rs_slope_rising_threshold: float = 0.20  # Normalized RS slope (%/week) for exemplary tier (unit: %/week, range: [0.10, 0.30])
    intraday_min_elapsed_minutes: int = 15  # Minimum elapsed tradable minutes before volume projection (unit: minutes, range: [10, 30])
    intraday_stale_quote_seconds: int = 300  # Maximum tick age before volume projection is suppressed (unit: seconds, range: [120, 600])

