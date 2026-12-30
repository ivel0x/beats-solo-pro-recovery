#include "solo.h"
#include <string.h>
#include <stdarg.h>

typedef struct {
    Link *link;
    unsigned next;
    Selection selection;  // Pending is zero until the first eligible reading.
    double start, readLimit;
    unsigned retries;
} Session;

static const double normalLimit = 1.85;
static const double delays[] = {.90, 1.40, 1.65, .73, 1.26, .95};

static const uint8_t controllerBuild[] = {1,0,9,0,0,0,0,0,0,0,12,0};
static const uint8_t audioBuild[] = {40,0,192,150,51,179,149,55,4,0,181,0};

static double now(Session *s) { return s->link->now(s->link->context); }
static bool connected(Session *s) { return s->link->connected(s->link->context); }
static void waitUntil(Session *s, double t) { s->link->waitUntil(s->link->context, t); }

static bool audioMatches(const Reply *r) {
    return memcmp(r->data, audioBuild, sizeof audioBuild) == 0;
}

void say(Link *link, const char *format, ...) {
    va_list args;
    va_start(args, format);
    vfprintf(link->out, format, args);
    va_end(args);
    if (link->report) {
        va_start(args, format);
        vfprintf(link->report, format, args);
        va_end(args);
    }
}

// Record only selected fields after each exchange. Never dump raw USB data.
static Result exchangeReport(Session *s, Request req, uint8_t seq, double cue,
                             unsigned target, Reply *r) {
    Link *link = s->link;
    double timeout = req == CLEAR_PENDING ? 3.0 : s->readLimit;
    *r = (Reply){.sent = now(s)};
    Result result = link->exchange(link->context, req, seq, cue, timeout, r);
    FILE *out = link->report;
    if (out) {
        static const char *names[] = {"controller_version", "controller_hinge", "audio_hinge",
                                      "audio_version", "update_status", "cleanup"};
        static const char *results[] = {"ok","timeout","failed","blocked"};
        double end = result == OK ? r->at : now(s);
        fprintf(out, "+%.3fs seq=%02X %s %s elapsed_ms=%.2f",
                r->sent - s->start, seq, names[req], results[result], (end - r->sent)*1000);
        if (target) fprintf(out, " target_ms=%u after_zero_ms=%.2f", target, (r->sent-cue)*1000);
        if (result == OK && (req == CONTROLLER_HINGE || req == AUDIO_HINGE))
            fprintf(out, " value=%02X", r->data[0]);
        if (result == OK && req == AUDIO_VERSION && audioMatches(r))
            fprintf(out, " 4A394 current=%02X pending=%02X", r->data[24], r->data[25]);
        fputc('\n', out);
    }
    return result;
}

static Result timedQuery(Session *s, Request req, double cue, unsigned target, Reply *r) {
    if (req == CLEAR_PENDING) return FAILED;
    if (++s->next == CLEAR_SEQUENCE) s->next++;
    if (s->next > 255) return FAILED;
    return exchangeReport(s, req, (uint8_t)s->next, cue, target, r);
}

static Result query(Session *s, Request req, Reply *r) {
    return timedQuery(s, req, 0, 0, r);
}

static bool controllerMatches(Session *s) {
    Reply r;
    return connected(s) && query(s, CONTROLLER_VERSION, &r) == OK &&
           memcmp(r.data, controllerBuild, sizeof controllerBuild) == 0;
}

static bool openHinge(Session *s) {
    for (;;) {
        Reply r;
        if (!connected(s)) {
            say(s->link, "USB device changed or disconnected.\n");
            return false;
        }
        Result result = query(s, CONTROLLER_HINGE, &r);
        if (result == OK) {
            if (r.data[0] == 1) return true;
            say(s->link, "Controller reports closed (00). Fully unfold both cups. "
                         "If already open, run --diagnose.\n");
            return false;
        }
        if (result != TIMEOUT) {
            say(s->link, "Controller hinge request failed. Check the USB connection.\n");
            return false;
        }
        if (!s->retries) {
            say(s->link, "Controller hinge timed out after 1.85 s. Hinge state unknown. Run --diagnose.\n");
            return false;
        }
        s->retries--;
        say(s->link, "Controller hinge timed out after 1.85 s. Retrying the read.\n");
        waitUntil(s, now(s) + .25);
    }
}

