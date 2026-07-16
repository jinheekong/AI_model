# -*- coding: utf-8 -*-
"""
collect_data_action_gui.py  (설명서 §5, §6, §7 완전 준수 버전)

기존 GUI에서 고친 것:
  ① 반복 20회 이상 보장 (설명서 §6-4/6-5/6-6)
     - 속도별 cycle 시간에 맞춰 '권장 수집 시간'을 자동 계산
     - 20회 미만이면 시작 전 경고
  ② 속도 선택 추가 (설명서 §6-4: 느린/보통/약간 빠른 모두 수집)
  ③ 강도 선택 추가 (설명서 §5-1/5-2: 약/중/강 모두 수집)

프로토콜(기존 유지):
  GUI -> ESP32 : CAL_START / STOP_COLLECT
  ESP32 -> GUI : START_SIGNAL_READY 이후 CSV 스트리밍
"""

import os
import csv
import sys
import math
import time
import queue
import threading
import subprocess
import importlib
import tkinter as tk
from tkinter import ttk, messagebox

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SRC_DIR = os.path.join(BASE_DIR, "src")

if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
if os.path.isdir(SRC_DIR) and SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import config


CAL_START_CMD = "CAL_START\n"
STOP_COLLECT_CMD = "STOP_COLLECT\n"
READY_SIGNAL = "START_SIGNAL_READY"

# 설명서 §6-4/6-5/6-6: 반복 동작은 20회 이상
MIN_REPEATS = 20

# 속도 배수 (설명서 §6-4: 느린 / 보통 / 약간 빠른)
SPEED_MULT = {
    "느림": 1.6,
    "보통": 1.0,
    "빠름": 0.65,
}

# 강도 (설명서 §5-1/5-2: 약한 / 중간 / 큰)
INTENSITY_TEXT = {
    "약": "약하게 (살짝만)",
    "중": "중간 세기로",
    "강": "크게 (최대 가동범위까지)",
}

# 반복 라벨 (20회 규칙이 적용되는 라벨)
REPEAT_LABELS = {"fe_repeat", "ru_repeat", "mixed_repeat"}


ACTION_PLANS = {
    "neutral_static": {
        "mode": "hold",
        "title": "중립 정지",
        "main": "손목을 자연스럽게 중립에 두고 유지하세요.",
        "sub": "손목을 굽히거나 젖히거나 옆으로 꺾지 마세요.",
        "use_intensity": False,
    },
    "flexion_hold": {
        "mode": "hold",
        "title": "굴곡 자세 유지",
        "main": "손목을 손바닥 쪽으로 굽힌 상태를 유지하세요.",
        "sub": "옆으로 꺾지 말고 같은 자세를 계속 유지하세요.",
        "use_intensity": True,
    },
    "extension_hold": {
        "mode": "hold",
        "title": "신전 자세 유지",
        "main": "손목을 손등 쪽으로 젖힌 상태를 유지하세요.",
        "sub": "옆 방향으로 꺾지 말고 같은 자세를 유지하세요.",
        "use_intensity": True,
    },
    "radial_hold": {
        "mode": "hold",
        "title": "요측 편위 유지",
        "main": "손목을 엄지 방향으로 꺾은 상태를 유지하세요.",
        "sub": "굴곡이나 신전이 섞이지 않게 유지하세요.",
        "use_intensity": True,
    },
    "ulnar_hold": {
        "mode": "hold",
        "title": "척측 편위 유지",
        "main": "손목을 새끼손가락 방향으로 꺾은 상태를 유지하세요.",
        "sub": "굴곡이나 신전이 섞이지 않게 유지하세요.",
        "use_intensity": True,
    },

    # ---- cycle 계열: base_cycle 은 '보통' 속도 기준 ----
    "fe_repeat": {
        "mode": "cycle",
        "title": "굴곡·신전 반복",
        "base_cycle": 5.0,
        "use_intensity": False,
        "phases": [
            (0.00, 0.25, "굴곡! (손바닥 쪽으로)", "확실하게 크게 굽히세요."),
            (0.25, 0.50, "중립으로", "요측·척측이 섞이지 않게."),
            (0.50, 0.75, "신전! (손등 쪽으로)", "확실하게 크게 젖히세요."),
            (0.75, 1.00, "중립으로", "다음 반복 준비."),
        ],
    },
    "ru_repeat": {
        "mode": "cycle",
        "title": "요측·척측 반복",
        "base_cycle": 5.0,
        "use_intensity": False,
        "phases": [
            (0.00, 0.25, "요측! (엄지 방향)", "최대한 크게 꺾으세요. 작게 하면 학습 안 됩니다."),
            (0.25, 0.50, "중립으로", "굴곡·신전이 섞이지 않게."),
            (0.50, 0.75, "척측! (새끼손가락 방향)", "최대한 크게 꺾으세요."),
            (0.75, 1.00, "중립으로", "다음 반복 준비."),
        ],
    },
    "mixed_repeat": {
        "mode": "cycle",
        "title": "복합 반복",
        "base_cycle": 6.0,
        "use_intensity": False,
        "phases": [
            (0.00, 0.25, "굴곡 + 척측!", "손바닥 쪽 + 새끼손가락 방향. 둘 다 크게."),
            (0.25, 0.50, "중립으로", "천천히 돌아옵니다."),
            (0.50, 0.75, "신전 + 요측!", "손등 쪽 + 엄지 방향. 둘 다 크게."),
            (0.75, 1.00, "중립으로", "다음 반복 준비."),
        ],
    },
}


