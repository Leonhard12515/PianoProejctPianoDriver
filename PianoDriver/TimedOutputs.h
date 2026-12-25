#pragma once

#include <Wire.h>
#include "KeyPins.h"

// Port 1 carries the four end keys. Ports 2–8 carry the seven complete octaves.
constexpr uint8_t MUX_CHANNEL[8] = {4, 3, 2, 1, 0, 5, 6, 7};
constexpr uint8_t MUX_ADDRESS = 0x70;
constexpr uint8_t PCA_ADDRESS = 0x40;  // Same address on each populated branch.
constexpr uint16_t PWM_HZ = 1000;
constexpr uint16_t MAX_HIT_MS = 1000;   // Bench setting. Match to the coil rating.
constexpr uint16_t MAX_PEAK_HOLD_MS = 10000;  // Total time from strike to release.
constexpr uint16_t AUTO_PEAK_MS = 100;        // For ordinary KEY and HIT requests.
constexpr uint8_t AUTO_HOLD_PERCENT = 40;
static_assert(AUTO_PEAK_MS > 0 && AUTO_PEAK_MS <= MAX_HIT_MS, "Invalid automatic peak duration");
static_assert(AUTO_HOLD_PERCENT > 0 && AUTO_HOLD_PERCENT <= 100, "Invalid automatic hold duty");

constexpr uint32_t PWM_DIVISOR = 4096UL * PWM_HZ;
constexpr uint32_t PRESCALE = (25000000UL + PWM_DIVISOR / 2) / PWM_DIVISOR - 1;
static_assert(PRESCALE >= 3 && PRESCALE <= 255, "PWM_HZ outside PCA9685 range");
constexpr uint8_t LED0_ON_L = 0x06, ALL_LED_OFF_H = 0xFD, FULL = 0x10;
bool ready[8], needsOff[8];
uint16_t active[8];         // One bit per physical output.
uint32_t deadline[8][16];   // Indexed by zero-based port and physical output.
uint16_t pendingHoldMs[8][16];  // Zero means switch off at the next deadline.
uint8_t holdPercent[8][16];
#ifdef PIANO_SONG_QUEUE
namespace songQueue {
  bool owns();
  void released(uint8_t p, uint8_t output);
  void timedFault(uint8_t p, uint8_t output, bool hold);
}
#endif
#ifdef PIANO_STANDALONE
void standaloneReleased(uint8_t p, uint8_t output);
void standaloneBusFault();
void standaloneTimedFault(uint8_t p, uint8_t output, bool hold);
#else
void cancelBenchPhases(uint8_t p);
void serviceBenchPhases(uint32_t now);
#endif

uint8_t selectedPort = 255;
enum StrikeError : uint8_t { NoStrikeError, BusyOutput, PortNotReady, Recovering, WriteFailed, RampBusy };
StrikeError strikeError;
uint8_t strikePort, strikeOutput;
struct { uint8_t address, code; } lastBusError[8];

bool finishWrite(uint8_t p, uint8_t address) {
  const uint8_t code = Wire.endTransmission();
  const bool timeout = Wire.getWireTimeoutFlag();
  if (!code && !timeout) return true;
  lastBusError[p] = {address, timeout ? uint8_t(5) : code};
  selectedPort = 255;
  return false;
}

bool writeRegistersOnce(uint8_t p, uint8_t reg, const uint8_t *data, uint8_t count) {
  Wire.clearWireTimeoutFlag();
  if (selectedPort != p) {
    Wire.beginTransmission(MUX_ADDRESS);
    Wire.write(1U << MUX_CHANNEL[p]);
    if (!finishWrite(p, MUX_ADDRESS)) return false;
    selectedPort = p;
  }

  Wire.beginTransmission(PCA_ADDRESS);
  Wire.write(reg);
  Wire.write(data, count);
  return finishWrite(p, PCA_ADDRESS);
}

constexpr uint8_t BUS_RETRIES = 3;

// Return the successful attempt number, or zero if the write remains unconfirmed.
uint8_t writeRegisters(uint8_t p, uint8_t reg, const uint8_t *data, uint8_t count) {
  for (uint8_t attempt = 1;; ++attempt) {
    if (writeRegistersOnce(p, reg, data, count)) return attempt;
    const auto error = lastBusError[p];
    const bool pcaAddressNack = ready[p] && error.address == PCA_ADDRESS && error.code == 2;
    // A few disturbed bytes should not stop a song. A data NACK (3), an unspecified
    // bus error (4) and an address NACK from a configured board get retries.
    if (attempt > BUS_RETRIES || (error.code != 3 && error.code != 4 && !pcaAddressNack)) return 0;
    // finishWrite invalidated the mux selection. Repeat the full absolute register
    // assignment, even if the PCA already applied part or all of an earlier write.
  }
}

uint8_t writeRegister(uint8_t p, uint8_t reg, uint8_t value) {
  return writeRegisters(p, reg, &value, 1);
}

uint8_t writeDuty(uint8_t p, uint8_t output, uint8_t strengthPercent) {
  if (strengthPercent == 0) return writeRegister(p, LED0_ON_L + 4 * output + 3, FULL);
  const uint16_t ticks = (4096UL * strengthPercent + 50) / 100;
  // Spread switching edges over the PWM cycle. A stride of five gives adjacent
  // outputs different phases and visits all 16 phases once per board.
  const uint8_t phase = (output * 5 + p) & 15;
  const uint16_t off = ((uint16_t(phase) << 8) + ticks) & 0x0fff;
  uint8_t pwm[4] = {0, phase, uint8_t(off), uint8_t(off >> 8)};
  if (strengthPercent == 100) {  // Dedicated full-on bit in ON_H.
    pwm[1] = FULL;
    pwm[3] = 0;
  }
  return writeRegisters(p, LED0_ON_L + 4 * output, pwm, sizeof(pwm));
}

