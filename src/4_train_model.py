# -*- coding: utf-8 -*-
"""
4_train_model.py
RandomForestClassifier 로 neutral / risk_posture / repetitive 3클래스 분류.

[입력 파일]
  features_table.csv

[출력 파일]
  wrist_model.pkl          최종 모델 (전체 데이터로 재학습)
  wrist_scaler.pkl         특징 스케일러
  confusion_matrix.png     3×3 confusion matrix
  accuracy_by_fold.png     Fold별 정확도 꺾은선
  feature_importance.png   feature importance
  fold_results.csv         숫자 결과 원본
  classification_report.txt

[프로토콜 §11]
  RandomForestClassifier 사용.
  구조: 21개 특징 -> RandomForest -> 3클래스 예측.

[프로토콜 §12]
  GroupKFold (participant_id 없으면 source_file 기준) 로 분리.
  같은 원본 파일에서 만들어진 모든 윈도우는 같은 Fold 에만 포함.

  출력 요구 8가지:
    1) 전체 윈도우 개수
    2) 클래스별 윈도우 개수
    3) 제외된 윈도우 개수와 제외 사유 (3_create_window_features 단계에서 출력됨)
    4) Fold별 정확도
    5) 평균 정확도와 표준편차
    6) 3×3 confusion matrix
    7) 클래스별 precision / recall / F1
    8) feature importance
"""

import os

import numpy as np
import pandas as pd
import joblib

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import seaborn as sns

from sklearn.ensemble import RandomForestClassifier
from sklearn.preprocessing import StandardScaler
from sklearn.model_selection import GroupKFold
from sklearn.metrics import (
    accuracy_score, classification_report, confusion_matrix,
    precision_recall_fscore_support,
)

import config


# 프로토콜 §11: RandomForest 사용.
RF_PARAMS = {
    "n_estimators": 300,
    "max_depth": 10,
    "min_samples_split": 10,
    "min_samples_leaf": 5,
    "max_features": "sqrt",
    "bootstrap": True,
    "class_weight": "balanced",
    "random_state": 42,
    "n_jobs": -1,
}


def pick_n_splits(groups):
    n_groups = groups.nunique()
    return max(2, min(5, n_groups))


def save_confusion(y_true, y_pred, labels, path):
    cm = confusion_matrix(y_true, y_pred, labels=labels)
    plt.figure(figsize=(6.5, 5.2))
    sns.heatmap(cm, annot=True, fmt="d", cmap="Blues",
                xticklabels=labels, yticklabels=labels,
                cbar_kws={"label": "count"})
    plt.title("Confusion Matrix", fontsize=13, fontweight="bold")
    plt.xlabel("Predicted")
    plt.ylabel("True")
    plt.tight_layout()
    plt.savefig(path, dpi=200)
    plt.close()


def save_fold_accuracy(fold_accs, path):
    plt.figure(figsize=(9, 5.2))
    xs = range(1, len(fold_accs) + 1)
    ys = [a * 100 for a in fold_accs]
    plt.plot(xs, ys, marker="o", linewidth=2, markersize=10, color="#4C72B0")
    for x, y in zip(xs, ys):
        plt.text(x, y + 1.2, f"{y:.1f}%", ha="center",
                 fontsize=11, fontweight="bold")
    plt.title(f"Accuracy by Fold  |  mean={np.mean(ys):.2f}% "
              f"±{np.std(ys):.2f}", fontsize=13, fontweight="bold")
    plt.axhline(np.mean(ys), color="gray", linestyle="--", linewidth=0.8)
    plt.xlabel("Fold")
    plt.ylabel("Accuracy (%)")
    plt.xticks(list(xs))
    plt.ylim(0, 112)
    plt.grid(alpha=0.3)
    plt.tight_layout()
    plt.savefig(path, dpi=200)
    plt.close()


def save_feature_importance(model, feature_names, path):
    imp = pd.Series(model.feature_importances_, index=feature_names)
    imp = imp.sort_values(ascending=True)
    plt.figure(figsize=(9, 8))
    sns.barplot(x=imp.values, y=imp.index, color="#4C72B0")
    plt.title("Feature Importance", fontsize=13, fontweight="bold")
    plt.xlabel("importance")
    plt.tight_layout()
    plt.savefig(path, dpi=200)
    plt.close()


