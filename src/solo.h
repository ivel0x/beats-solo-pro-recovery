#ifndef SOLO_H
#define SOLO_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

enum { REPORT_SIZE = 64, REPORT_ID = 2, CLEAR_SEQUENCE = 0x6d };
typedef enum {
    CONTROLLER_VERSION, CONTROLLER_HINGE, AUDIO_HINGE, AUDIO_VERSION,
    TRANSFER_STATUS, CLEAR_PENDING
} Request;

typedef struct {
    uint8_t data[26];   // Response payload only, excluding the status byte.
    double at;          // Time of reception in monotonic seconds.
    double sent;        // Host send time, also recorded for timeouts.
} Reply;

typedef struct {
    uint8_t current, pending;
} Selection;

typedef enum { IGNORE, BAD_REPORT, RECEIVED } Parsed;
typedef enum { OK, TIMEOUT, FAILED, LATE } Result;
typedef enum { SUCCESS = 0, UNAVAILABLE = 1, MATCH = 2, STOP = 3,
               UNCERTAIN = 4, CANCELED = 5, POSSIBLE = 6, USAGE = 64 } Outcome;

// Only these six requests can be encoded. No raw command-line passthrough.
uint32_t checksum(const uint8_t *p, size_t n);
bool requestReport(Request req, uint8_t seq, uint8_t out[REPORT_SIZE]);
Parsed parseReply(Request req, uint8_t seq, const uint8_t *bytes, size_t size, Reply *out);

// The application and offline tests use the same recovery logic. The macOS
// transport additionally checks device identity and enforces one write.
// For CLEAR_PENDING, the transport must recheck elapsed time against cue
// immediately before sending. The other requests ignore that argument.
typedef struct {
    void *context;
    FILE *out;
    double (*now)(void *);
    void (*waitUntil)(void *, double);
    bool (*connected)(void *);
    bool (*confirm)(void *, Selection selection, bool closedHinge);
    Result (*exchange)(void *, Request, uint8_t, double cue, double timeout, Reply *);
    FILE *report;       // Optional in-memory trace. No device identifiers or user input.
} Link;

void say(Link *link, const char *format, ...) __attribute__((format(printf, 2, 3)));
Outcome runSession(Link *link, bool repair, bool closedHinge);
Outcome runDiagnostics(Link *link);
bool confirmSelection(FILE *in, FILE *out, Selection selection, bool closedHinge);
#endif
