#include "solo.h"
#include <string.h>
#include <stdarg.h>

typedef struct {
    Link *link;
    unsigned next;
    Selection selection;  // Pending is zero until the first eligible reading.
    double start, readLimit;
    unsigned retries;
    bool closedHinge;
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

typedef enum { HINGE_OPEN, HINGE_CLOSED, HINGE_NO_REPLY, HINGE_ERROR } HingeState;

static HingeState controllerHinge(Session *s) {
    for (;;) {
        Reply r;
        if (!connected(s)) {
            say(s->link, "USB device changed or disconnected.\n");
            return HINGE_ERROR;
        }
        Result result = query(s, CONTROLLER_HINGE, &r);
        if (result == OK) return r.data[0] == 1 ? HINGE_OPEN : HINGE_CLOSED;
        if (result != TIMEOUT) {
            say(s->link, "Controller hinge request failed. Check the USB connection.\n");
            return HINGE_ERROR;
        }
        if (!s->retries) return HINGE_NO_REPLY;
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

bool confirmSelection(FILE *in, FILE *out, Selection value, bool closedHinge) {
    if (!eligible(value)) return false;
    char line[48], expected[48];
    if (closedHinge || !originalCase(value)) {
        fprintf(out, "No verified recovery for %02X %02X with these hinge readings. Type EXPERIMENTAL to continue, "
                     "or press Return to cancel > ", value.current, value.pending);
        fflush(out);
        if (!fgets(line, sizeof line, in) || strcmp(line, "EXPERIMENTAL\n")) return false;
    }
    if (closedHinge)
        snprintf(expected, sizeof expected, "CUPS OPEN CLEAR %02X %02X", value.current, value.pending);
    else
        snprintf(expected, sizeof expected, "CLEAR %s%02X", value.current == 0 ? "00 " : "", value.pending);
    fprintf(out, "Type %s to proceed once, or press Return to cancel > ", expected);
    fflush(out);
    size_t n = strlen(expected);
    return fgets(line, sizeof line, in) && !strncmp(line, expected, n) && line[n] == '\n';
}

// Measurements never set s->selection or qualify a device for repair. One
// version or status read per round, even when either hinge cannot be read.
static Outcome measureAudio(Session *s, double end, bool full) {
    Link *link = s->link;
    const unsigned targets[] = {50, 25, 100};
    const unsigned targetCount = full ? 3 : 1;
    unsigned hits[3] = {0}, attempts[3] = {0};
    unsigned opened = 0, closed = 0, missing = 0, late = 0;
    unsigned zeros = 0, ones = 0, audioMissing = 0, timed = 0;
    unsigned versions = 0, versionReads = 0, sinceStatus = 0;
    unsigned statusReads = 0, statusReplies = 0, statusMatches = 0;
    Selection first = {0};
    bool changed = false;
    double min = s->readLimit, max = 0;
    say(link, "Recording both hinge readings even if the controller reports closed. "
              "Diagnostic data only. Repair is disabled.\n");
    for (unsigned i = 0; i < (full ? 12u : 4u); i++) {
        waitUntil(s, now(s) + delays[i % 6]);
        if (now(s) >= end) break;
        Reply r;
        if (!connected(s)) {
            say(link, "USB device changed or disconnected.\n");
            return STOP;
        }
        Result result = query(s, CONTROLLER_HINGE, &r);
        if (result == TIMEOUT) {
            missing++;
            say(link, "%02u. Controller hinge timeout (%g s). State unknown.\n", i+1, s->readLimit);
        } else if (result == OK) {
            double elapsed = r.at - r.sent;
            if (elapsed < min) min = elapsed;
            if (elapsed > max) max = elapsed;
            if (elapsed > normalLimit) late++;
            if (r.data[0]) opened++; else closed++;
            say(link, "%02u. Controller reports %s in %.1f ms%s.\n", i+1,
                r.data[0] ? "open (01)" : "closed (00)", elapsed*1000,
                elapsed > normalLimit ? " (late)" : "");
        } else {
            say(link, "Controller hinge request failed. Check the USB connection.\n");
            return STOP;
        }

        // Confirm the audio build before requesting the read-only DE 00 status.
        bool status = versions && (!statusReads || sinceStatus >= targetCount);
        Request req = status ? TRANSFER_STATUS : AUDIO_VERSION;
        waitUntil(s, now(s) + .38);
        if (!connected(s)) {
            say(link, "USB device changed or disconnected.\n");
            return STOP;
        }
        result = query(s, AUDIO_HINGE, &r);
        if (result != OK && result != TIMEOUT) return STOP;
        bool zero = result == OK && r.data[0] == 0;
        unsigned slot = timed % targetCount;
        if (zero) {
            zeros++;
            double cue = r.at;
            unsigned target = status ? 50 : targets[slot];
            if (!status) { timed++; attempts[slot]++; }
            waitUntil(s, cue + target / 1000.0);
            result = timedQuery(s, req, cue, target, &r);
            say(link, "    Audio hinge 00. %s read %.1f ms later (target %u ms) ",
                status ? "Status" : "Version", (r.sent-cue)*1000, target);
        } else {
            // A timeout or 01 is never a timing cue. Keep direct reads separate.
            bool timeout = result == TIMEOUT;
            if (timeout) audioMissing++; else ones++;
            if (!connected(s)) {
                say(link, "USB device changed or disconnected.\n");
                return STOP;
            }
            result = query(s, req, &r);
            say(link, "    Audio hinge %s. Direct %s read ",
                timeout ? "timeout" : "01", status ? "status" : "version");
        }
        if (result != TIMEOUT && result != OK) {
            say(link, "failed.\n");
            return STOP;
        }
        if (status) {
            statusReads++;
            sinceStatus = 0;
            if (result == TIMEOUT) {
                say(link, "timed out.\n");
            } else {
                say(link, "received a reply.\n");
                statusReplies++;
                if (expectedTransferStatus(link, &r)) statusMatches++;
            }
            continue;
        }

        versionReads++;
        sinceStatus++;
        if (result == TIMEOUT) {
            say(link, "timed out.\n");
            continue;
        }
        if (!audioMatches(&r)) {
            say(link, "returned an unsupported audio build.\n");
            return STOP;
        }
        Selection pair = {r.data[24], r.data[25]};
        if (!versions) first = pair;
        if (first.current != pair.current || first.pending != pair.pending) changed = true;
        versions++;
        if (zero) hits[slot]++;
        say(link, "returned 4A394 %02X %02X.\n", pair.current, pair.pending);
    }
    say(link, "Controller hinge checks recorded %u open, %u closed, %u timeouts and %u replies beyond 1.85 s.\n",
        opened, closed, missing, late);
    if (opened + closed) say(link, "Controller replies took %.1f to %.1f ms.\n", min*1000, max*1000);
    say(link, "Audio hinge checks recorded %u zeros, %u ones and %u timeouts.\n",
        zeros, ones, audioMissing);
    say(link, "Audio 4A394 replies %u/%u.\n", versions, versionReads);
    if (changed) say(link, "The observed current or pending selection changed between readings.\n");
    else if (versions)
        say(link, "Observed current/pending %02X %02X on %u replies.\n", first.current, first.pending, versions);
    if (statusReads)
        say(link, "Update status replies %u/%u. %u matched the 11 reference fields.\n",
            statusReplies, statusReads, statusMatches);
    else
        say(link, "No update status sample. This requires a 4A394 reply and a separate round.\n");
    if (timed) {
        say(link, "Version replies per attempt after audio 00\n");
        for (unsigned i = 0; i < targetCount; i++) {
            say(link, "    %u ms target   ", targets[i]);
            if (attempts[i]) say(link, "%u/%u\n", hits[i], attempts[i]);
            else say(link, "no samples\n");
        }
    } else {
        say(link, "No timed version samples after audio 00.\n");
    }
    if (!opened) {
        say(link, "No confirmed open reading. Repair remains blocked.\n");
        return STOP;
    }
    say(link, "Diagnostic observations only. No repair eligibility established.\n");
    return SUCCESS;
}

Outcome runDiagnostics(Link *link) {
    Session s = {.link=link, .next=0x20, .start=link->now(link->context), .readLimit=5.0};
    say(link, "Read-only USB test. Keep both cups unfolded for up to about 90 seconds.\n"
              "Waiting up to 5 s per read. The normal read limit is 1.85 s.\n");
    if (!controllerMatches(&s)) {
        say(link, "Could not verify controller 1.9.12 on the same device.\n");
        return STOP;
    }
    say(link, "Controller 1.9.12 verified.\n");
    return measureAudio(&s, now(&s) + 75, true);
}

// Bound each experimental read by the remaining sampling or status window.
static bool timeForRead(Session *s, double end) {
    if (!s->closedHinge) return true;
    double left = end - now(s);
    s->readLimit = left < normalLimit ? left : normalLimit;
    return left > 0;
}

// Use fresh replies on every round. A timeout is never a closed reading.
typedef enum { CHECK_ONLY, BEFORE_APPROVAL, AFTER_APPROVAL } Inspection;
static Outcome inspect(Session *s, Inspection phase, double *cue) {
    Link *link = s->link;
    s->readLimit = normalLimit;
    if (!controllerMatches(s)) {
        say(link, "Could not verify controller 1.9.12 on the same device.\n");
        return STOP;
    }
    say(link, "Controller 1.9.12 verified. Keep both cups unfolded.\n");
    bool finalCheck = phase == AFTER_APPROVAL;
    unsigned matches = 0, stable = 0;
    const unsigned required = finalCheck ? 1 : 2;
    double end = now(s) + 75.0, statusAt = 0;
    bool statusChecked = false;
    unsigned i;
    for (i = 0; i < 26 && now(s) < end; i++) {
        if (statusChecked && now(s) - statusAt > 20.0) {
            say(link, "Update status expired before a fresh startup reply.\n");
            return STOP;
        }
        if (i && i % 5 == 0) say(link, "Still sampling the audio chip...\n");
        double next = now(s) + delays[i % 6];
        if (s->closedHinge && next >= end) break;
        waitUntil(s, next);
        if (!timeForRead(s, end)) break;
        HingeState state = controllerHinge(s);
        if (s->closedHinge) {
            if (state == HINGE_NO_REPLY) {
                say(link, "Controller hinge timed out. Skipping this round.\n");
                continue;
            }
            if (state == HINGE_OPEN) say(link, "Controller reports open. Stop and use the regular check.\n");
            if (state != HINGE_CLOSED) return STOP;
        } else if (state != HINGE_OPEN) {
            if (state == HINGE_NO_REPLY)
                say(link, "Controller hinge timed out after 1.85 s. Hinge state unknown. Run --diagnose.\n");
            if (state == HINGE_CLOSED)
                say(link, "Controller reports closed (00). Fully unfold both cups. "
                          "If already open, run --diagnose.\n");
            if (state != HINGE_ERROR && phase == CHECK_ONLY) {
                if (measureAudio(s, end, false) == SUCCESS)
                    say(link, "Hinge state was unconfirmed during the check. Repair remains blocked.\n");
            }
            return STOP;
        }
        waitUntil(s, now(s) + .38);
        if (!timeForRead(s, end)) break;
        Reply hinge;
        double start = now(s);
        Result result = query(s, AUDIO_HINGE, &hinge);
        if (result == TIMEOUT) {
            if (s->closedHinge) say(link, "Audio hinge timed out. Skipping this round.\n");
            stable = 0;
            continue;
        }
        if (result != OK) return STOP;
        bool zero = hinge.data[0] == 0;
        if (s->closedHinge && !zero) {
            say(link, "Audio chip reports open. The closed hinge readings no longer match.\n");
            return STOP;
        }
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
        if (!timeForRead(s, end)) break;
        if (zero && matches == required) {
            Reply status;
            result = timedQuery(s, TRANSFER_STATUS, hinge.at, 50, &status);
            if (result == TIMEOUT && s->closedHinge) {
                say(link, "Update status timed out. Skipping this round.\n");
                continue;
            }
            if (result != OK || !expectedTransferStatus(link, &status)) {
                say(link, "Update status is missing or different. Leave the update state alone.\n");
                return STOP;
            }
            say(link, "Update status matches the recorded case.\n");
            if (!finalCheck) return MATCH;
            statusAt = status.at;
            statusChecked = true;
            if (s->closedHinge && statusAt + 20.0 < end) end = statusAt + 20.0;
            continue; // Use a new zero for the one allowed change.
        }

        Reply version;
        result = zero ? timedQuery(s, AUDIO_VERSION, hinge.at, 50, &version)
                      : query(s, AUDIO_VERSION, &version);
        if (result == TIMEOUT && zero) {
            if (s->closedHinge) say(link, "Audio version timed out. Skipping this round.\n");
            continue;
        }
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
    if (!s->closedHinge)
        say(link, "Could not capture enough startup replies. The diagnosis is inconclusive.\n");
    else if (statusChecked)
        say(link, "No fresh hinge pair before the update status deadline.\n");
    else if (i == 26)
        say(link, "Inconclusive after 26 rounds. Too few usable replies.\n");
    else
        say(link, "The 75-second sampling period ended. Too few usable replies.\n");
    return STOP;
}

static bool verify(Session *s) {
    Link *link = s->link;
    s->readLimit = normalLimit;
    if (!controllerMatches(s)) return false;
    // In the opt-in case, still collect version readings on closed replies.
    // Full verification always requires normal open readings and timing.
    bool normal = true;
    for (unsigned i = 0; i < 4; i++) {
        waitUntil(s, now(s) + 1.4);
        HingeState state = controllerHinge(s);
        if (state == HINGE_NO_REPLY) {
            say(link, "Controller hinge timed out during verification.\n");
            return false;
        }
        if (state == HINGE_CLOSED) {
            if (!s->closedHinge) {
                say(link, "Controller reports closed during verification.\n");
                return false;
            }
            normal = false;
        } else if (state != HINGE_OPEN) return false;
        Reply hinge, version;
        double start = now(s);
        if (query(s, AUDIO_HINGE, &hinge) != OK) return false;
        if (hinge.data[0] != 1 || hinge.at - start > .090) {
            if (!s->closedHinge) return false;
            normal = false;
        }
        if (i == 0) continue;
        waitUntil(s, hinge.at + .050);
        start = now(s);
        Result result = hinge.data[0] ? query(s, AUDIO_VERSION, &version)
                                     : timedQuery(s, AUDIO_VERSION, hinge.at, 50, &version);
        if (result != OK || !audioMatches(&version)) return false;
        printVersion(link, &version);
        if (version.data[24] != s->selection.current) {
            say(link, "Active slot changed from %02X to %02X.\n",
                    s->selection.current, version.data[24]);
            return false;
        }
        if (version.data[25] != 0xff) return false;
        if (version.at - start > .090) {
            if (!s->closedHinge) return false;
            normal = false;
        }
    }
    if (!connected(s)) return false;
    if (!normal)
        say(link, "Three %02X FF readings. The pending value reads as cleared, "
                  "but the open hinge or timing checks failed.\n", s->selection.current);
    return normal;
}

Outcome runSession(Link *link, bool repair, bool closedHinge) {
    Session s = {.link=link, .next=0x20, .start=link->now(link->context),
                 .readLimit=normalLimit, .retries=repair || closedHinge ? 0 : 2,
                 .closedHinge=closedHinge};
    double cue = 0;
    if (closedHinge)
        say(link, "Experimental hinge check. Both chips must report closed (00) while physically unfolded.\n"
                  "Incomplete rounds are skipped. Sampling for up to 75 seconds per check.\n");
    say(link, "Checking for one specific Solo Pro startup fault. This can take 75 seconds.\n");
    Outcome result = inspect(&s, repair ? BEFORE_APPROVAL : CHECK_ONLY, &cue);
    if (result != MATCH) return result;

    bool exact = !closedHinge && originalCase(s.selection);
    if (exact) {
        say(link, "Matched the 01 AE case twice during startup.\n");
    } else {
        say(link, "Potential match. Read %02X %02X twice during startup.\n"
                     "Experimental. Only 01 AE with the controller reporting open has a confirmed recovery.\n",
                s.selection.current, s.selection.pending);
        if (s.selection.current == 0)
            say(link, "We have not verified whether slot 00 stays active across a restart.\n");
    }
    if (!repair) {
        say(link, "If pairing fails with repeating taps, review the risks in README.md before --repair%s.\n",
                  closedHinge ? " --closed-hinge" : "");
        return exact ? MATCH : POSSIBLE;
    }
    say(link, "\nOnly continue for non-pairing Solo Pro headphones with repeating taps.\n"
          "Do not continue if an update is in progress or another tool is using them.\n"
          "One experimental USB request will change saved update and retry state.\n"
          "It may interrupt an update or leave the headphones unusable. There is no undo.\n"
          "Keep the cable connected until this tool finishes.\n");
    if (closedHinge)
        say(link, "Both chips report closed. Only continue if both cups are physically unfolded "
                  "and will stay that way. A hinge fault could still prevent pairing after cleanup.\n");
    if (!link->confirm(link->context, s.selection, closedHinge)) return CANCELED;

    say(link, "Repeating the checks on the same device. Waiting for a fresh startup reply.\n");
    result = inspect(&s, AFTER_APPROVAL, &cue);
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
