# -*- coding: utf-8 -*-
"""
3_create_window_features.py
merged_dataset.csv 를 5초 윈도우로 잘라 특징 테이블(features_table.csv) 생성.

[입력 파일]
  merged_dataset.csv

[출력 파일]
  features_table.csv
  컬럼: 21개 특징 + source_file + session + scenario + action_label + target_label
         + window_id + start_idx + end_idx

[프로토콜 §8: 윈도우 생성 조건 8가지]
  윈도우는 다음 8가지를 모두 만족할 때만 생성한다.
    1) 샘플 수가 정확히 50개
    2) 50개 샘플의 valid 값이 모두 1
    3) 하나의 source_file 내부 데이터
    4) 하나의 session 내부 데이터
    5) 하나의 action_label 만 포함
    6) transition 샘플이 포함되지 않음
    7) 서로 다른 행동 구간의 경계를 넘지 않음
    8) 서로 다른 원본 CSV 데이터가 섞이지 않음
  (3,4,8 은 groupby(source_file, session) 으로 자연히 만족.
   5,6,7 은 groupby 안에서 다시 action_label 연속 구간별로 슬라이스.)

[프로토콜 §9: 실제 추출 개수를 출력]
"""

import os
from collections import defaultdict

import numpy as np
import pandas as pd

import config
from features import extract_window_features, iter_windows


# ---------------------------------------------------------------------
# action_label 이 연속으로 같은 값인 구간을 잘라내는 헬퍼
#   → 프로토콜 §8-5, §8-7 을 자동으로 만족시킴.
# ---------------------------------------------------------------------
def split_by_action_runs(df):
    """
    df 는 이미 (source_file, session) 로 groupby 되어 timestamp 순 정렬됐다고 가정.
    action_label 이 연속으로 같은 값인 '구간' 단위로 잘라서 (action, sub_df) 튜플을 yield.
    """
    if len(df) == 0:
        return

    df = df.reset_index(drop=True)
    labels = df["action_label"].to_numpy()

    # 연속 구간의 시작 인덱스들
    change_points = np.where(labels[1:] != labels[:-1])[0] + 1
    starts = np.concatenate([[0], change_points])
    ends = np.concatenate([change_points, [len(df)]])

    for s, e in zip(starts, ends):
        yield labels[s], df.iloc[s:e]


