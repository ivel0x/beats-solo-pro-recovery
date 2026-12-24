#include "solo.h"
#include <string.h>

static uint16_t read16(const uint8_t *p) {
    return (uint16_t)(p[0] | ((uint16_t)p[1] << 8));
}

uint32_t checksum(const uint8_t *p, size_t n) {
    uint32_t crc = 0;
    for (size_t i = 0; i < n; i++) {
        crc ^= (uint32_t)p[i] << 24;
        for (unsigned bit = 0; bit < 8; bit++)
            crc = (crc << 1) ^ ((crc >> 31) ? 0x04c11db7u : 0);
    }
    return ~crc;
}

typedef struct { uint16_t command; uint8_t replySize; } Spec;
static const Spec specs[] = {
    [CONTROLLER_VERSION] = {0x0128, 38},
    [CONTROLLER_HINGE]   = {0x0432, 13},
    [AUDIO_HINGE]        = {0x1432, 13},
    [AUDIO_VERSION]      = {0x1128, 38},
    [TRANSFER_STATUS]    = {0x1122, 37},
    [CLEAR_PENDING]      = {0x1122, 13}
};

static bool valid(Request req, uint8_t seq) {
    return (unsigned)req < sizeof(specs) / sizeof(specs[0]) && seq != 0 &&
           ((req == CLEAR_PENDING) == (seq == CLEAR_SEQUENCE));
}

bool requestReport(Request req, uint8_t seq, uint8_t out[REPORT_SIZE]) {
    memset(out, 0, REPORT_SIZE);
    if (!valid(req, seq)) return false;
    uint8_t *p = out + 1;
    out[0] = REPORT_ID;
    p[0] = 0xff;
    p[1] = 0xb2;
    p[2] = 11;
    p[4] = seq;
    p[5] = (uint8_t)specs[req].command;
    p[6] = (uint8_t)(specs[req].command >> 8);
    if (req == TRANSFER_STATUS || req == CLEAR_PENDING) {
        p[2] = 13;
        p[7] = 0xde;
        p[8] = req == CLEAR_PENDING ? 2 : 0;
    }
    size_t end = p[2] - 4;
    uint32_t crc = checksum(p, end);
    for (unsigned i = 0; i < 4; i++) p[end+i] = (uint8_t)(crc >> (8*i));
    if (req == CLEAR_PENDING) {
        // Pin the entire write to the report used in the successful case.
        static const uint8_t expected[REPORT_SIZE] = {
            0x02,0xff,0xb2,0x0d,0x00,0x6d,0x22,0x11,0xde,0x02,0x5f,0xb9,0x4f,0xc6
        };
        return memcmp(out, expected, REPORT_SIZE) == 0;
    }
    return true;
}

Parsed parseReply(Request req, uint8_t seq, const uint8_t *p, size_t n, Reply *out) {
    if (!valid(req, seq) || !p || n == 0 || n > REPORT_SIZE) return BAD_REPORT;
    // IOKit may include the HID report ID in the data buffer.
    if (*p == REPORT_ID) { p++; n--; }
    if (n < 5 || p[0] != 0xff || p[1] != 0xb2) return BAD_REPORT;
    if (p[4] != seq) return IGNORE; // A delayed response to an earlier read.
    size_t length = read16(p+2);
    if (length != specs[req].replySize || length > n ||
        read16(p+5) != specs[req].command + 1 || p[7] != 0) return BAD_REPORT;
    uint32_t crc = checksum(p, length-4);
    for (unsigned i = 0; i < 4; i++)
        if (p[length-4+i] != (uint8_t)(crc >> (8*i))) return BAD_REPORT;
    if ((req == TRANSFER_STATUS || req == CLEAR_PENDING) && p[8] != 0xde)
        return BAD_REPORT;
    if ((req == AUDIO_HINGE || req == CONTROLLER_HINGE) && p[8] > 1)
        return BAD_REPORT;
    memset(out, 0, sizeof *out);
    memcpy(out->data, p+8, length-12);
    return RECEIVED;
}
