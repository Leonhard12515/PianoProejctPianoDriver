#include <stdint.h>

#if defined(__AVR_ATmega2560__) || defined(__AVR_ATmega1280__)
#define PIANO_MEGA_ENVELOPES
#define PIANO_SONG_QUEUE
namespace envelope { void clearPort(uint8_t p); }
#endif
#include "TimedOutputs.h"
#ifdef PIANO_SONG_QUEUE
#include "SongQueue.h"
#endif

bool diagnosticReplies;
constexpr uint16_t DEFAULT_HIT_MS = MAX_HIT_MS < 50 ? MAX_HIT_MS : 50;

// The single-key bench experiment needs only one rising envelope in SRAM.
struct {
  uint32_t startedAt;
  uint16_t riseMs;  // Zero when no duty updates are pending.
  uint8_t port, output, startDuty, endDuty, lastDuty;
} ramp;
// A PATTERN uses the normal hold timer for its medium phase and final release.
struct {
  uint32_t lowAt;
  uint8_t port, output, lowDuty;
  bool pending;
} lowStep;

void setup() {
  Serial.begin(115200);
  beginOutputs();
}

void cancelBenchPhases(uint8_t p) {
  if (ramp.port == p) ramp.riseMs = 0;
  if (lowStep.port == p) lowStep.pending = false;
}

void serviceRamp(uint32_t now) {
  if (!ramp.riseMs) return;
  const uint8_t p = ramp.port, output = ramp.output;
  if (needsOff[p] || int32_t(now - deadline[p][output]) >= 0) {
    ramp.riseMs = 0;  // A late scan goes straight to the normal release path.
    return;
  }
  const uint32_t elapsed = now - ramp.startedAt;
  uint8_t duty = ramp.endDuty;
  if (elapsed < ramp.riseMs) {
    duty = ramp.startDuty + (ramp.endDuty - ramp.startDuty) * elapsed / ramp.riseMs;
  } else {
    ramp.riseMs = 0;
  }
  if (duty == ramp.lastDuty) return;
  if (!writeDuty(p, output, duty)) {
    ramp.riseMs = 0;
    needsOff[p] = true;
    return;
  }
  ramp.lastDuty = duty;
}

void serviceBenchPhases(uint32_t now) {
  serviceRamp(now);
  if (lowStep.pending && int32_t(now - lowStep.lowAt) >= 0) {
    lowStep.pending = false;
    const uint8_t p = lowStep.port, output = lowStep.output;
    // If the low window has passed, let the hold/release timer apply the current phase.
    if (!needsOff[p] && int32_t(now - deadline[p][output]) < 0 && !writeDuty(p, output, lowStep.lowDuty)) {
      needsOff[p] = true;
    }
  }
}

bool startRamp(uint8_t p, uint8_t output, uint16_t duration, uint8_t startDuty,
               uint8_t endDuty, uint16_t riseMs) {
  if (ramp.riseMs) {
    strikeError = RampBusy;
    strikePort = ramp.port;
    strikeOutput = ramp.output;
    return false;
  }
  if (!startPulse(p, output, duration, startDuty, 0, 0)) return false;
  if (startDuty < endDuty) {
    ramp.startedAt = deadline[p][output] - duration;
    ramp.port = p;
    ramp.output = output;
    ramp.startDuty = ramp.lastDuty = startDuty;
    ramp.endDuty = endDuty;
    ramp.riseMs = riseMs;
  }
  return true;
}

// strtok is scoped to one complete line. Reject signs, junk and overflow.
bool parseNumber(const char *token, uint16_t maximum, uint16_t &value) {
  if (!token) return false;
  uint32_t n = 0;
  while (*token) {
    if (*token < '0' || *token > '9') return false;
    n = n * 10 + (*token++ - '0');
    if (n > maximum) return false;
  }
  value = n;
  return true;
}

bool startPattern(uint8_t p, uint8_t output) {
  uint16_t ms[3], duty[3];
  for (uint8_t i = 0; i < 3; ++i) {
    if (!parseNumber(strtok(NULL, " \t"), MAX_HIT_MS, ms[i]) || !ms[i]
        || !parseNumber(strtok(NULL, " \t"), 100, duty[i])) return false;
  }
  if (strtok(NULL, " \t") || uint32_t(ms[0]) + ms[1] + ms[2] > MAX_HIT_MS
      || !(duty[0] > duty[2] && duty[2] > duty[1]) || lowStep.pending) return false;
  if (!startPulse(p, output, ms[0] + ms[1], duty[0], ms[2], duty[2])) return false;
  lowStep.lowAt = deadline[p][output] - ms[1];
  lowStep.port = p;
  lowStep.output = output;
  lowStep.lowDuty = duty[1];
  lowStep.pending = true;
  return true;
}

#ifdef PIANO_MEGA_ENVELOPES
#include "EnvelopeEngine.h"
#endif

