// Offline transport. This executable has no IOKit linkage and no USB access.
#include "solo.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static void seal(uint8_t *frame) {
    size_t n = frame[2] - 4;
    uint32_t c = checksum(frame, n);
    for (unsigned i = 0; i < 4; i++) frame[n+i] = (uint8_t)(c >> (8*i));
}

static const uint8_t knownClear[64] = {
    2,0xff,0xb2,13,0,0x6d,0x22,0x11,0xde,2,0x5f,0xb9,0x4f,0xc6
};

static bool approveMode(uint8_t current, uint8_t pending, const char *answer, bool closedHinge) {
    FILE *in = tmpfile(), *out = tmpfile();
    assert(in && out);
    fputs(answer, in);
    rewind(in);
    bool approved = confirmSelection(in, out, (Selection){current, pending}, closedHinge);
    fclose(in);
    fclose(out);
    return approved;
}

static bool approve(uint8_t current, uint8_t pending, const char *answer) {
    return approveMode(current, pending, answer, false);
}

static void wireTests(void) {
    uint8_t tx[64];
    const uint8_t knownRead[64] = {
        2,0xff,0xb2,13,0,0x6b,0x22,0x11,0xde,0,0xa8,0xce,0x23,0x7d
    };
    assert(requestReport(TRANSFER_STATUS, 0x6b, tx) && !memcmp(tx, knownRead, 64));
    assert(requestReport(CLEAR_PENDING, 0x6d, tx) && !memcmp(tx, knownClear, 64));
    assert(!requestReport(CLEAR_PENDING, 0x6b, tx));
    assert(!requestReport(TRANSFER_STATUS, 0x6d, tx));
    assert(!requestReport((Request)999, 5, tx));
    assert(!requestReport(AUDIO_VERSION, 0, tx));
    assert(checksum((const uint8_t *)"123456789", 9) == 0x765e7680u);

    Reply out;
    uint8_t packet[64] = {2,0xff,0xb2,13,0,0x6d,0x23,0x11,0,0xde};
    uint8_t *p = packet + 1;
    seal(p);
    assert(parseReply(CLEAR_PENDING, 0x6d, packet, 64, &out) == RECEIVED);
    assert(parseReply(CLEAR_PENDING, 0x6d, p, 13, &out) == RECEIVED);
    for (size_t i = 0; i < 13; i++)
        assert(parseReply(CLEAR_PENDING, 0x6d, p, i, &out) != RECEIVED);
    for (size_t i = 0; i < 13; i++) {
        for (int bit = 0; bit < 8; bit++) {
            p[i] ^= 1u << bit;
            assert(parseReply(CLEAR_PENDING, 0x6d, p, 13, &out) != RECEIVED);
            p[i] ^= 1u << bit;
        }
    }
    p[8] = 0; seal(p);
    assert(parseReply(CLEAR_PENDING, 0x6d, p, 13, &out) == BAD_REPORT);
    p[8] = 0xde; p[7] = 3; seal(p);
    assert(parseReply(CLEAR_PENDING, 0x6d, p, 13, &out) == BAD_REPORT);
    p[7] = 0; p[5] = 0x29; seal(p);
    assert(parseReply(CLEAR_PENDING, 0x6d, p, 13, &out) == BAD_REPORT);
    p[5] = 0x23; p[4] = 1; seal(p);
    assert(parseReply(CLEAR_PENDING, 0x6d, p, 13, &out) == IGNORE);
    assert(approve(1, 0xae, "repair\n"));
    assert(approve(1, 0xb7, "  RePair \r\n"));
    assert(approve(0, 0x92, "REPAIR\n"));
    assert(approveMode(1, 0x0c, "repair\n", true));
    assert(approveMode(0, 0xb7, " REPAIR\t\n", true));
    assert(!approve(1, 0xae, "") && !approve(1, 0xae, "REPAIR"));
    assert(!approve(1, 0xae, "yes\n") && !approve(1, 0xae, "REPAIR again\n"));
    assert(!approveMode(1, 0xae, "CLEAR AE\n", true));
    assert(!approve(1, 0xff, "REPAIR\n"));
    assert(!approve(0, 0, "REPAIR\n"));
    assert(!approve(2, 0x92, "REPAIR\n"));
    assert(!approveMode(0, 1, "REPAIR\n", true));
}