static bool expectedTransferStatus(Link *link, const Reply *r) {
    // Only the selected offsets were retained in the original trace.
    // This is an empirical match, not a guarantee there is no active update.
    static const struct { unsigned offset, expected; } fields[] = {
        {0,0xde}, {1,0}, {2,0}, {17,0}, {18,0}, {19,0}, {20,0},
        {21,0xff}, {22,0}, {23,0}, {24,0}
    };
    bool matches = true;
    say(link, "Update status (offset=value)");
    for (size_t i = 0; i < sizeof fields / sizeof fields[0]; i++) {
        unsigned offset = fields[i].offset;
        say(link, " %u=%02X", offset, r->data[offset]);
        if (r->data[offset] != fields[i].expected) {
            say(link, " (expected %02X)", fields[i].expected);
            matches = false;
        }
    }
    say(link, "\n");
    return matches;
}

static void printVersion(Link *link, const Reply *r) {
    say(link, "Audio 4A394   current 0x%02X   pending 0x%02X\n", r->data[24], r->data[25]);
}

static bool eligible(Selection value) {
    return value.current <= 1 && value.pending >= 0x02 && value.pending <= 0xfe;
}

static bool originalCase(Selection value) {
    return value.current == 1 && value.pending == 0xae;
}

bool confirmSelection(FILE *in, FILE *out, Selection value) {
    if (!eligible(value)) return false;
    char line[48], expected[16];
    if (!originalCase(value)) {
        fprintf(out, "No verified recovery for %02X %02X. Type EXPERIMENTAL to continue, "
                     "or press Return to cancel > ", value.current, value.pending);
        fflush(out);
        if (!fgets(line, sizeof line, in) || strcmp(line, "EXPERIMENTAL\n")) return false;
    }
    // Preserve slot 01's existing prompts. Slot 00 requires both bytes.
    const char *slot = value.current == 0 ? "00 " : "";
    snprintf(expected, sizeof expected, "CLEAR %s%02X\n", slot, value.pending);
    fprintf(out, "Type CLEAR %s%02X to proceed once, or press Return to cancel > ", slot, value.pending);
    fflush(out);
    return fgets(line, sizeof line, in) && !strcmp(line, expected);
}

// Independent measurements. Only the read-only query helpers are reachable here.
Outcome runDiagnostics(Link *link) {
    Session s = {.link=link, .next=0x20, .start=link->now(link->context), .readLimit=5.0};
    say(link, "Read-only USB timing test. Keep both cups unfolded for up to about 90 seconds.\n"
              "Waiting up to 5 s per read. The normal read limit is 1.85 s.\n");
    if (!controllerMatches(&s)) {
        say(link, "Could not verify controller 1.9.12 on the same device.\n");
        return STOP;
    }
    say(link, "Controller 1.9.12 verified.\n");
    const unsigned targets[] = {50, 25, 100};
    unsigned hits[3] = {0}, attempts[3] = {0};
    unsigned opened = 0, closed = 0, missing = 0, late = 0, zeros = 0, audioMissing = 0;
    double end = now(&s) + 75, min = s.readLimit, max = 0;
    for (unsigned i = 0; i < 12; i++) {
        waitUntil(&s, now(&s) + delays[i % 6]);
        if (now(&s) >= end) break;
        Reply r;
        if (!connected(&s)) {
            say(link, "USB device changed or disconnected.\n");
            return STOP;
        }
        Result result = query(&s, CONTROLLER_HINGE, &r);
        if (result == TIMEOUT) {
            missing++;
            say(link, "%02u. Controller hinge timeout (5 s). State unknown.\n", i+1);
            continue;
        }
        if (result != OK) {
            say(link, "Controller hinge request failed. Check the USB connection.\n");
            return STOP;
        }
        double elapsed = r.at - r.sent;
        if (elapsed < min) min = elapsed;
        if (elapsed > max) max = elapsed;
        if (elapsed > normalLimit) late++;
        say(link, "%02u. Controller reports %s in %.1f ms%s.\n", i+1,
            r.data[0] ? "open (01)" : "closed (00)", elapsed*1000, elapsed > normalLimit ? " (late)" : "");
        if (!r.data[0]) { closed++; continue; }
        opened++;
        waitUntil(&s, now(&s) + .38);
        if (!connected(&s)) {
            say(link, "USB device changed or disconnected.\n");
            return STOP;
        }
        result = query(&s, AUDIO_HINGE, &r);
        if (result == TIMEOUT) {
            audioMissing++;
            say(link, "    Audio hinge timeout.\n");
            continue;
        }
        if (result != OK) return STOP;
        if (r.data[0]) { say(link, "    Audio hinge 01.\n"); continue; }

        // Use one fresh audio zero per target. Never carry the timing into repair.
        double cue = r.at;
        unsigned slot = zeros++ % 3, target = targets[slot];
        waitUntil(&s, cue + target / 1000.0);
        result = timedQuery(&s, AUDIO_VERSION, cue, target, &r);
        if (result != TIMEOUT && result != OK) return STOP;
        attempts[slot]++;
        say(link, "    Audio hinge 00. Version read %.1f ms later (target %u ms) returned ",
            (r.sent-cue)*1000, target);
        if (result == TIMEOUT) {
            say(link, "timeout.\n");
        } else if (!audioMatches(&r)) {
            say(link, "an unsupported audio build.\n");
            return STOP;
        } else {
            hits[slot]++;
            say(link, "4A394 %02X %02X.\n", r.data[24], r.data[25]);
        }
    }
    say(link, "Controller hinge checks recorded %u open, %u closed, %u timeouts and %u replies beyond 1.85 s.\n",
        opened, closed, missing, late);
    if (opened + closed) say(link, "Controller replies took %.1f to %.1f ms.\n", min*1000, max*1000);
    if (!opened) {
        say(link, "No confirmed open reading. Skipped all audio requests.\n");
        return STOP;
    }
    say(link, "Audio hinge checks recorded %u zeros, %u ones and %u timeouts.\n",
        zeros, opened-zeros-audioMissing, audioMissing);
    if (zeros) {
        say(link, "Version replies per attempt after audio 00\n");
        for (unsigned i = 0; i < 3; i++) {
            say(link, "    %u ms target   ", targets[i]);
            if (attempts[i]) say(link, "%u/%u\n", hits[i], attempts[i]);
            else say(link, "no samples\n");
        }
    } else {
        say(link, "No audio 00 readings. No version timing comparison was possible.\n");
    }
    say(link, "Timing samples only. Run a separate --check for a diagnosis.\n");
    return SUCCESS;
}