def load_serial_module():
    try:
        return importlib.import_module("serial")
    except ModuleNotFoundError:
        pass
    try:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "--user", "pyserial"])
    except Exception as e:
        raise RuntimeError(f"pyserial 자동 설치 실패\n{sys.executable}\n원인: {e}")
    return importlib.import_module("serial")


class ActionGuideCollector:
    def __init__(self, root):
        self.root = root
        self.root.title("CSV 수집용 행동 지시 GUI (설명서 준수)")
        self.root.geometry("980x700")
        self.root.resizable(False, False)

        self.ui_queue = queue.Queue()
        self.stop_event = threading.Event()
        self.worker = None
        self.running = False
        self.serial_obj = None

        self._build_ui()
        self._poll_queue()
        self._on_setting_change()

    # ---------- 계산 헬퍼 ----------
    def _cycle_sec(self, label, speed):
        plan = ACTION_PLANS[label]
        if plan["mode"] != "cycle":
            return None
        return plan["base_cycle"] * SPEED_MULT[speed]

    def _recommended_duration(self, label, speed):
        """반복 라벨이면 20회를 채우는 시간, 아니면 60초."""
        cyc = self._cycle_sec(label, speed)
        if cyc is None:
            return 60
        if label in REPEAT_LABELS:
            # +1초 여유: 내림(int) 때문에 19회가 되는 것을 방지
            return int(math.ceil(MIN_REPEATS * cyc)) + 1
        return 60

    def _build_ui(self):
        setting = ttk.LabelFrame(self.root, text="수집 설정", padding=12)
        setting.pack(fill="x", padx=12, pady=10)

        ttk.Label(setting, text="PORT").grid(row=0, column=0, sticky="w")
        self.port_var = tk.StringVar(value="COM4")
        ttk.Entry(setting, textvariable=self.port_var, width=10).grid(row=0, column=1, padx=4)

        ttk.Label(setting, text="BAUD").grid(row=0, column=2, sticky="w")
        self.baud_var = tk.StringVar(value="115200")
        ttk.Entry(setting, textvariable=self.baud_var, width=9).grid(row=0, column=3, padx=4)

        ttk.Label(setting, text="LABEL").grid(row=0, column=4, sticky="w")
        self.label_var = tk.StringVar(value="neutral_static")
        self.label_box = ttk.Combobox(setting, textvariable=self.label_var,
                                      values=config.ALL_COLLECT_LABELS,
                                      width=18, state="readonly")
        self.label_box.grid(row=0, column=5, padx=4)
        self.label_box.bind("<<ComboboxSelected>>", lambda e: self._on_setting_change())

        ttk.Label(setting, text="SESSION").grid(row=0, column=6, sticky="w")
        self.session_var = tk.StringVar(value="1")
        ttk.Entry(setting, textvariable=self.session_var, width=6).grid(row=0, column=7, padx=4)

        # ---- 속도 (설명서 §6-4) ----
        ttk.Label(setting, text="속도").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.speed_var = tk.StringVar(value="보통")
        self.speed_box = ttk.Combobox(setting, textvariable=self.speed_var,
                                      values=list(SPEED_MULT.keys()),
                                      width=8, state="readonly")
        self.speed_box.grid(row=1, column=1, padx=4, pady=(8, 0))
        self.speed_box.bind("<<ComboboxSelected>>", lambda e: self._on_setting_change())

        # ---- 강도 (설명서 §5-1/5-2) ----
        ttk.Label(setting, text="강도").grid(row=1, column=2, sticky="w", pady=(8, 0))
        self.intensity_var = tk.StringVar(value="중")
        self.intensity_box = ttk.Combobox(setting, textvariable=self.intensity_var,
                                          values=list(INTENSITY_TEXT.keys()),
                                          width=6, state="readonly")
        self.intensity_box.grid(row=1, column=3, padx=4, pady=(8, 0))
        self.intensity_box.bind("<<ComboboxSelected>>", lambda e: self._on_setting_change())

        ttk.Label(setting, text="SEC").grid(row=1, column=4, sticky="w", pady=(8, 0))
        self.duration_var = tk.StringVar(value="60")
        ttk.Entry(setting, textvariable=self.duration_var, width=7).grid(
            row=1, column=5, sticky="w", padx=4, pady=(8, 0))

        ttk.Button(setting, text="권장 시간 적용",
                   command=self._apply_recommended).grid(row=1, column=6, columnspan=2,
                                                         padx=4, pady=(8, 0))

        # 반복 횟수 안내
        self.rep_info_var = tk.StringVar(value="")
        tk.Label(setting, textvariable=self.rep_info_var,
                 font=("맑은 고딕", 11, "bold")).grid(
            row=2, column=0, columnspan=8, sticky="w", pady=(8, 0))

        buttons = ttk.Frame(self.root, padding=(12, 0, 12, 8))
        buttons.pack(fill="x")
        self.start_btn = ttk.Button(buttons, text="수집 시작", command=self.start)
        self.start_btn.pack(side="left", padx=4)
        self.stop_btn = ttk.Button(buttons, text="중지", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=4)
        self.status_var = tk.StringVar(value="대기 중")
        ttk.Label(buttons, textvariable=self.status_var).pack(side="left", padx=20)

        guide = ttk.LabelFrame(self.root, text="행동 지시", padding=16)
        guide.pack(fill="both", expand=True, padx=12, pady=8)

        self.title_var = tk.StringVar(value="")
        tk.Label(guide, textvariable=self.title_var,
                 font=("맑은 고딕", 20, "bold"), fg="#111827").pack(pady=(2, 10))

        self.main_var = tk.StringVar(value="")
        tk.Label(guide, textvariable=self.main_var, font=("맑은 고딕", 34, "bold"),
                 fg="#b91c1c", wraplength=900, justify="center").pack(pady=(8, 14))

        self.sub_var = tk.StringVar(value="")
        tk.Label(guide, textvariable=self.sub_var, font=("맑은 고딕", 17),
                 fg="#374151", wraplength=900, justify="center").pack(pady=(0, 14))

        self.repeat_var = tk.StringVar(value="")
        tk.Label(guide, textvariable=self.repeat_var,
                 font=("맑은 고딕", 22, "bold"), fg="#111827").pack(pady=(2, 10))

        self.time_var = tk.StringVar(value="시간: 0 / 60초")
        tk.Label(guide, textvariable=self.time_var,
                 font=("맑은 고딕", 15), fg="#111827").pack(pady=(0, 6))

        self.progress = ttk.Progressbar(guide, orient="horizontal",
                                        length=820, mode="determinate")
        self.progress.pack(pady=(4, 8))

        bottom = ttk.LabelFrame(self.root, text="저장 상태", padding=10)
        bottom.pack(fill="x", padx=12, pady=8)
        self.output_var = tk.StringVar(value="저장 파일: -")
        ttk.Label(bottom, textvariable=self.output_var).pack(anchor="w")
        self.save_state_var = tk.StringVar(value="저장 상태: 대기")
        ttk.Label(bottom, textvariable=self.save_state_var).pack(anchor="w", pady=(4, 0))

    def _get_duration_safe(self):
        try:
            return max(1, int(self.duration_var.get()))
        except ValueError:
            return 60

    def _apply_recommended(self):
        rec = self._recommended_duration(self.label_var.get(), self.speed_var.get())
        self.duration_var.set(str(rec))
        self._on_setting_change()

    def _on_setting_change(self):
        """라벨/속도/강도가 바뀔 때 미리보기 + 반복횟수 검사."""
        label = self.label_var.get()
        plan = ACTION_PLANS[label]
        speed = self.speed_var.get()
        duration = self._get_duration_safe()

        # 강도 콤보는 hold 계열에서만 활성화
        self.intensity_box.config(state="readonly" if plan["use_intensity"] else "disabled")
        # 속도 콤보는 cycle 계열에서만 활성화
        self.speed_box.config(state="readonly" if plan["mode"] == "cycle" else "disabled")

        self.title_var.set(f"{label} | {plan['title']}")

        if plan["mode"] == "hold":
            self.main_var.set(plan["main"])
            self.sub_var.set(plan["sub"])
            self.repeat_var.set("자세 유지 (반복 없음)")
            if plan["use_intensity"]:
                self.rep_info_var.set(
                    f"✅ 강도: {INTENSITY_TEXT[self.intensity_var.get()]}  "
                    f"| 설명서 §5: 약/중/강을 세션을 나눠 모두 수집하세요."
                )
            else:
                self.rep_info_var.set("✅ 중립 정지. 30초 이상 권장.")
        else:
            cyc = self._cycle_sec(label, speed)
            reps = int(duration // cyc)
            self.main_var.set("수집 시작 후 단계별 지시가 표시됩니다.")
            self.sub_var.set("화면 지시에 맞춰 움직이면 됩니다.")
            self.repeat_var.set(f"예정 반복: {reps}회 (1회 = {cyc:.1f}초)")

            if label in REPEAT_LABELS and reps < MIN_REPEATS:
                need = self._recommended_duration(label, speed)
                self.rep_info_var.set(
                    f"❌ 반복 {reps}회 — 설명서는 20회 이상 요구! "
                    f"SEC를 {need}초로 올리세요. ('권장 시간 적용' 버튼)"
                )
            else:
                self.rep_info_var.set(f"✅ 반복 {reps}회 (설명서 기준 20회 충족)")

        self.time_var.set(f"시간: 0 / {duration}초")
        self.progress["value"] = 0

    # ---------- 수집 제어 ----------
    def start(self):
        if self.running:
            return

        label = self.label_var.get()
        speed = self.speed_var.get()
        plan = ACTION_PLANS[label]

        try:
            baud = int(self.baud_var.get())
            session = int(self.session_var.get())
            duration = int(self.duration_var.get())
        except ValueError:
            messagebox.showerror("오류", "BAUD, SESSION, SEC는 숫자여야 합니다.")
            return

        port = self.port_var.get().strip()
        if not port:
            messagebox.showerror("오류", "PORT를 입력하세요.")
            return

        # ---- 설명서 §6: 반복 20회 미만이면 경고 ----
        if label in REPEAT_LABELS:
            cyc = self._cycle_sec(label, speed)
            reps = int(duration // cyc)
            if reps < MIN_REPEATS:
                need = self._recommended_duration(label, speed)
                go = messagebox.askyesno(
                    "반복 횟수 부족",
                    f"현재 설정이면 {reps}회만 반복합니다.\n"
                    f"설명서 §6은 20회 이상을 요구합니다.\n\n"
                    f"권장 수집 시간: {need}초\n\n"
                    f"그래도 이대로 진행할까요?",
                )
                if not go:
                    return

        output_file = os.path.join(config.RAW_DIR, f"raw_{label}_{session}.csv")

        if os.path.exists(output_file):
            if not messagebox.askyesno(
                "기존 세션 파일 존재",
                f"이미 존재합니다:\n{output_file}\n\n덮어쓰시겠습니까?",
            ):
                self.status_var.set("수집 취소됨")
                return

        self.running = True
        self.stop_event.clear()
        self.start_btn.config(state="disabled")
        self.stop_btn.config(state="normal")

        self.worker = threading.Thread(
            target=self._worker,
            args=(port, baud, label, session, duration, output_file,
                  speed, self.intensity_var.get()),
            daemon=True,
        )
        self.worker.start()

    def stop(self):
        self.stop_event.set()
        self.status_var.set("중지 요청됨")
        self._send_stop_collect()

    def _send_stop_collect(self):
        try:
            if self.serial_obj:
                self.serial_obj.write(STOP_COLLECT_CMD.encode("utf-8"))
                self.serial_obj.flush()
        except Exception:
            pass

    def _close_serial(self):
        try:
            if self.serial_obj:
                self.serial_obj.close()
        except Exception:
            pass
        self.serial_obj = None

    # ---------- 백그라운드 ----------
    def _worker(self, port, baud, label, session, duration, output_file,
                speed, intensity):
        os.makedirs(config.RAW_DIR, exist_ok=True)
        self.ui_queue.put(("output", output_file))

        try:
            serial_mod = load_serial_module()
        except Exception as e:
            self.ui_queue.put(("error", str(e)))
            return

        self.ui_queue.put(("status", "시리얼 연결 중"))
        try:
            ser = serial_mod.Serial(port, baud, timeout=0.05)
            self.serial_obj = ser
            time.sleep(1.5)
        except Exception as e:
            self.ui_queue.put(("error", f"시리얼 연결 실패:\n{e}\n\nSerial Monitor를 닫으세요."))
            return

        # CAL_START
        self.ui_queue.put(("status", "CAL_START 전송"))
        self.ui_queue.put(("guide", "중립 자세를 유지하세요.",
                           "캘리브레이션 중입니다. 움직이지 마세요.", "캘리브레이션"))
        try:
            ser.reset_input_buffer()
            ser.write(CAL_START_CMD.encode("utf-8"))
            ser.flush()
        except Exception as e:
            self._close_serial()
            self.ui_queue.put(("error", f"CAL_START 전송 실패:\n{e}"))
            return

        # READY 대기
        ready = False
        t0 = time.time()
        try:
            while not self.stop_event.is_set():
                if time.time() - t0 > 30.0:
                    self._send_stop_collect()
                    self._close_serial()
                    self.ui_queue.put(("error", "START_SIGNAL_READY 수신 실패 (30초 초과)"))
                    return
                line = ser.readline().decode("utf-8", errors="ignore").strip()
                if not line:
                    continue
                if "CAL FAIL" in line or "ERROR" in line:
                    self._send_stop_collect()
                    self._close_serial()
                    self.ui_queue.put(("error", f"기기 오류:\n{line}"))
                    return
                if READY_SIGNAL in line:
                    ready = True
                    break
        except Exception as e:
            self._send_stop_collect()
            self._close_serial()
            self.ui_queue.put(("error", f"시리얼 읽기 실패:\n{e}"))
            return

        if self.stop_event.is_set() or not ready:
            self._send_stop_collect()
            self._close_serial()
            self.ui_queue.put(("stopped", "중지됨"))
            return

        # 카운트다운
        for i in range(3, 0, -1):
            if self.stop_event.is_set():
                self._send_stop_collect()
                self._close_serial()
                self.ui_queue.put(("stopped", "사용자 중지"))
                return
            self.ui_queue.put(("guide", str(i), "자세를 준비하세요.", "카운트다운"))
            time.sleep(1)

        self.ui_queue.put(("status", "수집 중"))
        ser.reset_input_buffer()

        saved = 0
        dropped = 0
        start_time = time.time()

        try:
            with open(output_file, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(config.RAW_HEADER)

                while not self.stop_event.is_set():
                    elapsed = time.time() - start_time
                    if elapsed >= duration:
                        break

                    action = self._get_action(label, elapsed, duration, speed, intensity)
                    self.ui_queue.put(("guide", action["main"], action["sub"], action["repeat"]))
                    self.ui_queue.put(("time", elapsed, duration))

                    line = ser.readline().decode("utf-8", errors="ignore").strip()
                    if not line or "," not in line:
                        continue

                    parts = line.split(",")
                    if len(parts) != 5:
                        continue

                    try:
                        ts = float(parts[0])
                        fe = float(parts[1])
                        ru = float(parts[2])
                        flex = float(parts[3])
                        valid = int(float(parts[4]))
                    except ValueError:
                        continue

                    writer.writerow([ts, fe, ru, flex, valid])
                    saved += 1
                    if valid == 0:
                        dropped += 1
                    self.ui_queue.put(("save_state", saved, dropped))
        except Exception as e:
            self._send_stop_collect()
            self._close_serial()
            self.ui_queue.put(("error", f"CSV 저장 중 오류:\n{e}"))
            return

        self._send_stop_collect()
        time.sleep(0.1)
        self._close_serial()

        # valid=0 비율 경고 (설명서 §10-4)
        ratio = (dropped / saved * 100) if saved else 0.0
        msg = f"완료 | 저장 {saved}개 | valid=0 {dropped}개 ({ratio:.1f}%)"
        if ratio > 5.0:
            msg += "  ⚠️ 불량 5% 초과! ACCEL_TOTAL_MAX 확인 필요"

        if self.stop_event.is_set():
            self.ui_queue.put(("stopped", f"중지됨 | 저장 {saved}개"))
        else:
            self.ui_queue.put(("done", msg))

    # ---------- 행동 지시 ----------
    def _get_action(self, label, elapsed, duration, speed, intensity):
        plan = ACTION_PLANS[label]

        if plan["mode"] == "hold":
            sub = plan["sub"]
            if plan["use_intensity"]:
                sub = f"[{INTENSITY_TEXT[intensity]}]  {sub}"
            return {"main": plan["main"], "sub": sub, "repeat": "자세 유지"}

        cycle_sec = self._cycle_sec(label, speed)
        total = max(1, int(duration // cycle_sec))
        current = min(total, int(elapsed // cycle_sec) + 1)
        frac = (elapsed % cycle_sec) / cycle_sec   # 0.0 ~ 1.0

        main = plan["phases"][-1][2]
        sub = plan["phases"][-1][3]
        for s, e, pm, ps in plan["phases"]:
            if s <= frac < e:
                main, sub = pm, ps
                break

        return {"main": main, "sub": sub,
                "repeat": f"반복 {current} / {total}  [{speed}]"}

    # ---------- UI 큐 ----------
    def _poll_queue(self):
        try:
            while True:
                item = self.ui_queue.get_nowait()
                kind = item[0]

                if kind == "output":
                    self.output_var.set(f"저장 파일: {item[1]}")
                elif kind == "status":
                    self.status_var.set(item[1])
                elif kind == "guide":
                    _, main, sub, rep = item
                    self.main_var.set(main)
                    self.sub_var.set(sub)
                    self.repeat_var.set(rep)
                elif kind == "time":
                    _, elapsed, duration = item
                    self.time_var.set(f"시간: {elapsed:.1f} / {duration:.0f}초")
                    self.progress["maximum"] = duration
                    self.progress["value"] = min(elapsed, duration)
                elif kind == "save_state":
                    _, saved, dropped = item
                    self.save_state_var.set(f"저장 중 | {saved}행 | valid=0: {dropped}개")
                elif kind in ("done", "stopped"):
                    self.status_var.set(item[1])
                    self.save_state_var.set(item[1])
                    self._finish()
                elif kind == "error":
                    messagebox.showerror("오류", item[1])
                    self.status_var.set("오류")
                    self._finish()
        except queue.Empty:
            pass

        self.root.after(100, self._poll_queue)

    def _finish(self):
        self.running = False
        self.stop_event.clear()
        self.start_btn.config(state="normal")
        self.stop_btn.config(state="disabled")


def main():
    root = tk.Tk()
    ActionGuideCollector(root)
    root.mainloop()


if __name__ == "__main__":
    main()