bool executeLine(char *line) {
  strikeError = NoStrikeError;
  const char *command = strtok(line, " \t");
  if (!command) return false;
  if (strcmp(command, "DIAG") == 0) {
    if (strtok(NULL, " \t")) return false;
    diagnosticReplies = true;
    return true;
  }
  if (strcmp(command, "STOP") == 0) {
    if (strtok(NULL, " \t")) return false;
#ifdef PIANO_MEGA_ENVELOPES
    envelope::armed = false;
    songQueue::reset();
#endif
    const bool ok = stopAll();
    diagnosticReplies = false;
    return ok;
  }
#ifdef PIANO_MEGA_ENVELOPES
  if (songQueue::owns()) return false;
  if (envelope::armed || strcmp(command, "ARM") == 0) return envelope::command(command);
#endif
  uint16_t port, output;
  const bool numberedKey = strcmp(command, "KEY") == 0;
  const bool peakHold = strcmp(command, "PEAKHOLD") == 0;
  const bool rampKey = strcmp(command, "RAMP") == 0;
  const bool patternKey = strcmp(command, "PATTERN") == 0;
  if (numberedKey || peakHold || rampKey || patternKey) {
    uint16_t key;
    if (!parseNumber(strtok(NULL, " \t"), KEY_COUNT, key) || key == 0) return false;
    port = pgm_read_byte(&KEY_PINS[key - 1].port);
    output = pgm_read_byte(&KEY_PINS[key - 1].output);
    if (port == 0) return false;  // Unassigned in the JSON map.
  } else if (strcmp(command, "HIT") == 0) {
    if (!parseNumber(strtok(NULL, " \t"), 8, port) || port == 0
        || !parseNumber(strtok(NULL, " \t"), 15, output)) return false;
  } else {
    return false;
  }

  if (patternKey) return startPattern(port - 1, output);
  const char *durationToken = strtok(NULL, " \t");
  if (rampKey) {
    uint16_t duration, startDuty, endDuty, riseMs;
    if (!parseNumber(durationToken, MAX_HIT_MS, duration)
        || !parseNumber(strtok(NULL, " \t"), 100, startDuty)
        || !parseNumber(strtok(NULL, " \t"), 100, endDuty) || !endDuty || endDuty < startDuty
        || !parseNumber(strtok(NULL, " \t"), duration, riseMs) || !riseMs || riseMs >= duration
        || strtok(NULL, " \t")) return false;
    return startRamp(port - 1, output, duration, startDuty, endDuty, riseMs);
  }
  if (numberedKey && !durationToken) return startHit(port - 1, output, DEFAULT_HIT_MS, 50, 0, 0);
  uint16_t duration, strengthPercent;
  const uint16_t maxDuration = peakHold ? MAX_HIT_MS : MAX_PEAK_HOLD_MS;
  if (!parseNumber(durationToken, maxDuration, duration) || duration == 0
      || !parseNumber(strtok(NULL, " \t"), 100, strengthPercent) || strengthPercent == 0) return false;
  uint16_t holdMs = 0, holdDuty = 0;
  if (peakHold && (duration >= MAX_PEAK_HOLD_MS
      || !parseNumber(strtok(NULL, " \t"), MAX_PEAK_HOLD_MS - duration, holdMs) || holdMs == 0
      || !parseNumber(strtok(NULL, " \t"), strengthPercent, holdDuty))) return false;
  if (strtok(NULL, " \t")) return false;
  return startHit(port - 1, output, duration, strengthPercent, holdMs, holdDuty);
}

void printStrikeError() {
  Serial.print(F("ERR "));
  switch (strikeError) {
    case BusyOutput:   Serial.print(F("BUSY")); break;
    case PortNotReady: Serial.print(F("PORT_NOT_READY")); break;
    case Recovering:   Serial.print(F("RECOVERING")); break;
    case WriteFailed:  Serial.print(F("I2C_WRITE")); break;
    case RampBusy:     Serial.print(F("RAMP_BUSY")); break;
    default: break;
  }
  Serial.print(F(" port=")); Serial.print(strikePort + 1);
  Serial.print(F(" output=")); Serial.print(strikeOutput);
  if (strikeError == BusyOutput) {
    int32_t left = deadline[strikePort][strikeOutput] + pendingHoldMs[strikePort][strikeOutput] - millis();
    Serial.print(F(" remaining_ms=")); Serial.print(left > 0 ? left : 0);
  } else if (strikeError != RampBusy && lastBusError[strikePort].code) {
    Serial.print(F(" addr=0x")); Serial.print(lastBusError[strikePort].address, HEX);
    Serial.print(F(" wire=")); Serial.print(lastBusError[strikePort].code);
  }
  Serial.println();
}

bool receiveByte() {
#ifdef PIANO_MEGA_ENVELOPES
  static char line[128];
#else
  static char line[48];
#endif
  static uint8_t used;
  static bool invalid;
  const char ch = Serial.read();
  if (ch == '\n') {
    if (used && line[used - 1] == '\r') --used;  // Also accept CRLF.
    line[used] = '\0';
#ifdef PIANO_SONG_QUEUE
    if (!invalid && songQueue::handleLine(line, !envelope::armed)) {
      used = 0;
      return true;
    }
#endif
    if (!invalid && executeLine(line)) Serial.println(F("OK"));
    else if (!invalid && diagnosticReplies && strikeError != NoStrikeError) printStrikeError();
    else Serial.println(F("ERR"));
    used = 0;
    invalid = false;
    return true;
  } else if (ch == '\0' || used == sizeof(line) - 1) {
    invalid = true;  // Discard through newline, including any valid-looking suffix.
  } else if (!invalid) {
    line[used++] = ch;
  }
  return false;
}

void loop() {
  serviceTimers();
#ifdef PIANO_MEGA_ENVELOPES
  envelope::service();
  songQueue::service();
#endif
  // Leave room for the entire reply so printing a diagnostic cannot block release timers.
#ifdef PIANO_SONG_QUEUE
  const uint8_t replySpace = 60;
#else
  const uint8_t replySpace = diagnosticReplies ? 56 : 5;
#endif
  for (uint8_t count = 0; count < 48 && Serial.available() && Serial.availableForWrite() >= replySpace; ++count) {
    if (receiveByte()) break;  // Service deadlines between commands even during a serial burst.
  }
}