typedef enum {
    ORIGINAL, HEALTHY, CHANGED_EARLY, CHANGED_LATE, SLOT_EARLY, SLOT_LATE,
    BAD_MCU, BAD_AUDIO, CLOSED, SILENT, FAST_OPEN, DROP_FIRST_READ,
    DIFFERENT_STATUS, STATUS_TIMEOUT, DECLINE, SWAP, CHANGED_MCU, CHANGED_AUDIO,
    CHANGED_STATUS, CHANGED_SELECTION, STALE_STATUS, LATE_WAKE, GONE_BEFORE_WRITE,
    LOST_ACK, IO_ERROR, UNCHANGED, GONE_AFTER_WRITE, SLOW_AFTER, BAD_LAST, CLOSED_AFTER,
    SLOT_AFTER, SLOT_LAST, HINGE_TIMEOUT, MISS_ONCE, LATE_HINGE, PROBE_OFFSETS,
    CLOSED_ONCE, CLOSED_RESPONSIVE, CLOSED_SILENT, NO_AUDIO,
    CLOSED_APPROVED, CLOSED_AT_CUE, CLOSED_VERIFY,
    OPEN_AT_START, OPEN_APPROVED, OPEN_AT_CUE, AUDIO_OPEN_AT_CUE, AUDIO_TIMEOUT_AT_CUE,
    CONTROLLER_TIMEOUT_AT_CUE, INTERMITTENT
} Case;

typedef struct {
    Case scenario;
    double time, zero;
    bool confirmed, gone, sequences[256];
    int prompts, writes, versions, transfers, verification, hingeReads, opens;
    bool diagnose, closedHinge;
    unsigned statusOffset;
    uint8_t current, pending;
} Fake;

static double fakeNow(void *ctx) { return ((Fake *)ctx)->time; }
static bool fakeConnected(void *ctx) { return !((Fake *)ctx)->gone; }
static void fakeWait(void *ctx, double until) {
    Fake *f = ctx;
    if (until > f->time) f->time = until;
    if (f->transfers == 2 && !f->writes && until - f->zero < .060) {
        if (f->scenario == LATE_WAKE) f->time += .2;
        if (f->scenario == GONE_BEFORE_WRITE) f->gone = true;
    }
}
static bool fakeConfirm(void *ctx, Selection selection, bool closedHinge) {
    Fake *f = ctx;
    assert(closedHinge == f->closedHinge);
    assert(f->versions == 2 && f->transfers == 1 && !f->writes);
    assert(selection.current == f->current && selection.pending == f->pending);
    assert(f->current <= 1 && f->pending >= 2 && f->pending <= 0xfe);
    f->prompts++;
    f->time += 30; // A user pause must not carry a stale cue across the prompt.
    if (f->scenario == SWAP) f->gone = true;
    f->confirmed = f->scenario != DECLINE;
    return f->confirmed;
}

