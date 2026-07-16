# -*- coding: utf-8 -*-
"""
config.py
손목 부담도 AI 파이프라인 공용 설정 (프로토콜 반영판)

이 파일은 프로토콜 문서(§1~§15)의 규칙을 코드로 옮긴 단일 설정 소스다.
1~4번 스크립트와 수집 GUI 는 모두 이 파일을 import 해서 같은 규칙을 공유한다.

[프로토콜 반영 요지]
  §1  입력 센서 = rel_fe_deg / rel_ud_deg / flex_delta (3개)
  §2  최종 클래스 3개 = neutral / risk_posture / repetitive
  §3  action_label 11종 (transition 포함)
  §5  hold_random: 0~5초 transition, 5~25초 유지, 25~30초 transition
      -> 시간 상수를 config 로 노출
  §7  fe_sweep, ud_sweep 은 학습에서 제외
  §8  10Hz, 5초 윈도우(50샘플), 이동 2.5초(25샘플)
  §10 특징 총 21개 (통계 15 + 동작 6)
"""

# =====================================================================
# 1. 입력 센서 데이터 (§1)
# =====================================================================
SENSOR_COLS = ["rel_fe_deg", "rel_ud_deg", "flex_delta"]

# 원시 CSV 헤더 (수집 GUI 가 저장하는 형식)
RAW_HEADER = [
    "timestamp",
    "rel_fe_deg",
    "rel_ud_deg",
    "flex_delta",
    "valid",
    "scenario",
    "session",
    "action_label",
]

# =====================================================================
# 2. 샘플링 / 윈도우 (§8)
#   10Hz 로 데이터를 수집하므로 5초 = 50샘플, 이동 2.5초 = 25샘플.
# =====================================================================
SAMPLE_HZ = 10
WINDOW_SEC = 5.0
STEP_SEC = 2.5

WINDOW_SIZE = int(round(SAMPLE_HZ * WINDOW_SEC))   # = 50
STEP_SIZE = int(round(SAMPLE_HZ * STEP_SEC))       # = 25

# =====================================================================
# 3. hold_random 시나리오 시간 구성 (§5)
#   "이 시간 구성은 데이터 수집을 위한 공학적 프로토콜이며,
#    의학적 위험 발생 시간 기준이 아니다" - 프로토콜 원문
#   -> 상수로 노출해서 언제든 조정 가능.
# =====================================================================
HOLD_TRANSITION_IN_SEC = 5.0    # 0~5초 : 목표 자세로 이동 (transition)
HOLD_STABLE_SEC = 20.0          # 5~25초 : 유지 (학습 사용)
HOLD_TRANSITION_OUT_SEC = 5.0   # 25~30초 : 중립 복귀 (transition)
HOLD_SEGMENT_SEC = (
    HOLD_TRANSITION_IN_SEC + HOLD_STABLE_SEC + HOLD_TRANSITION_OUT_SEC
)  # = 30초

# =====================================================================
# 4. repeat_random 시나리오 시간 구성 (§6)
# =====================================================================
REPEAT_TRANSITION_IN_SEC = 3.0   # 반복 시작 전 준비 구간
REPEAT_ACTIVE_SEC = 30.0         # 실제 반복 구간
REPEAT_TRANSITION_OUT_SEC = 2.0  # 반복 종료 후 정지 구간
REPEAT_SEGMENT_SEC = (
    REPEAT_TRANSITION_IN_SEC + REPEAT_ACTIVE_SEC + REPEAT_TRANSITION_OUT_SEC
)

# 반복 왕복 주기 (§4-H,I,J : "약 2~3초")
REPEAT_CYCLE_SEC = 2.5

# =====================================================================
# 5. action_label 종류 (§3)
# =====================================================================
ACTION_LABELS = [
    "neutral_rest",
    "neutral_flexion_hold",
    "neutral_extension_hold",
    "neutral_ulnar_hold",
    "difficult_flexion_hold",
    "difficult_extension_hold",
    "difficult_ulnar_hold",
    "fe_repeat",
    "ud_repeat",
    "mixed_repeat",
    "transition",
]

