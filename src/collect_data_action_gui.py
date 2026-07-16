# -*- coding: utf-8 -*-
"""
collect_data_action_gui.py
행동 지시 GUI + 시리얼 수집 (프로토콜 §4, §5, §6 반영)

[역할]
  - ESP32 펌웨어(main.cpp)와 CAL_START / STOP_COLLECT 프로토콜로 통신.
  - 사용자가 선택한 시나리오에 맞춰 화면에 단계별 행동 지시를 띄운다.
  - 시리얼로 들어오는 데이터 라인을 그대로 파싱하되, 저장할 때는
    scenario / session / action_label 컬럼을 함께 CSV 에 기록한다.

[출력 CSV 컬럼] (프로토콜 §1 + §15 요구)
  timestamp, rel_fe_deg, rel_ud_deg, flex_delta, valid,
  scenario, session, action_label

[지원 시나리오]
  - hold_random    : neutral_flexion → difficult_flexion → neutral_extension
                     → difficult_extension → neutral_ulnar → difficult_ulnar
  - repeat_random  : fe_repeat → ud_repeat → mixed_repeat
  - neutral_rest   : 단일 구간 (60초 기본)
  - fe_sweep       : 센서 검증용 (학습에서 제외됨. 프로토콜 §7)
  - ud_sweep       : 센서 검증용 (학습에서 제외됨. 프로토콜 §7)

[프로토콜 §5, §6 시간 구성]
  hold_random  각 구간 30초 = 5초 transition + 20초 유지 + 5초 transition
  repeat_random 각 구간 35초 = 3초 transition + 30초 반복 + 2초 transition

  각 구간 안의 transition / 유지 / 반복 부분마다 action_label 이 다르게
  기록된다. transition 구간의 데이터는 나중에 3_create_window_features 에서
  자동 제외된다.
"""

import os
import csv
import sys
import time
import queue
import threading
import subprocess
import importlib
import tkinter as tk
from tkinter import ttk, messagebox

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SRC_DIR = BASE_DIR

if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
if os.path.isdir(SRC_DIR) and SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import config


CAL_START_CMD = "CAL_START\n"
STOP_COLLECT_CMD = "STOP_COLLECT\n"
READY_SIGNAL = "START_SIGNAL_READY"


# =====================================================================
# 시나리오 -> 단계 스케줄 만드는 함수
#   반환값: [(start_sec, end_sec, action_label, main_text, sub_text), ...]
# =====================================================================
def build_hold_random_schedule():
    """
    프로토콜 §5:
      6개 구간 × 30초 = 180초.
      각 구간: 5초 transition_in + 20초 유지 + 5초 transition_out
    """
    T_IN = config.HOLD_TRANSITION_IN_SEC
    T_HOLD = config.HOLD_STABLE_SEC
    T_OUT = config.HOLD_TRANSITION_OUT_SEC

    hold_texts = {
        "neutral_flexion_hold":   ("편안한 굴곡 유지",
                                   "손목을 손바닥 쪽으로 편안한 정도로 굽히고 유지"),
        "difficult_flexion_hold": ("힘든 굴곡 유지",
                                   "본인이 힘들다고 느끼는 굴곡 자세 유지 (무리 금지)"),
        "neutral_extension_hold": ("편안한 신전 유지",
                                   "손목을 손등 쪽으로 편안한 정도로 젖히고 유지"),
        "difficult_extension_hold": ("힘든 신전 유지",
                                     "본인이 힘들다고 느끼는 신전 자세 유지 (무리 금지)"),
        "neutral_ulnar_hold":     ("편안한 척측 유지",
                                   "새끼손가락 쪽으로 편안한 정도로 꺾고 유지"),
        "difficult_ulnar_hold":   ("힘든 척측 유지",
                                   "본인이 힘들다고 느끼는 척측 자세 유지 (무리 금지)"),
    }

    schedule = []
    t = 0.0
    for action in config.HOLD_RANDOM_SEQUENCE:
        main, sub = hold_texts[action]

        # 1) transition_in
        schedule.append((t, t + T_IN, "transition",
                         f"[{main}] 자세로 이동",
                         f"5초 안에 목표 자세로 이동. 이 구간은 학습에서 제외됩니다."))
        t += T_IN

        # 2) 유지 (학습 사용)
        schedule.append((t, t + T_HOLD, action,
                         main,
                         f"{sub} — 20초간 유지"))
        t += T_HOLD

        # 3) transition_out
        schedule.append((t, t + T_OUT, "transition",
                         "중립으로 복귀",
                         "5초 안에 편안한 중립 자세로 복귀. 이 구간은 학습에서 제외됩니다."))
        t += T_OUT

    return schedule