static Result fakeExchange(void *ctx, Request req, uint8_t seq, double cue, double timeout, Reply *out) {
    Fake *f = ctx;
    Case c = f->scenario;
    if (f->closedHinge && !f->writes && req != CLEAR_PENDING)
        assert(timeout > 0 && timeout <= 1.85);
    else
        assert(timeout == (f->diagnose ? 5.0 : req == CLEAR_PENDING ? 3.0 : 1.85));
    if (f->diagnose) assert(req != CLEAR_PENDING);
    uint8_t tx[64];
    assert(!f->gone && !f->sequences[seq]);
    f->sequences[seq] = true;
    assert(requestReport(req, seq, tx));
    const unsigned lengths[] = {38,13,13,38,37,13};
    uint8_t p[64] = {0xff,0xb2,lengths[req],0,seq,tx[6]+1,tx[7],0};
    uint8_t *data = p+8;
    double delay = .005;
    switch (req) {
    case CONTROLLER_VERSION:
        data[0]=1; data[2]=9; data[10]=12;
        if (c == BAD_MCU || (c == CHANGED_MCU && f->confirmed)) data[2]++;
        break;
    case CONTROLLER_HINGE:
        f->opens++;
        if (c == HINGE_TIMEOUT || (c == MISS_ONCE && f->opens == 1) ||
            (c == INTERMITTENT && (f->opens == 8 || f->opens == 14)) ||
            (c == CONTROLLER_TIMEOUT_AT_CUE && f->transfers == 2)) {
            f->time += timeout;
            return TIMEOUT;
        }
        if (c == LATE_HINGE) {
            if (timeout < 2.15) { f->time += timeout; return TIMEOUT; }
            delay = 2.15;
        }
        data[0] = !(c == CLOSED || c == CLOSED_RESPONSIVE || c == CLOSED_SILENT || c == NO_AUDIO ||
                    (c == CLOSED_ONCE && f->opens == 1) || (c == CLOSED_APPROVED && f->confirmed) ||
                    (c == CLOSED_AT_CUE && f->transfers == 2) || (c == CLOSED_VERIFY && f->writes));
        if (f->closedHinge && !f->writes)
            data[0] = c == OPEN_AT_START || (c == OPEN_APPROVED && f->confirmed) ||
                      (c == OPEN_AT_CUE && f->transfers == 2);
        break;
    case AUDIO_HINGE:
        f->hingeReads++;
        if (c == SILENT || c == CLOSED_SILENT || c == NO_AUDIO ||
            (c == INTERMITTENT && (f->opens == 4 || f->opens == 9 || f->opens == 13)) ||
            (c == AUDIO_TIMEOUT_AT_CUE && f->transfers == 2)) { f->time += timeout; return TIMEOUT; }
        if (f->writes || c == HEALTHY || c == FAST_OPEN || c == CLOSED_RESPONSIVE) {
            data[0] = c != CLOSED_AFTER && !(f->closedHinge && c == CLOSED);
        } else {
            delay = .412;
            if (c == ORIGINAL && f->hingeReads == 3 && !f->closedHinge) data[0] = 1;
            if (c == AUDIO_OPEN_AT_CUE && f->transfers == 2) data[0] = 1;
            if (c == STALE_STATUS && f->transfers == 2) {
                f->time += 25;
            }
            if (!data[0]) f->zero = f->time + delay;
        }
        break;
    case AUDIO_VERSION: {
        if (c == NO_AUDIO) { f->time += timeout; return TIMEOUT; }
        const uint8_t prefix[] = {40,0,192,150,51,179,149,55,4,0,181,0};
        memcpy(data, prefix, sizeof prefix);
        data[24] = f->current;
        if ((c == SLOT_EARLY && f->versions == 1) || (c == SLOT_LATE && f->confirmed))
            data[24] ^= 1;
        data[25] = f->pending;
        if (c == HEALTHY || (c == CHANGED_SELECTION && f->confirmed)) data[25] = 0xff;
        if ((c == CHANGED_EARLY && f->versions == 1) || (c == CHANGED_LATE && f->confirmed))
            data[25] = f->pending == 0xae ? 0xb7 : 0xfe;
        if (c == BAD_AUDIO || (c == CHANGED_AUDIO && f->confirmed)) data[10]++;
        if (f->writes) {
            f->verification++;
            if (c == SLOT_AFTER || (c == SLOT_LAST && f->verification == 3)) data[24] ^= 1;
            data[25] = c == UNCHANGED || (c == BAD_LAST && f->verification == 3) ? f->pending : 0xff;
            if (c == SLOW_AFTER) delay = .19;
        } else {
            if ((c == DROP_FIRST_READ && f->hingeReads == 1) ||
                (c == INTERMITTENT && (f->opens == 1 || f->opens == 3))) {
                f->time += timeout;
                return TIMEOUT;
            }
            f->versions++;
            if (c == CLOSED_RESPONSIVE || c == CLOSED_SILENT || c == SILENT || c == HEALTHY) {
                assert(!cue);
            } else if (f->diagnose) {
                const double targets[] = {.050, .025, .100};
                double target = targets[(f->versions-1) % 3];
                assert(f->zero == cue && f->time-cue > target-.001 && f->time-cue < target+.001);
                if (c == PROBE_OFFSETS && target == .100) { f->time += timeout; return TIMEOUT; }
            } else if (c != FAST_OPEN) {
                assert(f->time - f->zero > .049 && f->time - f->zero < .051);
                delay = .072;
            }
        }
        break;
    }
    case TRANSFER_STATUS:
        assert(tx[8] == 0xde && tx[9] == 0 && !f->writes);
        assert(f->versions && c != BAD_AUDIO);
        if (c == CLOSED_RESPONSIVE || c == CLOSED_SILENT || c == SILENT || c == HEALTHY)
            assert(!cue);
        else
            assert(f->time - f->zero > .049 && f->time - f->zero < .051);
        if (c == INTERMITTENT && (f->opens == 6 || f->opens == 11)) {
            f->time += timeout;
            return TIMEOUT;
        }
        f->transfers++;
        if (c == STATUS_TIMEOUT) { f->time += timeout; return TIMEOUT; }
        data[0]=0xde; data[21]=0xff;
        if (c == DIFFERENT_STATUS || (c == CHANGED_STATUS && f->confirmed))
            data[f->statusOffset] ^= 1;
        delay = .276;
        break;
    case CLEAR_PENDING:
        assert(f->confirmed && f->prompts == 1 && f->writes == 0);
        assert(f->versions == 3 && f->transfers == 2);
        assert(!memcmp(tx, knownClear, sizeof tx));
        assert(f->zero == cue && f->time - cue > .049 && f->time - cue < .051);
        f->writes++;
        if (c == LOST_ACK) { f->time += 3; return TIMEOUT; }
        if (c == IO_ERROR) return FAILED;
        if (c == GONE_AFTER_WRITE) { f->gone = true; return FAILED; }
        data[0] = 0xde;
        delay = .274;
        break;
    }
    seal(p);
    assert(parseReply(req, seq, p, p[2], out) == RECEIVED);
    out->sent = f->time;
    f->time += delay;
    out->at = f->time;
    return OK;
}