# =====================================================================
# 6. action_label -> target_label 매핑 (§3)
#   transition 은 학습·평가에서 제외.
# =====================================================================
ACTION_TO_TARGET = {
    "neutral_rest":            "neutral",
    "neutral_flexion_hold":    "neutral",
    "neutral_extension_hold":  "neutral",
    "neutral_ulnar_hold":      "neutral",

    "difficult_flexion_hold":  "risk_posture",
    "difficult_extension_hold":"risk_posture",
    "difficult_ulnar_hold":    "risk_posture",

    "fe_repeat":               "repetitive",
    "ud_repeat":               "repetitive",
    "mixed_repeat":            "repetitive",
}
# transition 은 위 매핑에 포함하지 않음 -> 학습·평가에서 제외됨.

TARGET_CLASSES = ["neutral", "risk_posture", "repetitive"]

# =====================================================================
# 7. 시나리오 목록 (§5, §6, §7)
# =====================================================================
SCENARIOS = ["hold_random", "repeat_random"]

# 학습에 사용하지 않고 센서 검증용으로만 쓰는 시나리오 (§7)
SENSOR_CHECK_ONLY_SCENARIOS = ["fe_sweep", "ud_sweep"]

# hold_random 세션 구성 (§5): 6개 구간 순서
HOLD_RANDOM_SEQUENCE = [
    "neutral_flexion_hold",
    "difficult_flexion_hold",
    "neutral_extension_hold",
    "difficult_extension_hold",
    "neutral_ulnar_hold",
    "difficult_ulnar_hold",
]

# repeat_random 세션 구성 (§6): 3개 반복 구간
REPEAT_RANDOM_SEQUENCE = [
    "fe_repeat",
    "ud_repeat",
    "mixed_repeat",
]

# =====================================================================
# 8. 특징 정의 (§10)
#   총 21개 = 통계 15개 + 동작 6개
# =====================================================================
# 각 센서에서 뽑는 통계 5종
STAT_FUNCS = ["mean", "std", "max", "min", "range"]

# 통계 특징 컬럼 이름을 자동 생성 (rel_fe_mean, rel_fe_std, ...)
def _make_stat_cols():
    cols = []
    for base in ("rel_fe", "rel_ud", "flex"):
        for fn in STAT_FUNCS:
            cols.append(f"{base}_{fn}")
    return cols

STAT_FEATURE_COLS = _make_stat_cols()   # 15개

MOTION_FEATURE_COLS = [
    "fe_velocity_rms",
    "ud_velocity_rms",
    "fe_reversal_count",
    "ud_reversal_count",
    "total_reversal_count",
    "max_velocity_rms",
]  # 6개

FEATURE_COLS = STAT_FEATURE_COLS + MOTION_FEATURE_COLS   # 15 + 6 = 21개

# 방향 전환(reversal) 판정용 데드밴드 (deg)
# 이 값보다 작은 흔들림은 방향 전환으로 세지 않음.
REVERSAL_DEG_EPS = 1.0

# =====================================================================
# 9. 파일/경로 이름
# =====================================================================
RAW_DIR = "raw_data"
MERGED_FILE = "merged_dataset.csv"
FEATURES_FILE = "features_table.csv"

MODEL_FILE = "wrist_model.pkl"
SCALER_FILE = "wrist_scaler.pkl"

# =====================================================================
# 10. 실사용 부담도 누적용 파라미터 (§13)
#   "의학적 근거가 확정되지 않은 유지시간 임계값을 임의로 작성하지 말 것"
#   -> 이름은 남기되 '기본값=None' 으로 두어, 필요할 때만 실사용자가 채우도록 함.
# =====================================================================
HOLD_THRESHOLD_SEC = None          # risk_posture 누적 경고용 (기본 미정)
REPEAT_THRESHOLD_COUNT = None      # repetitive 누적 경고용 (기본 미정)
RECOVERY_NEUTRAL_SEC = None        # 회복 판정용 (기본 미정)