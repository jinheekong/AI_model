# -*- coding: utf-8 -*-
"""
features.py
5초 윈도우 -> 21개 특징 추출 (프로토콜 §10)

[출력 특징 21개]
  통계 15개 (센서 3개 × 5종):
    rel_fe_mean, rel_fe_std, rel_fe_max, rel_fe_min, rel_fe_range,
    rel_ud_mean, rel_ud_std, rel_ud_max, rel_ud_min, rel_ud_range,
    flex_mean,   flex_std,   flex_max,   flex_min,   flex_range

  동작 6개:
    fe_velocity_rms
    ud_velocity_rms
    fe_reversal_count
    ud_reversal_count
    total_reversal_count
    max_velocity_rms

[규칙]
  - target_label / action_label / scenario / source_file / session 등은
    입력 특징으로 절대 쓰지 않는다 (§10 마지막 문단).
"""

import numpy as np

import config


# ---------------------------------------------------------------------
# 저수준 헬퍼
# ---------------------------------------------------------------------
def _velocity(values, times):
    """
    각도 시계열의 순간 각속도(deg/s).
    타임스탬프가 이상하면 1/SAMPLE_HZ 로 대체.
    """
    values = np.asarray(values, dtype=float)
    times = np.asarray(times, dtype=float)
    if len(values) < 2:
        return np.array([0.0])

    dv = np.diff(values)
    dt = np.diff(times)

    default_dt = 1.0 / config.SAMPLE_HZ
    dt = np.where((dt <= 0) | ~np.isfinite(dt), default_dt, dt)
    return dv / dt


def _velocity_rms(values, times):
    v = _velocity(values, times)
    return float(np.sqrt(np.mean(v ** 2)))


def _reversal_count(values, deg_eps):
    """
    방향 전환 횟수.
    - 인접 샘플 각도 변화의 '부호'가 뒤집히는 횟수.
    - |변화| < deg_eps 는 정지로 보고 부호 부여 안 함.
    """
    values = np.asarray(values, dtype=float)
    if len(values) < 2:
        return 0

    diffs = np.diff(values)
    signs = np.where(diffs > deg_eps, 1,
             np.where(diffs < -deg_eps, -1, 0))
    signs = signs[signs != 0]
    if len(signs) < 2:
        return 0
    return int(np.sum(signs[:-1] != signs[1:]))


# ---------------------------------------------------------------------
# 통계 5종 (mean, std, max, min, range)
# ---------------------------------------------------------------------
def _stat5(arr):
    a = np.asarray(arr, dtype=float)
    if len(a) == 0:
        return {"mean": 0.0, "std": 0.0, "max": 0.0, "min": 0.0, "range": 0.0}
    return {
        "mean":  float(np.mean(a)),
        "std":   float(np.std(a, ddof=1)) if len(a) > 1 else 0.0,
        "max":   float(np.max(a)),
        "min":   float(np.min(a)),
        "range": float(np.max(a) - np.min(a)),
    }


# ---------------------------------------------------------------------
# 공개: 윈도우 하나 -> 특징 dict (21개)
# ---------------------------------------------------------------------
def extract_window_features(window_df):
    """
    window_df 는 최소한 아래 컬럼을 가진다.
      timestamp, rel_fe_deg, rel_ud_deg, flex_delta

    반환값: config.FEATURE_COLS 순서대로 21개 값을 담은 dict.
    """
    fe = window_df["rel_fe_deg"].to_numpy(dtype=float)
    ud = window_df["rel_ud_deg"].to_numpy(dtype=float)
    flex = window_df["flex_delta"].to_numpy(dtype=float)
    t = window_df["timestamp"].to_numpy(dtype=float)

    feat = {}

    # ---- 15개 통계 특징 ----
    for prefix, arr in (("rel_fe", fe), ("rel_ud", ud), ("flex", flex)):
        s = _stat5(arr)
        for fn in config.STAT_FUNCS:
            feat[f"{prefix}_{fn}"] = s[fn]

    # ---- 6개 동작 특징 ----
    fe_vrms = _velocity_rms(fe, t)
    ud_vrms = _velocity_rms(ud, t)
    fe_rev = _reversal_count(fe, config.REVERSAL_DEG_EPS)
    ud_rev = _reversal_count(ud, config.REVERSAL_DEG_EPS)

    feat["fe_velocity_rms"] = fe_vrms
    feat["ud_velocity_rms"] = ud_vrms
    feat["fe_reversal_count"] = fe_rev
    feat["ud_reversal_count"] = ud_rev
    feat["total_reversal_count"] = fe_rev + ud_rev
    feat["max_velocity_rms"] = max(fe_vrms, ud_vrms)

    return feat


# ---------------------------------------------------------------------
# 공개: 시간순 정렬된 group_df 를 window_size 씩 step_size 간격으로 슬라이스
# ---------------------------------------------------------------------
def iter_windows(group_df, window_size, step_size):
    group_df = group_df.reset_index(drop=True)
    n = len(group_df)
    start = 0
    while start + window_size <= n:
        yield start, group_df.iloc[start:start + window_size]
        start += step_size