static int count;
static void simulate(Case c, bool repair, Outcome expected, int writes, unsigned offset,
                     uint8_t current, uint8_t pending) {
    Fake f = {.scenario=c, .statusOffset=offset, .current=current, .pending=pending};
    FILE *log = tmpfile();
    assert(log);
    Link link = {&f, log, fakeNow, fakeWait, fakeConnected, fakeConfirm, fakeExchange, NULL};
    Outcome actual = runSession(&link, repair, false);
    if (actual != expected || f.writes != writes) {
        fprintf(stderr, "case %d: expected %d/%d, got %d/%d\n", c, expected, writes, actual, f.writes);
        rewind(log);
        for (int ch; (ch = fgetc(log)) != EOF;) fputc(ch, stderr);
        assert(false);
    }
    if (expected == SUCCESS && writes) assert(f.verification == 3);
    if (c == HINGE_TIMEOUT || c == LATE_HINGE) assert(f.opens == (repair ? 1 : 7));
    if (c == MISS_ONCE) assert(f.opens == (repair ? 1 : 4));
    if (c == CLOSED || c == CLOSED_ONCE || c == CLOSED_RESPONSIVE || c == CLOSED_SILENT)
        assert(f.opens == (repair ? 1 : 5));
    if (c == CLOSED || c == CLOSED_ONCE || c == CLOSED_RESPONSIVE || c == CLOSED_SILENT ||
        c == HINGE_TIMEOUT || c == LATE_HINGE) {
        assert(f.hingeReads == (repair ? 0 : 4));
        assert(f.transfers == (repair ? 0 : 2));
    }
    if (c == CLOSED_APPROVED || c == CLOSED_AT_CUE || c == CLOSED_VERIFY)
        assert(f.prompts == 1 && f.hingeReads == f.opens - 1);
    if (!repair || c == CHANGED_EARLY || c == SLOT_EARLY || current > 1 ||
        pending < 2 || pending == 0xff) assert(!f.prompts);
    if (repair && (c == CHANGED_LATE || c == SLOT_LATE)) assert(f.prompts == 1);
    if (actual == MATCH || actual == POSSIBLE || (c == DIFFERENT_STATUS && offset == 21) ||
        (actual == SUCCESS && writes) || c == SLOT_AFTER || c == SLOT_LAST || c == LOST_ACK) {
        char text[2048] = {0};
        rewind(log);
        assert(fread(text, 1, sizeof text - 1, log) > 0);
        if (actual == SUCCESS) assert(strstr(text, current ? "three 01 FF" : "three 00 FF"));
        if (writes) assert(strstr(text, "any version or computer"));
        if (repair && c == LOST_ACK) assert(strstr(text, current ? "show 01 FF" : "show 00 FF"));
        if (c == SLOT_AFTER || c == SLOT_LAST)
            assert(strstr(text, "Active slot changed") && strstr(text, "Do not repeat"));
        if (actual == MATCH) assert(strstr(text, "Matched the 01 AE"));
        if (actual == POSSIBLE) assert(strstr(text, "Potential match") && strstr(text, "Experimental"));
        assert(strstr(text, c == DIFFERENT_STATUS ? " 21=FE (expected FF)" : " 21=FF"));
        assert(!strstr(text, " 3="));
    }
    fclose(log);
    count++;
}

