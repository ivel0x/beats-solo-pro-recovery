#include "solo.h"
#include <string.h>

typedef struct {
    Link *link;
    unsigned next;
    Selection selection;  // Pending is zero until the first eligible reading.
} Session;

static const uint8_t controllerBuild[] = {1,0,9,0,0,0,0,0,0,0,12,0};
static const uint8_t audioBuild[] = {40,0,192,150,51,179,149,55,4,0,181,0};

static double now(Session *s) { return s->link->now(s->link->context); }
static bool connected(Session *s) { return s->link->connected(s->link->context); }
static void waitUntil(Session *s, double t) { s->link->waitUntil(s->link->context, t); }

static Result query(Session *s, Request req, Reply *r) {
    if (req == CLEAR_PENDING) return FAILED;
    if (++s->next == CLEAR_SEQUENCE) s->next++;
    if (s->next > 255) return FAILED;
    return s->link->exchange(s->link->context, req, (uint8_t)s->next, 0, r);
}

static bool controllerMatches(Session *s) {
    Reply r;
    return connected(s) && query(s, CONTROLLER_VERSION, &r) == OK &&
           memcmp(r.data, controllerBuild, sizeof controllerBuild) == 0;
}

static bool openHinge(Session *s) {
    Reply r;
    return connected(s) && query(s, CONTROLLER_HINGE, &r) == OK && r.data[0] == 1;
}

static bool expectedTransferStatus(FILE *out, const Reply *r) {
    // Only the selected offsets were retained in the original trace.
    // This is an empirical match, not a guarantee there is no active update.
    static const struct { unsigned offset, expected; } fields[] = {
        {0,0xde}, {1,0}, {2,0}, {17,0}, {18,0}, {19,0}, {20,0},
        {21,0xff}, {22,0}, {23,0}, {24,0}
    };
    bool matches = true;
    fputs("Update status (offset=value)", out);
    for (size_t i = 0; i < sizeof fields / sizeof fields[0]; i++) {
        unsigned offset = fields[i].offset;
        fprintf(out, " %u=%02X", offset, r->data[offset]);
        if (r->data[offset] != fields[i].expected) {
            fprintf(out, " (expected %02X)", fields[i].expected);
            matches = false;
        }
    }
    fputc('\n', out);
    return matches;
}

static bool audioMatches(const Reply *r) {
    return memcmp(r->data, audioBuild, sizeof audioBuild) == 0;
}

static void printVersion(FILE *out, const Reply *r) {
    fprintf(out, "Audio 4A394   current 0x%02X   pending 0x%02X\n", r->data[24], r->data[25]);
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

// Watch several independent startup windows. A zero is useful only if
// the USB controller still sees the cups open. A timeout is never a zero.
static Outcome inspect(Session *s, bool finalCheck, double *cue) {
    FILE *out = s->link->out;
    if (!controllerMatches(s)) {
        fputs("Could not verify controller 1.9.12 on the same device.\n", out);
        return STOP;
    }
    fputs("Controller 1.9.12 verified. Keep both cups unfolded.\n", out);
    unsigned matches = 0, stable = 0;
    const unsigned required = finalCheck ? 1 : 2;
    const double delays[] = {.90, 1.40, 1.65, .73, 1.26, .95};
    double end = now(s) + 75.0, statusAt = 0;
    bool statusChecked = false;
    for (unsigned i = 0; i < 26 && now(s) < end; i++) {
        if (statusChecked && now(s) - statusAt > 20.0) {
            fputs("Update status expired before a fresh startup reply.\n", out);
            return STOP;
        }
        if (i && i % 5 == 0) fputs("Still sampling the audio chip...\n", out);
        waitUntil(s, now(s) + delays[i % 6]);
        if (!openHinge(s)) {
            fputs("Controller lost or both cups are not confirmed open.\n", out);
            return STOP;
        }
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
            if (query(s, TRANSFER_STATUS, &status) != OK || !expectedTransferStatus(out, &status)) {
                fputs("Update status is missing or different. Leave the update state alone.\n", out);
                return STOP;
            }
            fputs("Update status matches the recorded case.\n", out);
            if (!finalCheck) return MATCH;
            statusAt = status.at;
            statusChecked = true;
            continue; // Use a new zero for the one allowed change.
        }

        Reply version;
        result = query(s, AUDIO_VERSION, &version);
        if (result == TIMEOUT && zero) continue;
        if (result != OK || !audioMatches(&version)) {
            fputs("Could not verify audio build 4A394.\n", out);
            return STOP;
        }
        printVersion(out, &version);
        Selection value = {version.data[24], version.data[25]};
        if (s->selection.pending && (value.current != s->selection.current ||
                                     value.pending != s->selection.pending)) {
            fprintf(out, "Selection changed from %02X %02X to %02X %02X. Stopping.\n",
                    s->selection.current, s->selection.pending, value.current, value.pending);
            return STOP;
        }
        if (value.pending == 0xff && value.current <= 1) {
            fputs("No firmware selection pending. This repair does not apply.\n", out);
            return SUCCESS;
        }
        if (!eligible(value) || !zero) {
            fputs("Requires current 00 or 01, pending 02-FE and the startup pattern.\n", out);
            return STOP;
        }
        if (!s->selection.pending) s->selection = value;
        matches++;
    }
    fputs("Could not capture enough startup replies. The diagnosis is inconclusive.\n", out);
    return STOP;
}

