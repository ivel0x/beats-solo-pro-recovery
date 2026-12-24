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

static void wireTests(void) {
    uint8_t tx[64];
    const uint8_t knownRead[64] = {
        2,0xff,0xb2,13,0,0x6b,0x22,0x11,0xde,0,0xa8,0xce,0x23,0x7d
    };
    const uint8_t knownClear[64] = {
        2,0xff,0xb2,13,0,0x6d,0x22,0x11,0xde,2,0x5f,0xb9,0x4f,0xc6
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
    assert(validConfirmation("CLEAR AE\n"));
    assert(!validConfirmation("clear ae\n") && !validConfirmation("CLEAR AE \n"));
    assert(!validConfirmation(NULL) && !validConfirmation("CLEAR AE"));
}

typedef enum {
    ORIGINAL, HEALTHY, OTHER_PENDING, BANK_0, BANK_1, OTHER_ACTIVE,
    BAD_MCU, BAD_AUDIO, CLOSED, SILENT, FAST_OPEN, DROP_FIRST_READ,
    DIFFERENT_STATUS, STATUS_TIMEOUT, DECLINE, SWAP, CHANGED_MCU, CHANGED_AUDIO,
    CHANGED_STATUS, CHANGED_SELECTION, STALE_STATUS, LATE_WAKE, GONE_BEFORE_WRITE,
    LOST_ACK, IO_ERROR, UNCHANGED, GONE_AFTER_WRITE, SLOW_AFTER, BAD_LAST, CLOSED_AFTER
} Case;

typedef struct {
    Case scenario;
    double time, zero;
    bool confirmed, gone, sequences[256];
    int prompts, writes, versions, transfers, verification, hingeReads;
    unsigned statusOffset;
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
static bool fakeConfirm(void *ctx) {
    Fake *f = ctx;
    assert(f->versions == 2 && f->transfers == 1 && !f->writes);
    f->prompts++;
    f->time += 30; // A user pause must not carry a stale cue across the prompt.
    if (f->scenario == SWAP) f->gone = true;
    f->confirmed = f->scenario != DECLINE;
    return f->confirmed;
}

static Result fakeExchange(void *ctx, Request req, uint8_t seq, double cue, Reply *out) {
    Fake *f = ctx;
    Case c = f->scenario;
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
        data[0] = c != CLOSED;
        break;
    case AUDIO_HINGE:
        f->hingeReads++;
        if (c == SILENT) { f->time += 1.85; return TIMEOUT; }
        if (f->writes || c == HEALTHY || c == FAST_OPEN) {
            data[0] = c != CLOSED_AFTER;
        } else {
            delay = .412;
            if (c == ORIGINAL && f->hingeReads == 3) data[0] = 1;
            if (c == STALE_STATUS && f->transfers == 2) {
                f->time += 25;
            }
            if (!data[0]) f->zero = f->time + delay;
        }
        break;
    case AUDIO_VERSION: {
        const uint8_t prefix[] = {40,0,192,150,51,179,149,55,4,0,181,0};
        memcpy(data, prefix, sizeof prefix);
        data[24] = c == OTHER_ACTIVE ? 0 : 1;
        data[25] = 0xae;
        if (c == HEALTHY || (c == CHANGED_SELECTION && f->confirmed)) data[25] = 0xff;
        if (c == BANK_0) data[25] = 0;
        if (c == BANK_1) data[25] = 1;
        if (c == OTHER_PENDING) data[25] = 0x7f;
        if (c == BAD_AUDIO || (c == CHANGED_AUDIO && f->confirmed)) data[10]++;
        if (f->writes) {
            f->verification++;
            data[25] = c == UNCHANGED || (c == BAD_LAST && f->verification == 3) ? 0xae : 0xff;
            if (c == SLOW_AFTER) delay = .19;
        } else {
            if (c == DROP_FIRST_READ && f->hingeReads == 1) {
                f->time += 1.85;
                return TIMEOUT;
            }
            f->versions++;
            if (c != FAST_OPEN && c != HEALTHY) {
                assert(f->time - f->zero > .049 && f->time - f->zero < .051);
                delay = .072;
            }
        }
        break;
    }
    case TRANSFER_STATUS:
        assert(tx[8] == 0xde && tx[9] == 0 && !f->writes);
        assert(f->time - f->zero > .049 && f->time - f->zero < .051);
        f->transfers++;
        if (c == STATUS_TIMEOUT) return TIMEOUT;
        data[0]=0xde; data[21]=0xff;
        if (c == DIFFERENT_STATUS || (c == CHANGED_STATUS && f->confirmed))
            data[f->statusOffset] ^= 1;
        delay = .276;
        break;
    case CLEAR_PENDING:
        assert(f->confirmed && f->prompts == 1 && f->writes == 0);
        assert(f->versions == 3 && f->transfers == 2);
        assert(tx[8] == 0xde && tx[9] == 2 && seq == CLEAR_SEQUENCE);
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
    f->time += delay;
    out->at = f->time;
    return OK;
}

static int count;
static void scenario(Case c, bool repair, Outcome expected, int writes, unsigned offset) {
    Fake f = {.scenario=c, .statusOffset=offset};
    FILE *log = tmpfile();
    assert(log);
    Link link = {&f, log, fakeNow, fakeWait, fakeConnected, fakeConfirm, fakeExchange};
    Outcome actual = runSession(&link, repair);
    if (actual != expected || f.writes != writes) {
        fprintf(stderr, "case %d: expected %d/%d, got %d/%d\n", c, expected, writes, actual, f.writes);
        rewind(log);
        for (int ch; (ch = fgetc(log)) != EOF;) fputc(ch, stderr);
        assert(false);
    }
    if (expected == SUCCESS && writes) assert(f.verification == 3);
    if (!repair) assert(!f.prompts);
    fclose(log);
    count++;
}

int main(void) {
    wireTests();
    scenario(ORIGINAL, false, MATCH, 0, 0);
    scenario(ORIGINAL, true, SUCCESS, 1, 0);
    scenario(DROP_FIRST_READ, true, SUCCESS, 1, 0);
    scenario(HEALTHY, false, SUCCESS, 0, 0);
    scenario(HEALTHY, true, SUCCESS, 0, 0);
    scenario(DECLINE, true, CANCELED, 0, 0);
    scenario(CHANGED_SELECTION, true, SUCCESS, 0, 0);
    Case refused[] = {BAD_MCU,BAD_AUDIO,CLOSED,SILENT,FAST_OPEN,OTHER_PENDING,
                      BANK_0,BANK_1,OTHER_ACTIVE,STATUS_TIMEOUT,SWAP,CHANGED_MCU,
                      CHANGED_AUDIO,STALE_STATUS,LATE_WAKE,GONE_BEFORE_WRITE};
    for (size_t i = 0; i < sizeof refused / sizeof *refused; i++)
        scenario(refused[i], true, STOP, 0, 0);
    unsigned fields[] = {1,2,17,18,19,20,21,22,23,24};
    for (size_t i = 0; i < sizeof fields / sizeof *fields; i++) {
        scenario(DIFFERENT_STATUS, true, STOP, 0, fields[i]);
        scenario(CHANGED_STATUS, true, STOP, 0, fields[i]);
    }
    Case uncertain[] = {LOST_ACK,IO_ERROR,UNCHANGED,GONE_AFTER_WRITE,SLOW_AFTER,BAD_LAST,CLOSED_AFTER};
    for (size_t i = 0; i < sizeof uncertain / sizeof *uncertain; i++)
        scenario(uncertain[i], true, UNCERTAIN, 1, 0);
    printf("Passed protocol checks and %d offline sessions. No USB hardware used.\n", count);
    return 0;
}
