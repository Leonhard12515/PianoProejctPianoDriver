// Mega-only engine. Included after the common PWM, STOP and numeric parser functions.
#pragma once
namespace envelope {
constexpr uint8_t SLOTS = 16, STAGES = 6, BATCH = 8;
constexpr uint16_t WATCHDOG_MS = 500, REST_MS = 100, RETRIGGER_MS = 5;
struct Stage { uint16_t ms; uint8_t from, to; };
struct Program {
  Stage stages[STAGES];
  uint16_t releaseMs;
  uint8_t count, hold;
};
enum State : uint8_t { Idle, Gap, Playing, Releasing };
struct Voice {
  Program program;
  uint32_t origin, started, updated;
  uint16_t highSpent;
  uint8_t duty, releaseFrom;
  State state;
  bool used;
};
Program bank[SLOTS];
uint32_t defined, contact;
Voice voices[KEY_COUNT];
bool armed;
uint16_t highLimit, totalLimit;
uint8_t highThreshold;

uint8_t portOf(uint8_t index) { return pgm_read_byte(&KEY_PINS[index].port) - 1; }
void account(Voice &v, uint32_t now) {
  if (v.duty >= highThreshold && v.duty) {
    uint32_t delta = now - v.updated;
    v.highSpent += delta > uint32_t(65535 - v.highSpent) ? 65535 - v.highSpent : uint16_t(delta);
  }
  v.updated = now;
}
void clearPort(uint8_t port) {
  uint32_t now = millis();
  for (uint8_t i = 0; i < KEY_COUNT; ++i) {
    Voice &v = voices[i];
    if (v.state == Idle || portOf(i) != port) continue;
    account(v, now);
    v.duty = 0;
    v.state = Idle;
  }
}
bool drive(uint8_t i, uint8_t pwm) {
  Voice &v = voices[i];
  if (v.duty == pwm) return true;
  uint8_t p = portOf(i);
  if (!writeDuty(p, pgm_read_byte(&KEY_PINS[i].output), pwm)) {
    needsOff[p] = true;
    return false;
  }
  v.duty = pwm;
  return true;
}
bool idle(uint8_t i) {
  if (!drive(i, 0)) return false;
  voices[i].state = Idle;
  return true;
}
uint8_t interpolate(uint8_t from, uint8_t to, uint32_t elapsed, uint16_t ms) {
  return from + (int32_t(to) - from) * int32_t(elapsed) / ms;
}
bool advance(uint8_t i, uint32_t now) {
  Voice &v = voices[i];
  if (v.state == Idle) return true;
  account(v, now);
  if (now - v.origin >= totalLimit || v.highSpent >= highLimit) return idle(i);
  uint32_t elapsed = now - v.started;
  if (v.state == Gap) {
    if (elapsed < RETRIGGER_MS) return true;
    v.started += RETRIGGER_MS;
    elapsed -= RETRIGGER_MS;
    v.state = Playing;
  }
  const Program &p = v.program;
  if (v.state == Playing) {
    for (uint8_t j = 0; j < p.count; ++j) {
      const Stage &s = p.stages[j];
      if (elapsed < s.ms) return drive(i, s.from == s.to ? s.to : interpolate(s.from, s.to, elapsed, s.ms));
      elapsed -= s.ms;
    }
    if (p.hold) return drive(i, p.hold);
    if (!p.releaseMs || !p.count) return idle(i);
    v.releaseFrom = p.stages[p.count - 1].to;
    v.started = now - elapsed;
    v.state = Releasing;
  }
  if (elapsed >= p.releaseMs) return idle(i);
  return drive(i, interpolate(v.releaseFrom, 0, elapsed, p.releaseMs));
}
bool noteOn(uint8_t i, uint8_t slot) {
  Voice &v = voices[i];
  uint32_t now = millis();
  bool rested = !v.used || (v.state == Idle && now - v.updated >= REST_MS);
  bool gap = v.state != Idle || (v.used && now - v.updated < RETRIGGER_MS);
  uint32_t gapStart = v.state == Idle ? v.updated : now;
  if (v.state != Idle) account(v, now);
  if (rested) {
    v.origin = now;
    v.highSpent = 0;
  } else if (now - v.origin >= totalLimit || v.highSpent >= highLimit) {
    // A safety cutoff consumes the note. Further strikes need a full quiet interval.
    return v.state == Idle || idle(i);
  }
  if (gap && !drive(i, 0)) return false;
  v.program = bank[slot];  // A later DEF can immediately reuse the slot.
  v.used = true;
  v.updated = now;
  v.started = gap ? gapStart : now;
  v.state = gap ? Gap : Playing;
  return advance(i, now);
}
bool noteOff(uint8_t i) {
  Voice &v = voices[i];
  if (v.state == Idle || v.state == Releasing) return true;
  uint32_t now = millis();
  account(v, now);
  if (v.state == Gap || !v.program.releaseMs || !v.duty) return idle(i);
  v.started = now;
  v.releaseFrom = v.duty;  // Start at the last PWM actually delivered to this key.
  v.state = Releasing;
  return advance(i, now);
}
void service() {
  if (!armed) return;
  if (millis() - contact >= WATCHDOG_MS) {
    armed = false;
    stopAll();
    return;
  }
  // Bound each pass so serial and emergency commands get service during dense ramps.
  static uint8_t cursor;
  for (uint8_t n = 0; n < 8; ++n) {
    uint8_t i = cursor++;
    if (cursor == KEY_COUNT) cursor = 0;
    uint32_t now = millis();
    if (voices[i].state != Idle && voices[i].updated != now && !needsOff[portOf(i)]) advance(i, now);
  }
}
bool number(uint16_t maxValue, uint16_t &value) {
  return parseNumber(strtok(NULL, " \t"), maxValue, value);
}
bool end() { return strtok(NULL, " \t") == NULL; }
bool arm() {
  uint16_t threshold, high, total;
  if (armed || !number(100, threshold) || !threshold || !number(MAX_HIT_MS, high) || !high
      || !number(MAX_PEAK_HOLD_MS, total) || !total || high > total || !end()) return false;
  for (uint8_t p = 0; p < 8; ++p) if (active[p]) return false;
  highThreshold = threshold;
  highLimit = high;
  totalLimit = total;
  defined = 0;
  armed = true;
  return true;
}
bool define() {
  uint16_t slot, hold, release, count;
  if (!number(SLOTS - 1, slot) || !number(100, hold) || !number(MAX_PEAK_HOLD_MS, release)
      || !number(STAGES, count)) return false;
  Program p = {};
  p.releaseMs = release;
  p.hold = hold;
  p.count = count;
  for (uint8_t j = 0; j < count; ++j) {
    uint16_t from, to;
    if (!number(MAX_PEAK_HOLD_MS, p.stages[j].ms) || !p.stages[j].ms ||
        !number(100, from) || !number(100, to)) return false;
    p.stages[j].from = from;
    p.stages[j].to = to;
  }
  if (!end()) return false;
  bank[slot] = p;
  defined |= 1UL << slot;
  return true;
}
bool notes(bool on) {
  uint8_t keys[BATCH], slots[BATCH], count = 0;
  char *token;
  while ((token = strtok(NULL, " \t"))) {
    uint16_t key, slot = 0;
    if (count == BATCH || !parseNumber(token, KEY_COUNT, key) || !key) return false;
    uint8_t i = key - 1, p = portOf(i);
    if (p >= 8 || !ready[p] || needsOff[p]) return false;
    if (on && (!number(SLOTS - 1, slot) || !(defined & (1UL << slot)))) return false;
    for (uint8_t j = 0; j < count; ++j) if (keys[j] == i) return false;
    keys[count] = i;
    slots[count++] = slot;
  }
  for (uint8_t j = 0; j < count; ++j) {
    if (!(on ? noteOn(keys[j], slots[j]) : noteOff(keys[j]))) {
      armed = false;
      stopAll();  // A partially applied chord must not remain powered after ERR.
      return false;
    }
  }
  return count != 0;
}
bool command(const char *cmd) {
  bool ok = false;
  if (!strcmp(cmd, "ARM")) ok = arm();
  else if (armed) {
    if (!strcmp(cmd, "PING")) ok = end();
    else if (!strcmp(cmd, "DEF")) ok = define();
    else if (!strcmp(cmd, "ON")) ok = notes(true);
    else if (!strcmp(cmd, "OFF")) ok = notes(false);
  }
  if (ok) contact = millis();
  return ok;
}
} // namespace envelope