def build_repeat_random_schedule():
    """
    프로토콜 §6:
      3개 반복 구간 × 30초 = 90초 (기본).
      한 왕복 주기 2~3초.
      반복 시작·종료 시 준비/멈춤 구간은 transition.
    """
    T_IN = config.REPEAT_TRANSITION_IN_SEC
    T_REP = config.REPEAT_ACTIVE_SEC
    T_OUT = config.REPEAT_TRANSITION_OUT_SEC

    repeat_texts = {
        "fe_repeat":     ("굴곡·신전 반복",
                          "굴곡 ↔ 신전 왕복. 한 왕복 약 2~3초. 크게 확실히."),
        "ud_repeat":     ("척측 반복",
                          "중립 ↔ 척측 왕복. 한 왕복 약 2~3초. 크게 확실히."),
        "mixed_repeat":  ("복합 반복",
                          "(굴곡+척측) ↔ (신전+반대) 를 왕복. 한 왕복 약 2~3초."),
    }

    schedule = []
    t = 0.0
    for action in config.REPEAT_RANDOM_SEQUENCE:
        main, sub = repeat_texts[action]

        schedule.append((t, t + T_IN, "transition",
                         f"[{main}] 준비",
                         "반복 시작 위치로 준비. 이 구간은 학습에서 제외됩니다."))
        t += T_IN

        schedule.append((t, t + T_REP, action,
                         main,
                         f"{sub} — {int(T_REP)}초간 반복"))
        t += T_REP

        schedule.append((t, t + T_OUT, "transition",
                         "잠시 정지",
                         "다음 구간 준비. 이 구간은 학습에서 제외됩니다."))
        t += T_OUT

    return schedule


def build_neutral_rest_schedule(duration_sec=60):
    return [(0.0, float(duration_sec), "neutral_rest",
             "중립 휴식",
             "손목을 자연스러운 중립에 두고 힘 빼기. 반복 동작 하지 않기.")]


def build_sweep_schedule(kind, duration_sec=60):
    """센서 검증용. §7에 따라 학습에서 제외됨."""
    if kind == "fe_sweep":
        main = "굴곡·신전 sweep (센서 검증용)"
        sub = "굴곡 ↔ 신전을 아주 천천히 전 범위로 훑기. 학습에는 안 씀."
    else:
        main = "척측 sweep (센서 검증용)"
        sub = "중립 ↔ 척측을 아주 천천히 전 범위로 훑기. 학습에는 안 씀."

    # sweep 은 학습에서 전부 제외되므로 action_label = transition 으로 통일.
    return [(0.0, float(duration_sec), "transition", main, sub)]


SCENARIO_BUILDERS = {
    "hold_random":   lambda dur: build_hold_random_schedule(),
    "repeat_random": lambda dur: build_repeat_random_schedule(),
    "neutral_rest":  lambda dur: build_neutral_rest_schedule(dur),
    "fe_sweep":      lambda dur: build_sweep_schedule("fe_sweep", dur),
    "ud_sweep":      lambda dur: build_sweep_schedule("ud_sweep", dur),
}

SCENARIO_DEFAULT_DURATION = {
    "hold_random":   180,   # 6 × 30
    "repeat_random": 105,   # 3 × 35
    "neutral_rest":  60,
    "fe_sweep":      60,
    "ud_sweep":      60,
}