static void scenario(Case c, bool repair, Outcome expected, int writes, unsigned offset) {
    simulate(c, repair, expected, writes, offset, 1, 0xae);
}

static void diagnostic(Case c, Outcome expected, const char *marker) {
    Fake f = {.scenario=c, .current=0, .pending=0x92, .diagnose=true};
    FILE *output = tmpfile(), *report = tmpfile();
    assert(output && report);
    Link link = {&f, output, fakeNow, fakeWait, fakeConnected, NULL, fakeExchange, report};
    assert(runDiagnostics(&link) == expected);
    assert(!f.writes && !f.prompts && f.time < 91);
    if (c == BAD_AUDIO || c == BAD_MCU || c == NO_AUDIO) assert(!f.transfers);
    else assert(f.transfers && f.versions);
    if (c == CLOSED || c == HINGE_TIMEOUT) assert(f.opens && f.hingeReads == f.opens);
    char text[16384] = {0};
    rewind(report);
    size_t n = fread(text, 1, sizeof text - 1, report);
    assert(n && n < sizeof text - 1);
    assert(strstr(text, marker));
    assert(!strstr(text, "CLEAR") && !strstr(text, "cleanup") && !strstr(text, "Potential match"));
    if (c == CLOSED || c == CLOSED_RESPONSIVE || c == CLOSED_SILENT) {
        assert(strstr(text, "controller_hinge ok elapsed_ms=5.00 value=00"));
        assert(strstr(text, "audio_hinge") && strstr(text, "current=00 pending=92"));
        assert(strstr(text, "update_status ok") && strstr(text, "21=FF"));
        assert(strstr(text, "Repair remains blocked."));
    }
    if (c == CLOSED_RESPONSIVE || c == CLOSED_SILENT || c == HEALTHY || c == SILENT) {
        assert(strstr(text, "Direct version read") && strstr(text, "Direct status read"));
        assert(!strstr(text, "after_zero_ms="));
    }
    if (c == PROBE_OFFSETS) {
        assert(strstr(text, "target_ms=100 after_zero_ms=100.00"));
        assert(strstr(text, "current=00 pending=92"));
        assert(strstr(text, "controller_hinge ok elapsed_ms=5.00 value=01"));
        assert(strstr(text, "50 ms target   3/3") && strstr(text, "25 ms target   3/3"));
    }
    fclose(report);
    fclose(output);
    count++;
}

