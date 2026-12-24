#include "solo.h"
#include <string.h>

typedef struct {
    Link *link;
    unsigned next;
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

static bool expectedTransferStatus(const Reply *r) {
    // Only the selected offsets were retained in the original trace.
    // This is an empirical match, not a guarantee there is no active update.
    const uint8_t tail[] = {0,0,0,0,0xff,0,0,0};
    return r->data[0] == 0xde && !r->data[1] && !r->data[2] &&
           memcmp(r->data+17, tail, sizeof tail) == 0;
}

static bool audioMatches(const Reply *r) {
    return memcmp(r->data, audioBuild, sizeof audioBuild) == 0;
}

static void printVersion(FILE *out, const Reply *r) {
    fprintf(out, "Audio 4A394   current 0x%02X   pending 0x%02X\n", r->data[24], r->data[25]);
}

bool validConfirmation(const char *line) {
    return line && strcmp(line, "CLEAR AE\n") == 0;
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
            if (query(s, TRANSFER_STATUS, &status) != OK || !expectedTransferStatus(&status)) {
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
        if (version.data[25] == 0xff && version.data[24] <= 1) {
            fputs("No firmware selection pending. This repair does not apply.\n", out);
            return SUCCESS;
        }
        if (version.data[24] != 1 || version.data[25] != 0xae || !zero) {
            fputs("Different selection or startup pattern. This case does not match.\n", out);
            return STOP;
        }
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
        if (version.data[24] != 1 || version.data[25] != 0xff ||
            version.at - start > .090) return false;
    }
    return connected(s);
}

Outcome runSession(Link *link, bool repair) {
    Session s = {link, 0x20};
    FILE *out = link->out;
    double cue = 0;
    fputs("Checking for one specific Solo Pro startup fault. This can take 75 seconds.\n", out);
    Outcome result = inspect(&s, false, &cue);
    if (result != MATCH) return result;

    fputs("Matched the 01 AE case twice during startup.\n", out);
    if (!repair) {
        fputs("If pairing fails with repeating taps, review the risks in README.md before --repair.\n", out);
        return MATCH;
    }
    fputs("\nOnly continue for non-pairing Solo Pro headphones with repeating taps.\n"
          "Do not continue if an update is in progress or another tool is using them.\n"
          "One experimental USB request will change saved update and retry state.\n"
          "It may interrupt an update or leave the headphones unusable. There is no undo.\n"
          "Keep the cable connected until this tool finishes.\n", out);
    if (!link->confirm(link->context)) return CANCELED;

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
        fputs("USB verification passed. Four open readings and three 01 FF replies.\n"
              "Unplug, fold for 10 seconds, reopen, then check Bluetooth pairing and playback.\n", out);
        return SUCCESS;
    }
    if (verified) fputs("The three reads now show 01 FF, but receipt was uncertain.\n", out);
    fputs("Could not fully verify the change. Do not repeat the repair.\n"
          "Check pairing and playback. Use only --check for further USB diagnosis.\n", out);
    return UNCERTAIN;
}
