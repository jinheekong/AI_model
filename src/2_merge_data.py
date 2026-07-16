# -*- coding: utf-8 -*-
"""
2_merge_data.py
raw_data/*.csv 를 하나의 merged_dataset.csv 로 합친다.

[입력 파일]
  raw_data/raw_<scenario>_<session>.csv
  컬럼: timestamp, rel_fe_deg, rel_ud_deg, flex_delta, valid,
        scenario, session, action_label

[출력 파일]
  merged_dataset.csv
  컬럼: 위 컬럼 + target_label, source_file

[처리 규칙 (프로토콜 반영)]
  §3    action_label -> target_label 매핑 (config.ACTION_TO_TARGET)
        transition 은 매핑에 포함하지 않음 -> target_label = None
        (다음 단계 3_create_window_features 에서 통째로 제외됨)
  §7    fe_sweep, ud_sweep 파일은 병합에서 완전히 건너뜀
        (센서 검증 전용, 학습에 안 씀)
  §10-4 valid=0 행은 이 단계에서 제거 (§10-4 아니고 §8-2 실제로는:
        "50개 샘플의 valid 값이 모두 1" 인 윈도우만 생성.
        일단 이 단계에서 valid=0 을 걸러두면 이후가 단순해진다.)
"""

import os
import glob

import pandas as pd

import config


def extract_scenario_from_filename(filename):
    """
    raw_<scenario>_<session>.csv -> <scenario>
    예) raw_hold_random_3.csv -> hold_random
        raw_repeat_random_11.csv -> repeat_random
    """
    base = os.path.basename(filename)
    name = base[:-4] if base.lower().endswith(".csv") else base
    parts = name.split("_")
    if parts and parts[0] == "raw":
        parts = parts[1:]
    if len(parts) >= 2 and parts[-1].isdigit():
        parts = parts[:-1]
    return "_".join(parts)


def main():
    file_list = sorted(glob.glob(os.path.join(config.RAW_DIR, "raw_*.csv")))
    if not file_list:
        print(f"❌ '{config.RAW_DIR}' 폴더에 raw_*.csv 가 없습니다.")
        print("   먼저 collect_data_action_gui.py 로 수집하세요.")
        return

    frames = []
    print("📂 파일 통합 시작...\n")

    skipped_sweep = 0
    total_before = 0
    total_after = 0

    for path in file_list:
        fname = os.path.basename(path)
        scenario_from_name = extract_scenario_from_filename(fname)

        # §7: sweep 파일은 학습에 안 씀
        if scenario_from_name in config.SENSOR_CHECK_ONLY_SCENARIOS:
            print(f"⏭️  건너뜀 (센서 검증용, §7): {fname}")
            skipped_sweep += 1
            continue

        try:
            df = pd.read_csv(path)
        except Exception as e:
            print(f"❌ 읽기 실패 {fname}: {e}")
            continue

        # 필수 컬럼 체크
        need = ["timestamp", "rel_fe_deg", "rel_ud_deg", "flex_delta",
                "valid", "scenario", "session", "action_label"]
        missing = [c for c in need if c not in df.columns]
        if missing:
            print(f"❌ {fname} 필수 컬럼 없음: {missing} (건너뜀)")
            continue

        before = len(df)
        total_before += before

        # valid == 1 만 유지
        df = df[df["valid"] == 1].copy()
        removed_invalid = before - len(df)

        # action_label -> target_label 매핑.
        # transition 또는 알 수 없는 라벨은 NaN (다음 단계에서 제외).
        df["target_label"] = df["action_label"].map(config.ACTION_TO_TARGET)

        df["source_file"] = fname
        frames.append(df)
        total_after += len(df)

        tag = ""
        if removed_invalid:
            tag = f"  (valid=0 {removed_invalid}개 제거)"

        # action_label 분포 요약
        counts = df["action_label"].value_counts().to_dict()
        print(f"✅ {fname}  rows={len(df)}{tag}")
        print(f"     action 분포: {counts}")

    if not frames:
        print("\n❌ 유효한 파일이 없습니다.")
        return

    final_df = pd.concat(frames, ignore_index=True)

    # 컬럼 순서 정리
    ordered_cols = [
        "timestamp", "rel_fe_deg", "rel_ud_deg", "flex_delta", "valid",
        "scenario", "session", "action_label", "target_label", "source_file",
    ]
    final_df = final_df[ordered_cols]

    final_df.to_csv(config.MERGED_FILE, index=False, encoding="utf-8")

    print("\n" + "-" * 60)
    print(f"✅ {config.MERGED_FILE} 생성 완료  | 총 {len(final_df)}행")
    print(f"   (건너뛴 sweep 파일: {skipped_sweep}개, valid=1만 유지)")
    print("\n📌 target_label 분포 (NaN=transition/미매핑, 다음 단계에서 제외)")
    print(final_df["target_label"].value_counts(dropna=False))
    print("\n📌 시나리오 분포")
    print(final_df["scenario"].value_counts())
    print("\n📌 파일 분포")
    print(final_df["source_file"].value_counts())
    print("-" * 60)


if __name__ == "__main__":
    main()