static void closedCase(Case c, uint8_t current, uint8_t pending, bool repair, Outcome expected, int writes) {
    Fake f = {.scenario=c, .current=current, .pending=pending, .closedHinge=true, .statusOffset=21};
    FILE *output = tmpfile(), *report = tmpfile();
    assert(output && report);
    Link link = {&f, output, fakeNow, fakeWait, fakeConnected, fakeConfirm, fakeExchange, report};
    Outcome result = runSession(&link, repair, true);
    char text[8192] = {0};
    rewind(report);
    size_t n = fread(text, 1, sizeof text - 1, report);
    assert(n && n < sizeof text - 1);
    if (result != expected || f.writes != writes)
        fprintf(stderr, "Closed case %d, %02X %02X, got %d/%d\n%s", c, current, pending, result, f.writes, text);
    assert(result == expected && f.writes == writes);
    assert(strstr(text, "Experimental hinge check") && !strstr(text, "Matched the 01 AE"));
    assert(!strstr(text, "CUPS OPEN CLEAR"));
    if (!repair || pending < 2 || pending == 0xff || current > 1) assert(f.prompts == 0);
    if (result == POSSIBLE) assert(f.versions == 2 && f.transfers == 1);
    if (c == INTERMITTENT) {
        assert(f.opens == (repair ? 19 : 7));
        assert(strstr(text, "Audio hinge timed out. Skipping this round."));
        assert(strstr(text, "Update status timed out. Skipping this round."));
        assert(strstr(text, "Audio version timed out. Skipping this round."));
        if (repair) assert(strstr(text, "Controller hinge timed out. Skipping this round."));
    }
    if (c == AUDIO_TIMEOUT_AT_CUE || c == CONTROLLER_TIMEOUT_AT_CUE) {
        assert(f.transfers == 2 && f.opens > 6 && f.time < 65);
        assert(strstr(text, "update status deadline"));
    }
    if (c == HINGE_TIMEOUT || c == SILENT || c == STATUS_TIMEOUT) {
        assert(f.opens > 4 && f.opens <= 26 && f.time <= 76 && !f.prompts);
        assert(strstr(text, "75-second sampling period") || strstr(text, "26 rounds"));
    }
    if (writes) assert(f.prompts == 1 && f.transfers == 2 && f.versions == 3);
    if (writes && result == SUCCESS) assert(f.verification == 3 && strstr(text, "USB verification passed"));
    if (result == UNCERTAIN) assert(strstr(text, "Do not repeat") && !strstr(text, "USB verification passed"));
    if (writes && (c == CLOSED || c == CLOSED_AFTER || c == SLOW_AFTER))
        assert(f.verification == 3 && strstr(text, "Three 01 FF readings"));
    if (c == OPEN_AT_CUE || c == OPEN_APPROVED || c == AUDIO_OPEN_AT_CUE ||
        c == CONTROLLER_TIMEOUT_AT_CUE || c == AUDIO_TIMEOUT_AT_CUE) assert(f.confirmed);
    fclose(output);
    fclose(report);
    count++;
}

static void closedTests(void) {
    // The Windows trace ended at round four. Simulate replies resuming,
    // including missed reads after approval and after a valid status.
    closedCase(INTERMITTENT, 1, 0x0c, false, POSSIBLE, 0);
    closedCase(INTERMITTENT, 1, 0x0c, true, SUCCESS, 1);
    closedCase(MISS_ONCE, 1, 0x0c, false, POSSIBLE, 0);
    // Same bytes as the Windows log. Only the read-only part was observed.
    closedCase(CLOSED, 1, 0x0c, false, POSSIBLE, 0);
    closedCase(CLOSED, 1, 0x0c, true, UNCERTAIN, 1);
    closedCase(ORIGINAL, 1, 0x0c, true, SUCCESS, 1);
    closedCase(DECLINE, 1, 0x0c, true, CANCELED, 0);
    closedCase(ORIGINAL, 2, 0x0c, true, STOP, 0);
    closedCase(HINGE_TIMEOUT, 1, 0x0c, false, STOP, 0);
    simulate(CLOSED, true, STOP, 0, 0, 1, 0x0c);
    Case refuse[] = {OPEN_AT_START, OPEN_APPROVED, OPEN_AT_CUE, AUDIO_OPEN_AT_CUE, AUDIO_TIMEOUT_AT_CUE,
                     CONTROLLER_TIMEOUT_AT_CUE, CLOSED_RESPONSIVE, SILENT, HINGE_TIMEOUT, LATE_HINGE,
                     CHANGED_EARLY, CHANGED_LATE, SLOT_EARLY, SLOT_LATE, CHANGED_STATUS, DIFFERENT_STATUS,
                     STATUS_TIMEOUT, BAD_MCU, BAD_AUDIO, CHANGED_MCU, CHANGED_AUDIO, SWAP, STALE_STATUS,
                     LATE_WAKE, GONE_BEFORE_WRITE};
    for (size_t i = 0; i < sizeof refuse / sizeof *refuse; i++)
        closedCase(refuse[i], 1, 0x0c, true, STOP, 0);
    Case uncertain[] = {LOST_ACK, IO_ERROR, UNCHANGED, GONE_AFTER_WRITE, SLOW_AFTER, BAD_LAST,
                        CLOSED_AFTER, SLOT_AFTER, SLOT_LAST};
    for (size_t i = 0; i < sizeof uncertain / sizeof *uncertain; i++)
        closedCase(uncertain[i], 1, 0x0c, true, UNCERTAIN, 1);
    for (unsigned slot = 0; slot < 2; slot++)
        for (unsigned p = 0; p < 256; p++) {
            closedCase(ORIGINAL, slot, p, false, p < 2 ? STOP : p == 255 ? SUCCESS : POSSIBLE, 0);
            closedCase(ORIGINAL, slot, p, true, p < 2 ? STOP : SUCCESS, p >= 2 && p < 255);
        }
}

