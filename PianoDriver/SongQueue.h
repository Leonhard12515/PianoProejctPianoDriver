// Included after TimedOutputs.h on the Mega. Each event occupies eight bytes.
#pragma once

namespace songQueue {
constexpr uint8_t CAPACITY = 96;
constexpr uint16_t CONTACT_TIMEOUT_MS = 2000;
struct Event {
  uint32_t due;
  uint16_t duration;
  uint8_t pin, duty;
};
Event events[CAPACITY];
uint8_t head, tail, count;
uint32_t origin, contact, lastDue, played, skipped;
uint16_t returnMs, releasedMask[8];
bool sealed;
enum State : uint8_t { Idle, Prefill, Run, Done, Fault };
State state;
enum Failure : uint8_t { Timeout, Start, NotReady, RecoveringPort, Hold, Release, Configure };
Failure failure;
uint8_t faultPin, faultAddress, faultCode;

bool owns() { return state == Prefill || state == Run || state == Fault; }

void reset() {
  state = Idle;
  sealed = false;
  head = tail = count = 0;
  lastDue = played = skipped = 0;
  memset(releasedMask, 0, sizeof(releasedMask));
}

bool outputsIdle() {
  for (uint8_t p = 0; p < 8; ++p) if (active[p] || needsOff[p]) return false;
  return true;
}

void released(uint8_t p, uint8_t output) {
  // Once inactive, the existing per-output timer can hold the acknowledged off time.
  releasedMask[p] |= uint16_t(1U << output);
  deadline[p][output] = millis();
}

void fail(Failure reason, uint8_t pin) {
  if (state == Fault) return;
  state = Fault;
  failure = reason;
  faultPin = pin;
  faultAddress = lastBusError[pin >> 4].address;
  faultCode = lastBusError[pin >> 4].code;
  count = 0;
  stopAll();  // Unconfirmed ports stay flagged for serviceTimers() to retry.
}

void timedFault(uint8_t p, uint8_t output, bool hold) {
  fail(hold ? Hold : Release, uint8_t(p << 4) | output);
}

uint8_t nextSlot(uint8_t slot) { return slot + 1 == CAPACITY ? 0 : slot + 1; }

void service() {
  if (state != Prefill && state != Run) return;
  const uint32_t now = millis();
  if (now - contact >= CONTACT_TIMEOUT_MS) {
    fail(Timeout, 0);
    return;
  }
  if (state != Run) return;
  if (!count) {
    if (sealed && outputsIdle()) state = Done;
    return;
  }
  const Event &event = events[head];
  const uint32_t elapsed = now - origin;
  if (elapsed < event.due) return;
  head = nextSlot(head);
  --count;
  const uint8_t p = event.pin >> 4, output = event.pin & 15;
  const uint16_t bit = 1U << output;
  const uint32_t lateMs = elapsed - event.due;
  if (lateMs >= event.duration || (active[p] & bit) ||
      ((releasedMask[p] & bit) && now - deadline[p][output] < returnMs)) {
    ++skipped;
    return;
  }
  // A delayed attack can still sound for the rest of its written note.
  // Leave its original release in place for the next note on this key.
  if (!startHit(p, output, event.duration - lateMs, event.duty, 0, 0)) {
    const Failure reason = strikeError == PortNotReady ? NotReady :
                           strikeError == Recovering ? RecoveringPort : Start;
    fail(reason, event.pin);
    return;
  }
  ++played;
}

void printFault() {
  Serial.print(F("ERR QFAULT "));
  switch (failure) {
    case Timeout: Serial.println(F("TIMEOUT")); return;
    case Start: Serial.print(F("START")); break;
    case NotReady: Serial.print(F("PORT_NOT_READY")); break;
    case RecoveringPort: Serial.print(F("RECOVERING")); break;
    case Hold: Serial.print(F("HOLD")); break;
    case Release: Serial.print(F("RELEASE")); break;
    case Configure: Serial.print(F("CONFIGURE")); break;
  }
  Serial.print(F(" port=")); Serial.print((faultPin >> 4) + 1);
  Serial.print(F(" out=")); Serial.print(faultPin & 15);
  Serial.print(F(" addr=0x")); Serial.print(faultAddress, HEX);
  Serial.print(F(" wire=")); Serial.print(faultCode);
  Serial.println();
}

void printStatus() {
  Serial.print(F("QSTAT "));
  switch (state) {
    case Idle: Serial.print(F("IDLE")); break;
    case Prefill: Serial.print(F("PREFILL")); break;
    case Run: Serial.print(F("RUN")); break;
    case Done: Serial.print(F("DONE")); break;
    case Fault: break;  // handleLine replies with the latched fault instead.
  }
  Serial.print(F(" ")); Serial.print(CAPACITY - count);
  Serial.print(F(" ")); Serial.print(played);
  Serial.print(F(" ")); Serial.print(skipped);
  if (state == Run) {
    Serial.print(F(" ")); Serial.print(uint32_t(millis() - origin));
  }
  Serial.println();
}

bool number(uint32_t maximum, uint32_t &value) {
  const char *s = strtok(NULL, " \t");
  if (!s) return false;
  value = 0;
  do {
    if (*s < '0' || *s > '9' || value > 214748364UL) return false;
    value = value * 10 + (*s++ - '0');
    if (value > maximum) return false;
  } while (*s);
  return true;
}

bool endOfLine() { return !strtok(NULL, " \t"); }

bool physicalPin(uint8_t route, uint8_t &pin) {
  if (route >= 128) {
    pin = route - 128;
  } else {
    if (route == 0 || route > KEY_COUNT) return false;
#ifdef PIANO_STANDALONE
    // An embedded score may put the pin table above the first 64 KiB of flash.
    static_assert(sizeof(KeyPin) == 2, "Expected port and output bytes");
    const uint_farptr_t address = pgm_get_far_address(KEY_PINS) + (route - 1) * sizeof(KeyPin);
    const uint8_t port = pgm_read_byte_far(address), output = pgm_read_byte_far(address + 1);
#else
    const uint8_t port = pgm_read_byte(&KEY_PINS[route - 1].port);
    const uint8_t output = pgm_read_byte(&KEY_PINS[route - 1].output);
#endif
    if (!port || port > 8 || output > 15) return false;
    pin = uint8_t((port - 1) << 4) | output;
  }
  return POPULATED_PORTS & (1U << (pin >> 4));
}

bool handleLine(char *line, bool canBegin) {
  while (*line == ' ' || *line == '\t') ++line;
  if (*line != 'Q') return false;  // Leave other protocols' input intact.
  const char *command = strtok(line, " \t");
  bool ok = false;
  if (!strcmp(command, "QCAP") && endOfLine()) {
    contact = millis();
    Serial.print(F("QCAP 1 ")); Serial.print(CAPACITY); Serial.println();
    return true;
  }
  if (state == Fault) {
    printFault();
    return true;
  }
  if (!strcmp(command, "QSTAT") && endOfLine()) {
    contact = millis();
    printStatus();
    return true;
  }
  if (!strcmp(command, "QBEGIN")) {
    uint32_t gap;
    if (!owns() && canBegin && outputsIdle() && number(10000, gap) && endOfLine()) {
      reset();
      returnMs = gap;
      state = Prefill;
      ok = true;
    }
  } else if (!strcmp(command, "QEV")) {
    uint32_t due, route, duration, duty;
    uint8_t pin;
    if ((state == Prefill || state == Run) && !sealed &&
        number(INT32_MAX, due) && due >= lastDue && number(255, route) && physicalPin(route, pin) &&
        number(MAX_PEAK_HOLD_MS, duration) && duration && number(100, duty) && duty && endOfLine()) {
      if (count == CAPACITY) {
        contact = millis();
        Serial.println(F("FULL"));
        return true;
      }
      events[tail] = {due, uint16_t(duration), pin, uint8_t(duty)};
      tail = nextSlot(tail);
      ++count;
      lastDue = due;
      ok = true;
    }
  } else if (!strcmp(command, "QGO") && state == Prefill && endOfLine()) {
    origin = millis();
    state = Run;
    ok = true;
  } else if (!strcmp(command, "QEND") && state == Run && !sealed && endOfLine()) {
    sealed = true;
    ok = true;
  }
  if (ok) contact = millis();
  Serial.println(ok ? F("OK") : F("ERR"));
  return true;
}
} // namespace songQueue