def main():
    if not os.path.exists(config.MERGED_FILE):
        print(f"❌ '{config.MERGED_FILE}' 없음. 먼저 2_merge_data.py 를 실행하세요.")
        return

    df = pd.read_csv(config.MERGED_FILE)

    # 필수 컬럼 확인
    need = ["timestamp", "rel_fe_deg", "rel_ud_deg", "flex_delta", "valid",
            "scenario", "session", "action_label", "target_label",
            "source_file"]
    for c in need:
        if c not in df.columns:
            print(f"❌ '{c}' 컬럼이 없습니다.")
            return

    print("=" * 66)
    print("📋 프로토콜 §2 최종 클래스 :", config.TARGET_CLASSES)
    print("📋 프로토콜 §8 윈도우      : WINDOW_SIZE=", config.WINDOW_SIZE,
          " STEP_SIZE=", config.STEP_SIZE,
          " (샘플링 10Hz -> 5초 = 50샘플)")
    print("=" * 66 + "\n")

    # 옛날 결과 파일 정리
    if os.path.exists(config.FEATURES_FILE):
        os.remove(config.FEATURES_FILE)
        print(f"🧹 옛날 특징 파일 삭제: {config.FEATURES_FILE}\n")

    rows = []
    excluded = defaultdict(int)   # 사유별 제외 개수
    accepted_by_action = defaultdict(int)

    print("🔄 윈도우 특징 추출 시작\n")

    for (source_file, session), grp in df.groupby(["source_file", "session"]):
        grp = grp.sort_values("timestamp").reset_index(drop=True)

        win_count_file = 0
        for action, sub in split_by_action_runs(grp):
            # transition 구간은 아예 건너뜀 (§8-6, §3 매핑)
            if action == "transition":
                # 이 구간에서 만들 수 있었을 윈도우 개수도 카운트
                n_would_be = max(0,
                    (len(sub) - config.WINDOW_SIZE) // config.STEP_SIZE + 1
                ) if len(sub) >= config.WINDOW_SIZE else 0
                excluded["transition"] += n_would_be
                continue

            # action_label 이 target_label 매핑에 없으면 학습 제외
            target = config.ACTION_TO_TARGET.get(action)
            if target is None:
                n_would_be = max(0,
                    (len(sub) - config.WINDOW_SIZE) // config.STEP_SIZE + 1
                ) if len(sub) >= config.WINDOW_SIZE else 0
                excluded["unmapped_action"] += n_would_be
                continue

            # 이 구간 안에서 슬라이딩 윈도우
            for start_idx, window in iter_windows(
                    sub, config.WINDOW_SIZE, config.STEP_SIZE):

                # §8-1: 샘플 수 = 정확히 50
                if len(window) != config.WINDOW_SIZE:
                    excluded["wrong_size"] += 1
                    continue

                # §8-2: valid 값이 전부 1
                if not (window["valid"] == 1).all():
                    excluded["valid_zero"] += 1
                    continue

                # §8-5: 하나의 action_label 만 포함
                # (split_by_action_runs 로 이미 한 구간이라 자연히 통과)
                if not (window["action_label"] == action).all():
                    excluded["mixed_action"] += 1
                    continue

                # §8-6: transition 미포함 (action != transition 로 이미 통과)
                if (window["action_label"] == "transition").any():
                    excluded["transition_in_window"] += 1
                    continue

                # 특징 추출
                feat = extract_window_features(window)

                row = dict(feat)
                row["source_file"] = source_file
                row["session"] = int(session)
                row["scenario"] = window["scenario"].iloc[0]
                row["action_label"] = action
                row["target_label"] = target
                row["window_id"] = win_count_file
                row["start_idx"] = int(start_idx)
                row["end_idx"] = int(start_idx + config.WINDOW_SIZE - 1)

                rows.append(row)
                accepted_by_action[action] += 1
                win_count_file += 1

        print(f"  {source_file:40s} session={session}  "
              f"윈도우={win_count_file}개")

    if not rows:
        print("\n❌ 생성된 윈도우가 없습니다. transition/valid 규칙을 확인하세요.")
        return

    out = pd.DataFrame(rows)

    # 컬럼 순서 정리
    ordered = list(config.FEATURE_COLS) + [
        "source_file", "session", "scenario",
        "action_label", "target_label",
        "window_id", "start_idx", "end_idx",
    ]
    out = out[ordered]

    out.to_csv(config.FEATURES_FILE, index=False, encoding="utf-8")

    # ---- 결과 요약 ----
    print("\n" + "=" * 66)
    print(f"✅ {config.FEATURES_FILE} 생성 완료  | 총 {len(out)}행")
    print("=" * 66)

    print("\n📌 target_label 분포 (최종 학습 대상)")
    print(out["target_label"].value_counts())

    print("\n📌 action_label 분포")
    for a, c in sorted(accepted_by_action.items()):
        print(f"  {a:26s} : {c}개")

    print("\n📌 제외된 윈도우")
    total_excluded = sum(excluded.values())
    if total_excluded == 0:
        print("  (없음)")
    else:
        for reason, n in sorted(excluded.items(), key=lambda x: -x[1]):
            print(f"  {reason:22s} : {n}개")

    print("\n📌 프로토콜 §9 초기 목표: 클래스별 160~180개")
    counts = out["target_label"].value_counts().to_dict()
    for cls in config.TARGET_CLASSES:
        n = counts.get(cls, 0)
        icon = "✅" if 160 <= n <= 300 else "⚠️" if n > 0 else "❌"
        print(f"  {icon} {cls:14s} : {n}개")


if __name__ == "__main__":
    main()