// The same input states and expected decisions exercise the Python CLI.
// All post-write responses are simulations, including the Windows examples.
static void sharedCases(void) {
    static const struct { const char *name; Case fault; } cases[] = {
        {"original", ORIGINAL}, {"windows", CLOSED}, {"intermittent", INTERMITTENT},
        {"other", ORIGINAL}, {"slot-zero", ORIGINAL}, {"healthy", HEALTHY},
        {"unsupported", BAD_AUDIO}, {"expired", STALE_STATUS}, {"changed", CHANGED_LATE},
        {"lost-ack", LOST_ACK}, {"disconnect", GONE_AFTER_WRITE}
    };
    FILE *file = fopen("tests/cases.tsv", "r");
    char line[256], name[32];
    assert(file && fgets(line, sizeof line, file));
    unsigned rows = 0;
    while (fgets(line, sizeof line, file)) {
        unsigned slot, pending, closed, check, repair, writes;
        assert(sscanf(line, "%31s %x %x %u %u %u %u", name, &slot, &pending, &closed,
                      &check, &repair, &writes) == 7);
        size_t i = 0;
        while (i < sizeof cases / sizeof *cases && strcmp(cases[i].name, name)) i++;
        assert(i < sizeof cases / sizeof *cases);
        Case fault = cases[i].fault;
        if (closed) {
            closedCase(fault, slot, pending, false, check, 0);
            closedCase(fault, slot, pending, true, repair, writes);
        } else {
            simulate(fault, false, check, 0, 0, slot, pending);
            simulate(fault, true, repair, writes, 0, slot, pending);
        }
        rows++;
    }
    assert(!ferror(file) && rows == sizeof cases / sizeof *cases);
    fclose(file);
}

