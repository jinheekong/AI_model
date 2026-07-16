#include <Arduino.h>
#include <Wire.h>

#include <Adafruit_Sensor.h>
#include <Adafruit_LSM6DSOX.h>

// --------------------------------------------------
// I2C / sampling
// --------------------------------------------------
#define I2C_SDA 21
#define I2C_SCL 22

#define SAMPLE_HZ 50
#define SEND_HZ   10

const uint32_t SAMPLE_INTERVAL_MS = 1000UL / SAMPLE_HZ;
const uint32_t SEND_INTERVAL_MS   = 1000UL / SEND_HZ;

// --------------------------------------------------
// Serial command protocol
// --------------------------------------------------
const char *CMD_CAL_START    = "CAL_START";
const char *CMD_STOP_COLLECT = "STOP_COLLECT";
const char *READY_SIGNAL     = "START_SIGNAL_READY";
const char *IDLE_SIGNAL      = "WAITING SERIAL CAL_START";

// --------------------------------------------------
// IMU address
// --------------------------------------------------
// 손등 IMU: 기본 주소
const uint8_t HAND_LSM6DSOX_ADDR = 0x6A;

// 전완/팔쪽 IMU: 주소 변경된 모듈
const uint8_t ARM_LSM6DSOX_ADDR  = 0x6B;

// I2C 버스는 Wire 하나만 사용
Adafruit_LSM6DSOX handLsm6dsox;
Adafruit_LSM6DSOX armLsm6dsox;

bool i2cInitialized = false;
bool imuInitialized = false;

bool handLsmReady = false;
bool armLsmReady = false;

// --------------------------------------------------
// Flex
// --------------------------------------------------
const int FLEX_PIN = 34;
int flexNeutralRaw = 0;

// --------------------------------------------------
// Angle / filter
// --------------------------------------------------
float neutralRelFeDeg = 0.0f;
float neutralRelRuDeg = 0.0f;

float handAccelNeutralTotal = 9.8f;
float armAccelNeutralTotal  = 9.8f;

float relFeFinalDeg = 0.0f;
float relRuFinalDeg = 0.0f;

bool finalAngleInit = false;
bool accelStableState = true;

const float ACCEL_TOTAL_MIN = 6.0f;
const float ACCEL_TOTAL_MAX = 13.5f;

const float ACCEL_STABLE_ENTER_TOL = 0.6f;
const float ACCEL_STABLE_EXIT_TOL  = 0.9f;

const float ALPHA_STABLE   = 0.25f;
const float ALPHA_UNSTABLE = 0.04f;

const float ANGLE_DEADBAND_DEG = 0.5f;

// 방향 반대면 여기만 -1.0f로 변경
const float FE_SIGN = 1.0f;
const float RU_SIGN = 1.0f;

// 같은 I2C 버스에서 순차 polling.
// 완전 동시 샘플링 아님.
const uint32_t READ_SKEW_LIMIT_US = 10000;

// --------------------------------------------------
// State
// --------------------------------------------------
enum SystemState {
  STATE_IDLE,
  STATE_CALIBRATING,
  STATE_STREAMING,
  STATE_FAILED
};

SystemState systemState = STATE_IDLE;

bool calibrationComplete = false;
bool csvOutputEnabled = false;

// --------------------------------------------------
// Data structure
// --------------------------------------------------
struct DualImuFrame {
  sensors_event_t handAccel;
  sensors_event_t handGyro;
  sensors_event_t handTemp;

  sensors_event_t armAccel;
  sensors_event_t armGyro;
  sensors_event_t armTemp;

  uint32_t readSkewUs;
};

// --------------------------------------------------
// Utility
// --------------------------------------------------
float radToDeg(float rad) {
  return rad * 180.0f / PI;
}

float wrap180(float angle) {
  while (angle > 180.0f) {
    angle -= 360.0f;
  }

  while (angle < -180.0f) {
    angle += 360.0f;
  }

  return angle;
}