# =====================================================================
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
        self.root.title("손목 부담도 데이터 수집 GUI")
        self.root.geometry("1000x720")
        self.root.resizable(False, False)

        self.ui_queue = queue.Queue()
        self.stop_event = threading.Event()
        self.worker = None
        self.running = False
        self.serial_obj = None

        self._build_ui()
        self._poll_queue()
        self._on_setting_change()

    # ---------- UI ----------
    def _build_ui(self):
        setting = ttk.LabelFrame(self.root, text="수집 설정", padding=12)
        setting.pack(fill="x", padx=12, pady=10)

        ttk.Label(setting, text="PORT").grid(row=0, column=0, sticky="w")
        self.port_var = tk.StringVar(value="COM4")
        ttk.Entry(setting, textvariable=self.port_var, width=10).grid(row=0, column=1, padx=4)

        ttk.Label(setting, text="BAUD").grid(row=0, column=2, sticky="w")
        self.baud_var = tk.StringVar(value="115200")
        ttk.Entry(setting, textvariable=self.baud_var, width=9).grid(row=0, column=3, padx=4)

        ttk.Label(setting, text="시나리오").grid(row=0, column=4, sticky="w")
        self.scenario_var = tk.StringVar(value="hold_random")
        self.scenario_box = ttk.Combobox(
            setting, textvariable=self.scenario_var,
            values=list(SCENARIO_BUILDERS.keys()),
            width=15, state="readonly")
        self.scenario_box.grid(row=0, column=5, padx=4)
        self.scenario_box.bind("<<ComboboxSelected>>", lambda e: self._on_setting_change())

        ttk.Label(setting, text="SESSION").grid(row=0, column=6, sticky="w")
        self.session_var = tk.StringVar(value="1")
        ttk.Entry(setting, textvariable=self.session_var, width=6).grid(row=0, column=7, padx=4)

        # 총 시간 (sweep / neutral_rest 만 조절 가능. hold_random/repeat_random 은 고정 스케줄)
        ttk.Label(setting, text="총 시간(sec)").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.duration_var = tk.StringVar(value="180")
        self.duration_entry = ttk.Entry(setting, textvariable=self.duration_var, width=8)
        self.duration_entry.grid(row=1, column=1, sticky="w", padx=4, pady=(8, 0))

        self.info_var = tk.StringVar(value="")
        tk.Label(setting, textvariable=self.info_var,
                 font=("맑은 고딕", 11)).grid(row=1, column=2, columnspan=6,
                                             sticky="w", pady=(8, 0))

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

        self.action_var = tk.StringVar(value="")
        tk.Label(guide, textvariable=self.action_var,
                 font=("맑은 고딕", 14, "bold"),
                 fg="#666666").pack(pady=(0, 6))

        self.main_var = tk.StringVar(value="")
        tk.Label(guide, textvariable=self.main_var, font=("맑은 고딕", 32, "bold"),
                 fg="#b91c1c", wraplength=920, justify="center").pack(pady=(4, 12))

        self.sub_var = tk.StringVar(value="")
        tk.Label(guide, textvariable=self.sub_var, font=("맑은 고딕", 16),
                 fg="#374151", wraplength=920, justify="center").pack(pady=(0, 12))

        self.time_var = tk.StringVar(value="시간: 0 / 0초")
        tk.Label(guide, textvariable=self.time_var,
                 font=("맑은 고딕", 15), fg="#111827").pack(pady=(0, 6))

        self.progress = ttk.Progressbar(guide, orient="horizontal",
                                        length=860, mode="determinate")
        self.progress.pack(pady=(4, 8))

        bottom = ttk.LabelFrame(self.root, text="저장 상태", padding=10)
        bottom.pack(fill="x", padx=12, pady=8)
        self.output_var = tk.StringVar(value="저장 파일: -")
        ttk.Label(bottom, textvariable=self.output_var).pack(anchor="w")
        self.save_state_var = tk.StringVar(value="저장 상태: 대기")
        ttk.Label(bottom, textvariable=self.save_state_var).pack(anchor="w", pady=(4, 0))

    # ---------- 헬퍼 ----------
    def _build_schedule(self, scenario, duration):
        builder = SCENARIO_BUILDERS[scenario]
        return builder(duration)

    def _on_setting_change(self):
        scenario = self.scenario_var.get()
        default_dur = SCENARIO_DEFAULT_DURATION.get(scenario, 60)
        self.duration_var.set(str(default_dur))

        # hold_random / repeat_random 은 스케줄이 고정이라 duration 편집 잠금
        fixed = scenario in ("hold_random", "repeat_random")
        self.duration_entry.config(state="disabled" if fixed else "normal")

        if scenario == "hold_random":
            self.info_var.set(f"6구간 × 30초 = 180초. 각 구간 5초 이동 + 20초 유지 + 5초 복귀")
        elif scenario == "repeat_random":
            self.info_var.set(f"3구간 × 35초 = 105초. 각 구간 반복 30초 + 준비/정지")
        elif scenario == "neutral_rest":
            self.info_var.set("단일 중립 휴식. 60초 권장.")
        elif scenario in config.SENSOR_CHECK_ONLY_SCENARIOS:
            self.info_var.set("센서 검증용 (학습에서 제외됨. 프로토콜 §7)")

        self.action_var.set(f"시나리오: {scenario}")
        self.main_var.set("수집 시작 후 단계별 지시가 표시됩니다.")
        self.sub_var.set("")
        self.time_var.set(f"시간: 0 / {default_dur}초")
        self.progress["value"] = 0

    def _current_action(self, schedule, elapsed):
        for start, end, action, main, sub in schedule:
            if start <= elapsed < end:
                return action, main, sub, start, end
        # 스케줄 끝
        last = schedule[-1]
        return last[2], last[3], last[4], last[0], last[1]

    # ---------- 시작/중지 ----------
    def start(self):
        if self.running:
            return

        scenario = self.scenario_var.get()
        try:
            baud = int(self.baud_var.get())
            session = int(self.session_var.get())
            duration = int(self.duration_var.get())
        except ValueError:
            messagebox.showerror("오류", "BAUD, SESSION, 총 시간은 숫자여야 합니다.")
            return

        port = self.port_var.get().strip()
        if not port:
            messagebox.showerror("오류", "PORT를 입력하세요.")
            return

        schedule = self._build_schedule(scenario, duration)
        # 실제 총 시간을 스케줄 끝값으로 재정의
        real_duration = schedule[-1][1]

        os.makedirs(config.RAW_DIR, exist_ok=True)
        output_file = os.path.join(
            config.RAW_DIR, f"raw_{scenario}_{session}.csv")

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
            args=(port, baud, scenario, session, real_duration,
                  output_file, schedule),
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
    def _worker(self, port, baud, scenario, session, duration,
                output_file, schedule):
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
            self.ui_queue.put(("error",
                f"시리얼 연결 실패:\n{e}\n\nSerial Monitor를 닫으세요."))
            return

        self.ui_queue.put(("status", "CAL_START 전송"))
        self.ui_queue.put(("guide", "CAL", "중립 자세를 유지하세요.",
                           "캘리브레이션 중입니다. 움직이지 마세요."))
        try:
            ser.reset_input_buffer()
            ser.write(CAL_START_CMD.encode("utf-8"))
            ser.flush()
        except Exception as e:
            self._close_serial()
            self.ui_queue.put(("error", f"CAL_START 전송 실패:\n{e}"))
            return

        # READY 대기 (최대 30초)
        ready = False
        t0 = time.time()
        try:
            while not self.stop_event.is_set():
                if time.time() - t0 > 30.0:
                    self._send_stop_collect()
                    self._close_serial()
                    self.ui_queue.put(("error",
                        "START_SIGNAL_READY 수신 실패 (30초 초과)"))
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
            self.ui_queue.put(("guide", "READY", str(i), "곧 시작합니다"))
            time.sleep(1)

        self.ui_queue.put(("status", "수집 중"))
        ser.reset_input_buffer()

        saved = 0
        dropped = 0
        transition_saved = 0
        action_counts = {}

        start_time = time.time()

        try:
            with open(output_file, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(config.RAW_HEADER)

                while not self.stop_event.is_set():
                    elapsed = time.time() - start_time
                    if elapsed >= duration:
                        break

                    action, main, sub, _, _ = self._current_action(schedule, elapsed)
                    self.ui_queue.put(("guide", action, main, sub))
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
                        ud = float(parts[2])
                        flex = float(parts[3])
                        valid = int(float(parts[4]))
                    except ValueError:
                        continue

                    writer.writerow([ts, fe, ud, flex, valid,
                                     scenario, session, action])
                    saved += 1
                    if valid == 0:
                        dropped += 1
                    if action == "transition":
                        transition_saved += 1
                    action_counts[action] = action_counts.get(action, 0) + 1

                    self.ui_queue.put(("save_state", saved, dropped, transition_saved))
        except Exception as e:
            self._send_stop_collect()
            self._close_serial()
            self.ui_queue.put(("error", f"CSV 저장 중 오류:\n{e}"))
            return

        self._send_stop_collect()
        time.sleep(0.1)
        self._close_serial()

        ratio = (dropped / saved * 100) if saved else 0.0

        summary_lines = [
            f"완료 | 저장 {saved}개 | valid=0 {dropped}개 ({ratio:.1f}%)",
            f"transition 샘플: {transition_saved}개 (학습에서 자동 제외됨)",
        ]
        for a, c in sorted(action_counts.items()):
            summary_lines.append(f"  {a}: {c}개")

        msg = " | ".join(summary_lines[:2])
        if ratio > 5.0:
            msg += "  ⚠️ valid=0 5% 초과"

        if self.stop_event.is_set():
            self.ui_queue.put(("stopped", f"중지됨 | 저장 {saved}개"))
        else:
            self.ui_queue.put(("done", msg))

    # ---------- UI 큐 폴링 ----------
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
                    _, action, main, sub = item
                    color = "#b91c1c" if not action.startswith("neutral") else "#1F4E79"
                    if action == "transition":
                        color = "#888888"
                    self.action_var.set(f"action_label: {action}")
                    self.main_var.set(main)
                    self.sub_var.set(sub)
                elif kind == "time":
                    _, elapsed, duration = item
                    self.time_var.set(f"시간: {elapsed:.1f} / {duration:.0f}초")
                    self.progress["maximum"] = duration
                    self.progress["value"] = min(elapsed, duration)
                elif kind == "save_state":
                    _, saved, dropped, trans = item
                    self.save_state_var.set(
                        f"저장 중 | {saved}행 | valid=0 {dropped}개 | transition {trans}개")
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