bool stopPort(uint8_t p) {
#ifndef PIANO_STANDALONE
  cancelBenchPhases(p);
#endif
  needsOff[p] = !writeRegister(p, ALL_LED_OFF_H, FULL);
  if (!needsOff[p]) active[p] = 0;
#ifdef PIANO_MEGA_ENVELOPES
  if (!needsOff[p]) envelope::clearPort(p);
#endif
  return !needsOff[p];
}

bool stopAll() {
  bool ok = true;
  for (uint8_t p = 0; p < 8; ++p) {
    if ((POPULATED_PORTS & (1U << p)) && !stopPort(p)) ok = false;
  }
  return ok;
}

bool configurePort(uint8_t p) {
  return writeRegister(p, 0x00, 0x30)  // MODE1: sleep, auto-increment, All Call off
      && writeRegister(p, 0xFE, PRESCALE)
      && writeRegister(p, 0x01, 0x04)  // MODE2: active-high, push-pull, latch on STOP
      && writeRegister(p, 0x00, 0x20); // Wake with auto-increment enabled.
}

void beginOutputs() {
  Wire.begin();
  Wire.setClock(400000);
  Wire.setWireTimeout(3000, true);
  for (uint8_t p = 0; p < 8; ++p) {
    if (!(POPULATED_PORTS & (1U << p))) continue;
    ready[p] = stopPort(p) && configurePort(p);
  }
  delayMicroseconds(500);  // Oscillator startup, before accepting commands.
}

void serviceTimers() {
  static uint32_t lastScan, lastRetry;
  const uint32_t now = millis();
  if (now == lastScan) return;
  lastScan = now;
  const bool retry = now - lastRetry >= 10;
  if (retry) lastRetry = now;
#ifndef PIANO_STANDALONE
  serviceBenchPhases(now);
#endif

  for (uint8_t p = 0; p < 8; ++p) {
    if (needsOff[p]) {
      if (retry) stopPort(p);
      continue;
    }
    if (!active[p]) continue;
    for (uint8_t output = 0; output < 16; ++output) {
      const uint16_t bit = 1U << output;
      if (!(active[p] & bit) || int32_t(now - deadline[p][output]) < 0) continue;
      const uint16_t holdMs = pendingHoldMs[p][output];
      const uint32_t releaseAt = deadline[p][output] + holdMs;
      const bool holdDue = holdMs && int32_t(millis() - releaseAt) < 0;
      if (holdDue) {
        if (writeDuty(p, output, holdPercent[p][output])) {
          pendingHoldMs[p][output] = 0;
          deadline[p][output] = releaseAt;
          continue;
        }
      } else if (writeRegister(p, LED0_ON_L + 4 * output + 3, FULL)) {
        active[p] &= ~bit;
#ifdef PIANO_SONG_QUEUE
        if (songQueue::owns()) {
          songQueue::released(p, output);
          continue;
        }
#endif
#ifdef PIANO_STANDALONE
        standaloneReleased(p, output);
#endif
        continue;
      }
      needsOff[p] = true;  // An uncertain phase change or release needs a board-wide off.
#ifdef PIANO_SONG_QUEUE
      if (songQueue::owns()) {
        songQueue::timedFault(p, output, holdDue);
        return;
      }
#endif
#ifdef PIANO_STANDALONE
      standaloneTimedFault(p, output, holdDue);
#endif
      break;
    }
  }
}

bool startPulse(uint8_t p, uint8_t output, uint16_t duration, uint8_t strengthPercent,
                uint16_t holdMs, uint8_t holdDuty) {
  const uint16_t bit = 1U << output;
  strikePort = p;
  strikeOutput = output;
  if (!ready[p]) strikeError = PortNotReady;
  else if (needsOff[p]) strikeError = Recovering;
  else if (active[p] & bit) strikeError = BusyOutput;
  else strikeError = NoStrikeError;
  if (strikeError != NoStrikeError) return false;
  const uint32_t firstAttemptAt = millis();
  const uint8_t attempt = writeDuty(p, output, strengthPercent);
  if (!attempt) {
    strikeError = WriteFailed;
    needsOff[p] = true;
    return false;
  }
  // A lost acknowledgement can occur after PWM took effect on the first attempt.
  deadline[p][output] = (attempt == 1 ? millis() : firstAttemptAt) + duration;
  pendingHoldMs[p][output] = holdDuty ? holdMs : 0;
  holdPercent[p][output] = holdDuty;
  active[p] |= bit;
  return true;
}

bool startHit(uint8_t p, uint8_t output, uint16_t duration, uint8_t strengthPercent,
              uint16_t holdMs, uint8_t holdDuty) {
  // Explicit PEAKHOLD always supplies holdMs, even when its hold duty is zero.
  if (holdMs == 0 && duration > AUTO_PEAK_MS && strengthPercent > AUTO_HOLD_PERCENT) {
    holdMs = duration - AUTO_PEAK_MS;
    duration = AUTO_PEAK_MS;
    holdDuty = AUTO_HOLD_PERCENT;
  }
  return startPulse(p, output, duration, strengthPercent, holdMs, holdDuty);
}
