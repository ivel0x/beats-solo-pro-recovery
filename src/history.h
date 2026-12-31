#pragma once
#import <Foundation/Foundation.h>
#include <limits.h>
#include <stdbool.h>
#include <stdio.h>

// open_memstream writes through these pointers. Keep this struct in place
// until the stream closes. No disk I/O is done by the HID transport.
typedef struct {
    FILE *stream;
    char *bytes;
    size_t size;
    char path[PATH_MAX];
    bool attempted;
} Journal;

NSString *reportDirectory(void);
bool priorAttempt(NSString *folder);
bool beginJournal(Journal *journal, NSString *folder, const char *mode);
NSData *reportData(Journal *journal, const char *state);
bool persistReport(Journal *journal, NSData *data);
void closeJournal(Journal *journal);