float lowPassAngleDeg(float currentDeg, float targetDeg, float alpha) {
  float diff = wrap180(targetDeg - currentDeg);
  return wrap180(currentDeg + alpha * diff);
}

float applyDeadbandDeg(float angleDeg, float deadbandDeg) {
  if (fabs(angleDeg) < deadbandDeg) {
    return 0.0f;
  }

  return angleDeg;
}

float calcAccelTotal(float ax, float ay, float az) {
  return sqrt(ax * ax + ay * ay + az * az);
}

bool isAccelTotalValid(float accelTotal) {
  return accelTotal >= ACCEL_TOTAL_MIN && accelTotal <= ACCEL_TOTAL_MAX;
}

// --------------------------------------------------
// Serial command
// --------------------------------------------------
String readSerialCommand() {
  if (!Serial.available()) {
    return "";
  }

  String command = Serial.readStringUntil('\n');
  command.trim();
  command.toUpperCase();

  return command;
}

// --------------------------------------------------
// I2C scanner
// --------------------------------------------------
void scanI2CBus() {
  Serial.println("I2C SCAN START");

  int foundCount = 0;

  for (uint8_t addr = 1; addr < 127; addr++) {
    Wire.beginTransmission(addr);
    uint8_t error = Wire.endTransmission();

    if (error == 0) {
      Serial.print("I2C FOUND: 0x");

      if (addr < 16) {
        Serial.print("0");
      }

      Serial.println(addr, HEX);
      foundCount++;
    }
  }

  if (foundCount == 0) {
    Serial.println("I2C FOUND: NONE");
  }

  Serial.println("I2C SCAN END");
}

// --------------------------------------------------
// Flex
// --------------------------------------------------
void setupFlexSensor() {
  pinMode(FLEX_PIN, INPUT);
  analogReadResolution(12);
  analogSetPinAttenuation(FLEX_PIN, ADC_11db);
}

int readFlexDelta() {
  int raw = analogRead(FLEX_PIN);
  return raw - flexNeutralRaw;
}

// --------------------------------------------------
// I2C / IMU setup
// --------------------------------------------------
void setupI2COnce() {
  if (i2cInitialized) {
    return;
  }

  Wire.begin(I2C_SDA, I2C_SCL);

  // 안정성 우선: 100kHz
  Wire.setClock(100000);
  Wire.setTimeOut(50);

  i2cInitialized = true;
}

bool initDualLSM6DSOX() {
  handLsmReady = handLsm6dsox.begin_I2C(HAND_LSM6DSOX_ADDR, &Wire);

  if (handLsmReady) {
    Serial.println("HAND LSM6DSOX OK: 0x6A");
  } else {
    Serial.println("HAND LSM6DSOX FAIL: 0x6A");
  }

  armLsmReady = armLsm6dsox.begin_I2C(ARM_LSM6DSOX_ADDR, &Wire);

  if (armLsmReady) {
    Serial.println("ARM LSM6DSOX OK: 0x6B");
  } else {
    Serial.println("ARM LSM6DSOX FAIL: 0x6B");
  }

  imuInitialized = handLsmReady && armLsmReady;
  return imuInitialized;
}

void setupDualImuRange() {
  handLsm6dsox.setAccelRange(LSM6DS_ACCEL_RANGE_4_G);
  handLsm6dsox.setGyroRange(LSM6DS_GYRO_RANGE_500_DPS);
  handLsm6dsox.setAccelDataRate(LSM6DS_RATE_104_HZ);
  handLsm6dsox.setGyroDataRate(LSM6DS_RATE_104_HZ);

  armLsm6dsox.setAccelRange(LSM6DS_ACCEL_RANGE_4_G);
  armLsm6dsox.setGyroRange(LSM6DS_GYRO_RANGE_500_DPS);
  armLsm6dsox.setAccelDataRate(LSM6DS_RATE_104_HZ);
  armLsm6dsox.setGyroDataRate(LSM6DS_RATE_104_HZ);
}