// Watch several independent startup windows. A zero is useful only if
// the USB controller still sees the cups open. A timeout is never a zero.
static Outcome inspect(Session *s, bool finalCheck, double *cue) {
    Link *link = s->link;
    if (!controllerMatches(s)) {
        say(link, "Could not verify controller 1.9.12 on the same device.\n");
        return STOP;
    }
    say(link, "Controller 1.9.12 verified. Keep both cups unfolded.\n");
    unsigned matches = 0, stable = 0;
    const unsigned required = finalCheck ? 1 : 2;
    double end = now(s) + 75.0, statusAt = 0;
    bool statusChecked = false;
    for (unsigned i = 0; i < 26 && now(s) < end; i++) {
        if (statusChecked && now(s) - statusAt > 20.0) {
            say(link, "Update status expired before a fresh startup reply.\n");
            return STOP;
        }
        if (i && i % 5 == 0) say(link, "Still sampling the audio chip...\n");
        waitUntil(s, now(s) + delays[i % 6]);
        if (!openHinge(s)) return STOP;
        waitUntil(s, now(s) + .38);
        Reply hinge;
        double start = now(s);
        Result result = query(s, AUDIO_HINGE, &hinge);
        if (result == TIMEOUT) { stable = 0; continue; }
        if (result != OK) return STOP;
        bool zero = hinge.data[0] == 0;
        stable = !zero && hinge.at - start < .090 ? stable + 1 : 0;
        if (!zero && stable < 2) continue;

        // A responsive headset can report a normal version without a zero.
        // This route can never qualify a device for a change.
        if (zero && statusChecked) {
            if (now(s) - statusAt > 20.0 || now(s) >= end) return STOP;
            *cue = hinge.at;
            return MATCH;
        }
        waitUntil(s, hinge.at + .050);
        if (zero && matches == required) {
            Reply status;
            if (timedQuery(s, TRANSFER_STATUS, hinge.at, 50, &status) != OK || !expectedTransferStatus(link, &status)) {
                say(link, "Update status is missing or different. Leave the update state alone.\n");
                return STOP;
            }
            say(link, "Update status matches the recorded case.\n");
            if (!finalCheck) return MATCH;
            statusAt = status.at;
            statusChecked = true;
            continue; // Use a new zero for the one allowed change.
        }

        Reply version;
        result = timedQuery(s, AUDIO_VERSION, hinge.at, zero ? 50 : 0, &version);
        if (result == TIMEOUT && zero) continue;
        if (result != OK || !audioMatches(&version)) {
            say(link, "Could not verify audio build 4A394.\n");
            return STOP;
        }
        printVersion(link, &version);
        Selection value = {version.data[24], version.data[25]};
        if (s->selection.pending && (value.current != s->selection.current ||
                                     value.pending != s->selection.pending)) {
            say(link, "Selection changed from %02X %02X to %02X %02X. Stopping.\n",
                    s->selection.current, s->selection.pending, value.current, value.pending);
            return STOP;
        }
        if (value.pending == 0xff && value.current <= 1) {
            say(link, "No firmware selection pending. This repair does not apply.\n");
            return SUCCESS;
        }
        if (!eligible(value) || !zero) {
            say(link, "Requires current 00 or 01, pending 02-FE and the startup pattern.\n");
            return STOP;
        }
        if (!s->selection.pending) s->selection = value;
        matches++;
    }
    say(link, "Could not capture enough startup replies. The diagnosis is inconclusive.\n");
    return STOP;
}