static bool verify(Session *s) {
    FILE *out = s->link->out;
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
        printVersion(out, &version);
        if (version.data[24] != s->selection.current) {
            fprintf(out, "Active slot changed from %02X to %02X.\n",
                    s->selection.current, version.data[24]);
            return false;
        }
        if (version.data[25] != 0xff || version.at - start > .090) return false;
    }
    return connected(s);
}

Outcome runSession(Link *link, bool repair) {
    Session s = {.link=link, .next=0x20};
    FILE *out = link->out;
    double cue = 0;
    fputs("Checking for one specific Solo Pro startup fault. This can take 75 seconds.\n", out);
    Outcome result = inspect(&s, false, &cue);
    if (result != MATCH) return result;

    bool exact = originalCase(s.selection);
    if (exact) {
        fputs("Matched the 01 AE case twice during startup.\n", out);
    } else {
        fprintf(out, "Potential match. Read %02X %02X twice during startup.\n"
                     "Experimental. Only 01 AE has a confirmed recovery.\n",
                s.selection.current, s.selection.pending);
        if (s.selection.current == 0)
            fputs("We have not verified whether slot 00 stays active across a restart.\n", out);
    }
    if (!repair) {
        fputs("If pairing fails with repeating taps, review the risks in README.md before --repair.\n", out);
        return exact ? MATCH : POSSIBLE;
    }
    fputs("\nOnly continue for non-pairing Solo Pro headphones with repeating taps.\n"
          "Do not continue if an update is in progress or another tool is using them.\n"
          "One experimental USB request will change saved update and retry state.\n"
          "It may interrupt an update or leave the headphones unusable. There is no undo.\n"
          "Keep the cable connected until this tool finishes.\n", out);
    if (!link->confirm(link->context, s.selection)) return CANCELED;

    fputs("Repeating the checks on the same device. Waiting for a fresh startup reply.\n", out);
    result = inspect(&s, true, &cue);
    if (result != MATCH) return result;
    waitUntil(&s, cue + .050);
    if (!connected(&s) || now(&s) - cue < .046 || now(&s) - cue > .081) {
        fputs("Lost the device or missed the timing window.\n", out);
        return STOP;
    }

    // There is deliberately no retry path after this call, even on timeout.
    Reply ack;
    Result sent = link->exchange(link->context, CLEAR_PENDING, CLEAR_SEQUENCE, cue, &ack);
    if (sent == LATE) return STOP;
    bool accepted = sent == OK && ack.data[0] == 0xde;
    fputs(accepted ? "One cleanup acknowledged. Checking the result...\n" :
                     "No valid cleanup acknowledgment. No retry. Checking the result...\n", out);
    waitUntil(&s, now(&s) + 9.0);
    bool verified = verify(&s);
    if (verified && accepted) {
        fprintf(out, "USB verification passed. Four open readings and three %02X FF replies.\n"
                     "Unplug, fold for 10 seconds, reopen, then check Bluetooth pairing and playback.\n",
                s.selection.current);
        return SUCCESS;
    }
    if (verified) fprintf(out, "The three reads now show %02X FF, but receipt was uncertain.\n",
                          s.selection.current);
    fputs("Could not fully verify the change. Do not repeat the repair.\n"
          "Check pairing and playback. Use only --check for further USB diagnosis.\n", out);
    return UNCERTAIN;
}