// --------------------------------------------------
// Dual IMU read
// --------------------------------------------------
void readDualImuFrame(DualImuFrame &frame) {
  uint32_t readStartUs = micros();

  handLsm6dsox.getEvent(
    &frame.handAccel,
    &frame.handGyro,
    &frame.handTemp
  );

  armLsm6dsox.getEvent(
    &frame.armAccel,
    &frame.armGyro,
    &frame.armTemp
  );

  uint32_t readEndUs = micros();
  frame.readSkewUs = readEndUs - readStartUs;
}

// --------------------------------------------------
// Angle calculation
// --------------------------------------------------
// FE = flexion / extension
// 현재 장착/관찰 기준: 손목 굴곡/신전은 Y/Z 변화 중심
float calcFeDeg(float ax, float ay, float az) {
  return radToDeg(atan2(ay, az));
}

// RU = radial / ulnar deviation
// 현재 1차 기준: 요측/척측은 X/Z 변화 중심
float calcRuDeg(float ax, float ay, float az) {
  return radToDeg(atan2(ax, az));
}

bool calcRelativeAnglesFromFrame(
  const DualImuFrame &frame,
  float &relFeDeg,
  float &relRuDeg,
  float &handTotal,
  float &armTotal,
  bool &frameValid
) {
  float hAx = frame.handAccel.acceleration.x;
  float hAy = frame.handAccel.acceleration.y;
  float hAz = frame.handAccel.acceleration.z;

  float aAx = frame.armAccel.acceleration.x;
  float aAy = frame.armAccel.acceleration.y;
  float aAz = frame.armAccel.acceleration.z;

  handTotal = calcAccelTotal(hAx, hAy, hAz);
  armTotal  = calcAccelTotal(aAx, aAy, aAz);

  bool handAccelValid = isAccelTotalValid(handTotal);
  bool armAccelValid  = isAccelTotalValid(armTotal);
  bool skewValid      = frame.readSkewUs <= READ_SKEW_LIMIT_US;

  frameValid = handAccelValid && armAccelValid && skewValid;

  float handFe = calcFeDeg(hAx, hAy, hAz);
  float armFe  = calcFeDeg(aAx, aAy, aAz);

  float handRu = calcRuDeg(hAx, hAy, hAz);
  float armRu  = calcRuDeg(aAx, aAy, aAz);

  float rawRelFe = wrap180(handFe - armFe);
  float rawRelRu = wrap180(handRu - armRu);

  relFeDeg = wrap180(rawRelFe - neutralRelFeDeg) * FE_SIGN;
  relRuDeg = wrap180(rawRelRu - neutralRelRuDeg) * RU_SIGN;

  return true;
}

// --------------------------------------------------
// Reset runtime values
// --------------------------------------------------
void resetRuntimeValues() {
  neutralRelFeDeg = 0.0f;
  neutralRelRuDeg = 0.0f;

  handAccelNeutralTotal = 9.8f;
  armAccelNeutralTotal  = 9.8f;

  flexNeutralRaw = analogRead(FLEX_PIN);

  relFeFinalDeg = 0.0f;
  relRuFinalDeg = 0.0f;

  finalAngleInit = false;
  accelStableState = true;

  calibrationComplete = false;
  csvOutputEnabled = false;
}