static bool verify(Session *s) {
    Link *link = s->link;
    if (!controllerMatches(s)) return false;
    // As in the successful trace, wait for two quick open replies before
    // the first post-cleanup version request.
    for (unsigned i = 0; i < 4; i++) {
        waitUntil(s, now(s) + 1.4);
        if (!openHinge(s)) return false;
        Reply hinge, version;
        double start = now(s);
        if (query(s, AUDIO_HINGE, &hinge) != OK || hinge.data[0] != 1 ||
            hinge.at - start > .090) return false;
        if (i == 0) continue;
        waitUntil(s, hinge.at + .050);
        start = now(s);
        if (query(s, AUDIO_VERSION, &version) != OK || !audioMatches(&version)) return false;
        printVersion(link, &version);
        if (version.data[24] != s->selection.current) {
            say(link, "Active slot changed from %02X to %02X.\n",
                    s->selection.current, version.data[24]);
            return false;
        }
        if (version.data[25] != 0xff || version.at - start > .090) return false;
    }
    return connected(s);
}

Outcome runSession(Link *link, bool repair) {
    Session s = {.link=link, .next=0x20, .start=link->now(link->context),
                 .readLimit=normalLimit, .retries=repair ? 0 : 2};
    double cue = 0;
    say(link, "Checking for one specific Solo Pro startup fault. This can take 75 seconds.\n");
    Outcome result = inspect(&s, false, &cue);
    if (result != MATCH) return result;

    bool exact = originalCase(s.selection);
    if (exact) {
        say(link, "Matched the 01 AE case twice during startup.\n");
    } else {
        say(link, "Potential match. Read %02X %02X twice during startup.\n"
                     "Experimental. Only 01 AE has a confirmed recovery.\n",
                s.selection.current, s.selection.pending);
        if (s.selection.current == 0)
            say(link, "We have not verified whether slot 00 stays active across a restart.\n");
    }
    if (!repair) {
        say(link, "If pairing fails with repeating taps, review the risks in README.md before --repair.\n");
        return exact ? MATCH : POSSIBLE;
    }
    say(link, "\nOnly continue for non-pairing Solo Pro headphones with repeating taps.\n"
          "Do not continue if an update is in progress or another tool is using them.\n"
          "One experimental USB request will change saved update and retry state.\n"
          "It may interrupt an update or leave the headphones unusable. There is no undo.\n"
          "Keep the cable connected until this tool finishes.\n");
    if (!link->confirm(link->context, s.selection)) return CANCELED;

    say(link, "Repeating the checks on the same device. Waiting for a fresh startup reply.\n");
    result = inspect(&s, true, &cue);
    if (result != MATCH) return result;
    waitUntil(&s, cue + .050);
    if (!connected(&s) || now(&s) - cue < .046 || now(&s) - cue > .081) {
        say(link, "Lost the device or missed the timing window.\n");
        return STOP;
    }

    // There is deliberately no retry path after this call, even on timeout.
    Reply ack;
    Result sent = exchangeReport(&s, CLEAR_PENDING, CLEAR_SEQUENCE, cue, 50, &ack);
    if (sent == LATE) {
        say(link, "Lost the device or missed the timing window. No cleanup sent.\n");
        return STOP;
    }
    bool accepted = sent == OK && ack.data[0] == 0xde;
    say(link, accepted ? "One cleanup acknowledged. Checking the result...\n" :
                     "No valid cleanup acknowledgment. No retry. Checking the result...\n");
    waitUntil(&s, now(&s) + 9.0);
    bool verified = verify(&s);
    if (verified && accepted) {
        say(link, "USB verification passed. Four open readings and three %02X FF replies.\n"
                     "Unplug, fold for 10 seconds, reopen, then check Bluetooth pairing and playback.\n",
                s.selection.current);
        return SUCCESS;
    }
    if (verified) say(link, "The three reads now show %02X FF, but receipt was uncertain.\n",
                          s.selection.current);
    say(link, "Could not fully verify the change. Do not repeat the repair.\n"
          "Check pairing and playback. Use only read-only checks from here.\n");
    return UNCERTAIN;
}