int main(void) {
    wireTests();
    sharedCases();
    closedTests();
    diagnostic(CLOSED, STOP, "12 closed");
    diagnostic(CLOSED_RESPONSIVE, STOP, "Audio hinge 01");
    diagnostic(CLOSED_SILENT, STOP, "Audio hinge timeout");
    diagnostic(NO_AUDIO, STOP, "No update status sample");
    diagnostic(HINGE_TIMEOUT, STOP, "Controller hinge timeout");
    diagnostic(LATE_HINGE, SUCCESS, "12 replies beyond 1.85 s");
    diagnostic(PROBE_OFFSETS, SUCCESS, "100 ms target   0/3");
    diagnostic(SILENT, SUCCESS, "Audio hinge timeout");
    diagnostic(HEALTHY, SUCCESS, "No timed version");
    diagnostic(CHANGED_EARLY, SUCCESS, "changed between readings");
    diagnostic(STATUS_TIMEOUT, SUCCESS, "Update status replies 0/3");
    diagnostic(BAD_MCU, STOP, "Could not verify");
    diagnostic(BAD_AUDIO, STOP, "unsupported audio build");
    scenario(HINGE_TIMEOUT, false, STOP, 0, 0);
    scenario(HINGE_TIMEOUT, true, STOP, 0, 0);
    scenario(CLOSED, false, STOP, 0, 0);
    scenario(CLOSED_ONCE, false, STOP, 0, 0);
    scenario(CLOSED_RESPONSIVE, false, STOP, 0, 0);
    scenario(CLOSED_SILENT, false, STOP, 0, 0);
    scenario(CLOSED_APPROVED, true, STOP, 0, 0);
    scenario(CLOSED_AT_CUE, true, STOP, 0, 0);
    scenario(CLOSED_VERIFY, true, UNCERTAIN, 1, 0);
    scenario(LATE_HINGE, false, STOP, 0, 0);
    scenario(MISS_ONCE, false, MATCH, 0, 0);
    scenario(MISS_ONCE, true, STOP, 0, 0);
    for (unsigned current = 0; current <= 1; current++) {
        for (unsigned p = 0; p <= 255; p++) {
            bool eligible = p >= 2 && p < 255;
            Outcome check = current == 1 && p == 0xae ? MATCH : POSSIBLE;
            if (!eligible) check = p == 255 ? SUCCESS : STOP;
            simulate(ORIGINAL, false, check, 0, 0, current, p);
            simulate(ORIGINAL, true, p < 2 ? STOP : SUCCESS, eligible, 0, current, p);
        }
    }
    simulate(ORIGINAL, true, STOP, 0, 0, 2, 0x92);
    simulate(ORIGINAL, true, STOP, 0, 0, 0xff, 0xae);
    simulate(DECLINE, true, CANCELED, 0, 0, 0, 0x92);
    scenario(DROP_FIRST_READ, true, SUCCESS, 1, 0);
    scenario(HEALTHY, false, SUCCESS, 0, 0);
    scenario(HEALTHY, true, SUCCESS, 0, 0);
    scenario(DECLINE, true, CANCELED, 0, 0);
    Case refused[] = {BAD_MCU,BAD_AUDIO,CLOSED,SILENT,FAST_OPEN,CHANGED_EARLY,
                      CHANGED_LATE,CHANGED_SELECTION,SLOT_EARLY,SLOT_LATE,STATUS_TIMEOUT,SWAP,CHANGED_MCU,
                      CHANGED_AUDIO,STALE_STATUS,LATE_WAKE,GONE_BEFORE_WRITE};
    for (size_t i = 0; i < sizeof refused / sizeof *refused; i++) {
        scenario(refused[i], true, STOP, 0, 0);
        simulate(refused[i], true, STOP, 0, 0, 1, 0xb7);
        simulate(refused[i], true, STOP, 0, 0, 0, 0x92);
    }
    simulate(DIFFERENT_STATUS, false, STOP, 0, 21, 1, 0xb7);
    simulate(CHANGED_STATUS, true, STOP, 0, 21, 1, 0xb7);
    simulate(LOST_ACK, true, UNCERTAIN, 1, 0, 1, 0xb7);
    unsigned fields[] = {1,2,17,18,19,20,21,22,23,24};
    for (size_t i = 0; i < sizeof fields / sizeof *fields; i++) {
        scenario(DIFFERENT_STATUS, true, STOP, 0, fields[i]);
        scenario(CHANGED_STATUS, true, STOP, 0, fields[i]);
        simulate(DIFFERENT_STATUS, true, STOP, 0, fields[i], 0, 0x92);
        simulate(CHANGED_STATUS, true, STOP, 0, fields[i], 0, 0x92);
    }
    Case uncertain[] = {LOST_ACK,IO_ERROR,UNCHANGED,GONE_AFTER_WRITE,SLOW_AFTER,BAD_LAST,
                        CLOSED_AFTER,SLOT_AFTER,SLOT_LAST};
    for (size_t i = 0; i < sizeof uncertain / sizeof *uncertain; i++) {
        scenario(uncertain[i], true, UNCERTAIN, 1, 0);
        simulate(uncertain[i], true, UNCERTAIN, 1, 0, 0, 0x92);
    }
    printf("Passed protocol checks and %d offline sessions. No USB hardware used.\n", count);
    return 0;
}