// --------------------------------------------------
// Calibration
// --------------------------------------------------
bool calibrateNeutralPose() {
  Serial.println("CAL START: KEEP NEUTRAL POSE");
  delay(1000);

  const int samples = SAMPLE_HZ * 3;

  float relFeSum = 0.0f;
  float relRuSum = 0.0f;

  float handTotalSum = 0.0f;
  float armTotalSum  = 0.0f;

  long flexSum = 0;
  int validCount = 0;

  DualImuFrame frame;

  for (int i = 0; i < samples; i++) {
    readDualImuFrame(frame);

    float hAx = frame.handAccel.acceleration.x;
    float hAy = frame.handAccel.acceleration.y;
    float hAz = frame.handAccel.acceleration.z;

    float aAx = frame.armAccel.acceleration.x;
    float aAy = frame.armAccel.acceleration.y;
    float aAz = frame.armAccel.acceleration.z;

    float handTotal = calcAccelTotal(hAx, hAy, hAz);
    float armTotal  = calcAccelTotal(aAx, aAy, aAz);

    bool validSample =
      isAccelTotalValid(handTotal) &&
      isAccelTotalValid(armTotal) &&
      frame.readSkewUs <= READ_SKEW_LIMIT_US;

    if (validSample) {
      float handFe = calcFeDeg(hAx, hAy, hAz);
      float armFe  = calcFeDeg(aAx, aAy, aAz);

      float handRu = calcRuDeg(hAx, hAy, hAz);
      float armRu  = calcRuDeg(aAx, aAy, aAz);

      relFeSum += wrap180(handFe - armFe);
      relRuSum += wrap180(handRu - armRu);

      handTotalSum += handTotal;
      armTotalSum  += armTotal;

      validCount++;
    }

    flexSum += analogRead(FLEX_PIN);

    delay(SAMPLE_INTERVAL_MS);
  }

  if (validCount < samples * 0.8f) {
    Serial.print("CAL FAIL: VALID SAMPLES ");
    Serial.print(validCount);
    Serial.print("/");
    Serial.println(samples);
    return false;
  }

  neutralRelFeDeg = relFeSum / validCount;
  neutralRelRuDeg = relRuSum / validCount;

  handAccelNeutralTotal = handTotalSum / validCount;
  armAccelNeutralTotal  = armTotalSum / validCount;

  flexNeutralRaw = flexSum / samples;

  relFeFinalDeg = 0.0f;
  relRuFinalDeg = 0.0f;
  finalAngleInit = false;

  accelStableState = true;
  calibrationComplete = true;

  Serial.print("CAL DONE | RFE0:");
  Serial.print(neutralRelFeDeg, 2);
  Serial.print(" RRU0:");
  Serial.print(neutralRelRuDeg, 2);
  Serial.print(" HA0:");
  Serial.print(handAccelNeutralTotal, 2);
  Serial.print(" AA0:");
  Serial.print(armAccelNeutralTotal, 2);
  Serial.print(" FX0:");
  Serial.println(flexNeutralRaw);

  return true;
}

// --------------------------------------------------
// Start collection
// --------------------------------------------------
bool startCollection() {
  if (systemState != STATE_IDLE) {
    Serial.println("CAL_START IGNORED: NOT IDLE");
    return false;
  }

  systemState = STATE_CALIBRATING;

  Serial.println("SYSTEM START BY SERIAL CAL_START");

  setupI2COnce();

  scanI2CBus();

  setupFlexSensor();

  if (!initDualLSM6DSOX()) {
    Serial.println("ERROR: DUAL LSM6DSOX NOT FOUND");
    systemState = STATE_FAILED;
    return false;
  }

  setupDualImuRange();

  resetRuntimeValues();

  if (!calibrateNeutralPose()) {
    Serial.println("ERROR: CALIBRATION FAILED");
    systemState = STATE_FAILED;
    return false;
  }

  Serial.println(READY_SIGNAL);

  csvOutputEnabled = true;
  systemState = STATE_STREAMING;

  return true;
}

// --------------------------------------------------
// Stop collection
// --------------------------------------------------
void stopCollection() {
  if (systemState == STATE_STREAMING || systemState == STATE_CALIBRATING) {
    csvOutputEnabled = false;
    calibrationComplete = false;
    finalAngleInit = false;
    systemState = STATE_IDLE;

    Serial.println("STOP_COLLECT OK");
    Serial.println(IDLE_SIGNAL);
  }
}