def main():
    if not os.path.exists(config.FEATURES_FILE):
        print(f"❌ '{config.FEATURES_FILE}' 없음. 먼저 3_create_window_features.py 를 실행하세요.")
        return

    df = pd.read_csv(config.FEATURES_FILE)

    # 안전장치: target_label 이 3클래스 안에 있는지 확인
    df = df[df["target_label"].isin(config.TARGET_CLASSES)].copy()

    if len(df) == 0:
        print("❌ 학습에 사용할 데이터가 없습니다.")
        return

    X = df[config.FEATURE_COLS]
    y = df["target_label"]

    # 프로토콜 §12 : participant_id 우선, 없으면 source_file
    if "participant_id" in df.columns:
        groups = df["participant_id"]
        group_col = "participant_id"
    else:
        groups = df["source_file"]
        group_col = "source_file"

    print("=" * 66)
    print("📋 프로토콜 §12 §11 학습·검증 설정")
    print("=" * 66)
    print(f"  전체 윈도우 수  : {len(df)}")
    print(f"  특징 수         : {len(config.FEATURE_COLS)}개")
    print(f"  그룹 기준       : {group_col}  (그룹 수={groups.nunique()})")

    print("\n📌 클래스별 윈도우 수")
    for cls in config.TARGET_CLASSES:
        n = int((y == cls).sum())
        print(f"  {cls:14s} : {n}")

    n_splits = pick_n_splits(groups)
    print(f"\n  GroupKFold Fold 수 : {n_splits}\n")

    # ---------------- Fold 별 학습 ----------------
    fold_results = []
    y_true_all = []
    y_pred_all = []

    for fold_idx, (tr, te) in enumerate(
            GroupKFold(n_splits=n_splits).split(X, y, groups), 1):

        X_tr, X_te = X.iloc[tr], X.iloc[te]
        y_tr, y_te = y.iloc[tr], y.iloc[te]

        scaler = StandardScaler()
        X_tr_s = pd.DataFrame(scaler.fit_transform(X_tr),
                              columns=config.FEATURE_COLS,
                              index=X_tr.index)
        X_te_s = pd.DataFrame(scaler.transform(X_te),
                              columns=config.FEATURE_COLS,
                              index=X_te.index)

        model = RandomForestClassifier(**RF_PARAMS)
        model.fit(X_tr_s, y_tr)

        pred = model.predict(X_te_s)
        acc = accuracy_score(y_te, pred)

        fold_results.append(acc)
        y_true_all.extend(list(y_te))
        y_pred_all.extend(list(pred))

        print(f"  Fold {fold_idx}:  n_train={len(tr)}  n_test={len(te)}  "
              f"acc={acc*100:5.1f}%")

    fold_results = np.array(fold_results)
    print("\n" + "-" * 66)
    print(f"📊 평균 정확도 : {fold_results.mean()*100:5.2f}%  "
          f"(±{fold_results.std()*100:.2f})")
    print("-" * 66)

    # ---------------- 리포트 / 지표 / 그림 ----------------
    print("\n📋 프로토콜 §12 요구: classification report")
    print()
    report = classification_report(
        y_true_all, y_pred_all,
        labels=config.TARGET_CLASSES,
        digits=4, zero_division=0)
    print(report)

    with open("classification_report.txt", "w", encoding="utf-8") as f:
        f.write(f"평균 정확도: {fold_results.mean()*100:.2f}% "
                f"(±{fold_results.std()*100:.2f})\n\n")
        f.write("Fold별 정확도:\n")
        for i, a in enumerate(fold_results, 1):
            f.write(f"  Fold {i}: {a*100:.2f}%\n")
        f.write("\n")
        f.write(report)

    save_confusion(y_true_all, y_pred_all,
                   config.TARGET_CLASSES, "confusion_matrix.png")
    save_fold_accuracy(fold_results, "accuracy_by_fold.png")
    print("💾 confusion_matrix.png / accuracy_by_fold.png 저장")

    # classification report 를 CSV 로도 저장
    prec, rec, f1, sup = precision_recall_fscore_support(
        y_true_all, y_pred_all,
        labels=config.TARGET_CLASSES, zero_division=0)
    rows = []
    for cls, p, r, ff, s in zip(config.TARGET_CLASSES, prec, rec, f1, sup):
        rows.append({"class": cls, "precision": p, "recall": r,
                     "f1": ff, "support": int(s)})
    for i, a in enumerate(fold_results, 1):
        rows.append({"class": f"fold_{i}", "precision": None, "recall": None,
                     "f1": None, "support": None, "accuracy": float(a)})
    rows.append({"class": "mean_accuracy", "precision": None, "recall": None,
                 "f1": None, "support": None,
                 "accuracy": float(fold_results.mean())})
    rows.append({"class": "std_accuracy", "precision": None, "recall": None,
                 "f1": None, "support": None,
                 "accuracy": float(fold_results.std())})
    pd.DataFrame(rows).to_csv("fold_results.csv", index=False)
    print("💾 fold_results.csv 저장")

    # ---------------- 최종 배포 모델 (전체 데이터 재학습) ----------------
    print("\n🏗  최종 모델 학습 (전체 데이터)")
    final_scaler = StandardScaler()
    X_all_s = pd.DataFrame(final_scaler.fit_transform(X),
                           columns=config.FEATURE_COLS,
                           index=X.index)
    final_model = RandomForestClassifier(**RF_PARAMS)
    final_model.fit(X_all_s, y)

    joblib.dump(final_model, config.MODEL_FILE)
    joblib.dump(final_scaler, config.SCALER_FILE)
    print(f"💾 {config.MODEL_FILE}, {config.SCALER_FILE} 저장")

    save_feature_importance(final_model, config.FEATURE_COLS,
                            "feature_importance.png")
    print("💾 feature_importance.png 저장")

    print("\n" + "=" * 66)
    print("✅ 학습 완료")
    print("=" * 66)


if __name__ == "__main__":
    main()