// --------------------------------------------------
// Stream one frame
// --------------------------------------------------
void streamCsvFrame() {
  static uint32_t lastSampleMs = 0;
  static uint32_t lastSendMs = 0;

  uint32_t nowMs = millis();

  if (nowMs - lastSampleMs < SAMPLE_INTERVAL_MS) {
    return;
  }

  lastSampleMs = nowMs;

  DualImuFrame frame;
  readDualImuFrame(frame);

  float relFeMeasuredDeg = 0.0f;
  float relRuMeasuredDeg = 0.0f;
  float handAccelTotal = 0.0f;
  float armAccelTotal = 0.0f;
  bool frameValid = false;

  calcRelativeAnglesFromFrame(
    frame,
    relFeMeasuredDeg,
    relRuMeasuredDeg,
    handAccelTotal,
    armAccelTotal,
    frameValid
  );

  float handAccelErr = fabs(handAccelTotal - handAccelNeutralTotal);
  float armAccelErr  = fabs(armAccelTotal - armAccelNeutralTotal);
  float maxAccelErr  = handAccelErr > armAccelErr ? handAccelErr : armAccelErr;

  if (accelStableState) {
    if (maxAccelErr > ACCEL_STABLE_EXIT_TOL || !frameValid) {
      accelStableState = false;
    }
  } else {
    if (maxAccelErr < ACCEL_STABLE_ENTER_TOL && frameValid) {
      accelStableState = true;
    }
  }

  float alphaUse = accelStableState ? ALPHA_STABLE : ALPHA_UNSTABLE;

  // valid가 0이면 필터 상태를 갱신하지 않고 이전값 유지
  if (frameValid) {
    if (!finalAngleInit) {
      relFeFinalDeg = relFeMeasuredDeg;
      relRuFinalDeg = relRuMeasuredDeg;
      finalAngleInit = true;
    } else {
      relFeFinalDeg = lowPassAngleDeg(
        relFeFinalDeg,
        relFeMeasuredDeg,
        alphaUse
      );

      relRuFinalDeg = lowPassAngleDeg(
        relRuFinalDeg,
        relRuMeasuredDeg,
        alphaUse
      );
    }

    relFeFinalDeg = applyDeadbandDeg(relFeFinalDeg, ANGLE_DEADBAND_DEG);
    relRuFinalDeg = applyDeadbandDeg(relRuFinalDeg, ANGLE_DEADBAND_DEG);
  }

  if (nowMs - lastSendMs >= SEND_INTERVAL_MS) {
    lastSendMs = nowMs;

    float timestampSec = millis() / 1000.0f;
    int flexDelta = readFlexDelta();
    int valid = frameValid ? 1 : 0;

    // CSV format:
    // timestamp,rel_fe_deg,rel_ru_deg,flex_delta,valid
    Serial.print(timestampSec, 3);
    Serial.print(",");
    Serial.print(relFeFinalDeg, 3);
    Serial.print(",");
    Serial.print(relRuFinalDeg, 3);
    Serial.print(",");
    Serial.print(flexDelta);
    Serial.print(",");
    Serial.println(valid);
  }
}

// --------------------------------------------------
// Arduino entry points
// --------------------------------------------------
void setup() {
  Serial.begin(115200);
  Serial.setTimeout(50);
  delay(1000);

  Serial.println("==== CTS WRIST 2IMU CSV TEST ====");
  Serial.println("BLE / WIFI / MQTT REMOVED");
  Serial.println(IDLE_SIGNAL);
}

void loop() {
  String command = readSerialCommand();

  if (command.length() > 0) {
    Serial.print("SERIAL CMD: ");
    Serial.println(command);

    if (command == CMD_CAL_START) {
      if (systemState == STATE_IDLE) {
        bool ok = startCollection();

        if (!ok) {
          Serial.println("SYSTEM START FAILED");
        }
      } else {
        // 수집 중간 CAL_START는 무시
        Serial.println("CAL_START IGNORED: BUSY");
      }
    } else if (command == CMD_STOP_COLLECT) {
      stopCollection();
    } else {
      Serial.println("UNKNOWN CMD");
    }
  }

  if (systemState == STATE_FAILED) {
    delay(1000);
    return;
  }

  if (systemState == STATE_STREAMING && calibrationComplete && csvOutputEnabled) {
    streamCsvFrame();
    return;
  }

  delay(5);
}