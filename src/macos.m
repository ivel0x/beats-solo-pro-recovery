#import <Foundation/Foundation.h>
#import <IOKit/hid/IOHIDManager.h>
#include <fcntl.h>
#include <string.h>
#include <sys/file.h>
#include <time.h>
#include <unistd.h>
#include "solo.h"
#import "history.h"

typedef struct {
    Journal *journal;
    IOHIDDeviceRef device;
    uint64_t original;
    uint8_t input[REPORT_SIZE];
    bool detached, permission, attempted, listening;
    Request request;
    uint8_t seq;
    Parsed parsed;
    Reply incoming;
} USB;

static double seconds(void *context) {
    (void)context;
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec / 1e9;
}

static void waitUntil(void *context, double end) {
    USB *u = context;
    double remaining;
    while (!u->detached && (remaining = end - seconds(NULL)) > 0)
        CFRunLoopRunInMode(kCFRunLoopDefaultMode, remaining, false);
}

static IOHIDDeviceRef findSolo(void) {
    // Count all USB HID matches for this VID/PID before accepting one.
    NSDictionary *match = @{@"VendorID":@0x290b, @"ProductID":@0x0800, @"Transport":@"USB"};
    IOHIDManagerRef manager = IOHIDManagerCreate(kCFAllocatorDefault, 0);
    if (!manager) return NULL;
    IOHIDManagerSetDeviceMatching(manager, (__bridge CFDictionaryRef)match);
    CFSetRef hits = IOHIDManagerCopyDevices(manager);
    IOHIDDeviceRef device = NULL;
    if (hits && CFSetGetCount(hits) == 1) {
        const void *entry;
        CFSetGetValues(hits, &entry);
        device = (IOHIDDeviceRef)entry;
        NSDictionary *properties = @{
            @"Product":@"Solo Pro", @"Manufacturer":@"Beats Electronics",
            @"PrimaryUsagePage":@65280, @"MaxInputReportSize":@64, @"MaxOutputReportSize":@64
        };
        for (NSString *key in properties) {
            id actual = (__bridge id)IOHIDDeviceGetProperty(device, (__bridge CFStringRef)key);
            if (![actual isEqual:properties[key]]) { device = NULL; break; }
        }
        if (device) CFRetain(device);
    }
    if (hits) CFRelease(hits);
    CFRelease(manager);
    return device;
}

static uint64_t identity(IOHIDDeviceRef d) {
    uint64_t id = 0;
    io_service_t service = IOHIDDeviceGetService(d);
    if (!service || IORegistryEntryGetRegistryEntryID(service, &id) != KERN_SUCCESS) return 0;
    return id;
}

static bool connected(void *context) {
    USB *u = context;
    if (u->detached || !u->original) return false;
    IOHIDDeviceRef live = findSolo();
    if (!live) return false;
    bool same = identity(live) == u->original;
    CFRelease(live);
    return same && !u->detached;
}

static void removed(void *context, IOReturn status, void *sender) {
    (void)status; (void)sender;
    ((USB *)context)->detached = true;
}

static void input(void *context, IOReturn status, void *sender,
                  IOHIDReportType type, uint32_t reportID, uint8_t *p, CFIndex n) {
    (void)sender;
    USB *u = context;
    if (!u->listening || u->parsed != IGNORE ||
        type != kIOHIDReportTypeInput || reportID != REPORT_ID) return;
    if (status || n < 0) { u->parsed = BAD_REPORT; return; }
    u->parsed = parseReply(u->request, u->seq, p, (size_t)n, &u->incoming);
    if (u->parsed == RECEIVED) u->incoming.at = seconds(NULL);
}

static Result exchange(void *context, Request req, uint8_t seq, double cue, double timeout, Reply *out) {
    USB *u = context;
    uint8_t tx[REPORT_SIZE];
    if (u->detached || !requestReport(req, seq, tx))
        return req == CLEAR_PENDING ? LATE : FAILED;
    if (req == CLEAR_PENDING && (!u->permission || u->attempted || !connected(u))) return LATE;
    u->request = req;
    u->seq = seq;
    u->parsed = IGNORE;
    double start = seconds(NULL);
    out->sent = start;
    if (req == CLEAR_PENDING && (start - cue < .046 || start - cue > .081))
        return LATE;
    if (req == CLEAR_PENDING) {
        u->attempted = true;
        u->journal->attempted = true;
        u->permission = false;
    }
    u->listening = true;
    IOReturn rc = IOHIDDeviceSetReport(u->device, kIOHIDReportTypeOutput, REPORT_ID, tx, sizeof tx);
    double end = start + timeout;
    double left;
    while (!rc && !u->detached && u->parsed == IGNORE && (left = end - seconds(NULL)) > 0)
        CFRunLoopRunInMode(kCFRunLoopDefaultMode, left, true);
    u->listening = false;
    if (rc || u->detached || u->parsed == BAD_REPORT) return FAILED;
    if (u->parsed != RECEIVED || u->incoming.at > end) return TIMEOUT;
    *out = u->incoming;
    out->sent = start;
    return OK;
}

static bool confirm(void *context, Selection selection, bool closedHinge) {
    USB *u = context;
    if (!isatty(STDIN_FILENO) || !isatty(STDOUT_FILENO)) return false;
    if (!confirmSelection(stdin, stdout, selection, closedHinge)) return false;
    if (!persistReport(u->journal, reportData(u->journal, "armed"))) {
        puts("Cannot save the repair record. Check free space and folder permissions.");
        return false;
    }
    u->permission = true;
    return true;
}

static int sessionLock(void) {
    // Serialize local invocations. The lock contains no device data.
    NSString *path = [NSTemporaryDirectory() stringByAppendingPathComponent:@"solo-pro-recovery.lock"];
    int fd = open(path.fileSystemRepresentation, O_CREAT | O_RDWR | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd >= 0 && flock(fd, LOCK_EX | LOCK_NB) != 0) { close(fd); return -1; }
    return fd;
}

typedef enum { CHECK, REPAIR, DIAGNOSE } Mode;

static int runUSB(Link *link, Mode mode, bool closedHinge, Journal *journal) {
    USB usb = {.device = findSolo(), .journal = journal};
    if (!usb.device) {
        say(link, "Expected exactly one supported Solo Pro USB interface. Check your data cable and model.\n");
        return UNAVAILABLE;
    }
    usb.original = identity(usb.device);
    if (!usb.original || IOHIDDeviceOpen(usb.device, 0) != kIOReturnSuccess) {
        say(link, "Cannot open this Solo Pro. Close other USB tools and check the connection.\n");
        CFRelease(usb.device);
        return UNAVAILABLE;
    }
    IOHIDDeviceRegisterRemovalCallback(usb.device, removed, &usb);
    IOHIDDeviceRegisterInputReportCallback(usb.device, usb.input, sizeof usb.input, input, &usb);
    IOHIDDeviceScheduleWithRunLoop(usb.device, CFRunLoopGetCurrent(), kCFRunLoopDefaultMode);
    link->context = &usb;
    waitUntil(&usb, seconds(NULL) + .38);
    Outcome outcome = mode == DIAGNOSE ? runDiagnostics(link) : runSession(link, mode == REPAIR, closedHinge);
    IOHIDDeviceUnscheduleFromRunLoop(usb.device, CFRunLoopGetCurrent(), kCFRunLoopDefaultMode);
    IOHIDDeviceClose(usb.device, 0);
    CFRelease(usb.device);
    link->context = NULL;
    if (usb.detached) say(link, "USB connection lost.\n");
    if (!usb.attempted) say(link, "No settings change sent.\n");
    if (outcome == STOP) say(link, "Stopped. A required reading, timing or device check failed.\n");
    if (outcome == CANCELED) say(link, "Canceled.\n");
    return outcome;
}

static int runMode(Link *link, Mode mode, bool closedHinge, Journal *journal) {
    if (mode == REPAIR && (!isatty(STDIN_FILENO) || !isatty(STDOUT_FILENO))) {
        say(link, "Repair requires an interactive terminal. No settings change sent.\n");
        return CANCELED;
    }
    return runUSB(link, mode, closedHinge, journal);
}

static void saveReport(const char *data, size_t length) {
    char name[] = "solo-pro-XXXXXX.txt";
    int fd = mkstemps(name, 4);
    if (fd >= 0) {
        FILE *file = fdopen(fd, "w");
        if (file) {
            size_t n = fwrite(data, 1, length, file);
            if (fclose(file) == 0 && n == length) {
                printf("Saved %s in the current folder. Review before attaching to a GitHub issue.\n", name);
                return;
            }
        } else {
            close(fd);
        }
        unlink(name);
    }
    puts("Could not save the log. Copy the report below instead.");
    fwrite(data, 1, length, stdout);
}

static int usage(int code) {
    puts("Usage: ./solo-pro [--check | --diagnose | --repair] [--closed-hinge] [--log]\n"
         "  --check     Read-only check (default)\n"
         "  --diagnose  Read-only USB diagnostics and local GitHub issue log\n"
         "  --repair    Review the readings and confirm one experimental cleanup\n"
         "  --closed-hinge  Experimental check or repair when both cups are open but both chips report closed\n"
         "  --log       Also save a report in the current folder. All runs save locally.\n"
         "Beats Solo Pro A1881 only. Review README.md before any change.");
    return code;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        setbuf(stdout, NULL);
        Mode mode = CHECK;
        bool selected = false, save = false, closedHinge = false;
        if (argc == 2 && !strcmp(argv[1], "--help")) return usage(SUCCESS);
        for (int i = 1; i < argc; i++) {
            if (!strcmp(argv[i], "--log") && !save) { save = true; continue; }
            if (!strcmp(argv[i], "--closed-hinge") && !closedHinge) { closedHinge = true; continue; }
            if (selected) return usage(USAGE);
            if (!strcmp(argv[i], "--repair")) mode = REPAIR;
            else if (!strcmp(argv[i], "--diagnose")) mode = DIAGNOSE;
            else if (strcmp(argv[i], "--check")) return usage(USAGE);
            selected = true;
        }
        if (mode == DIAGNOSE && closedHinge) return usage(USAGE);
        // Hold this through the last save. A window must never read a live
        // repair marker as an interrupted attempt and suggest unplugging.
        int lock = sessionLock();
        if (lock < 0) {
            puts("Cannot take the session lock. Keep the headphones connected if another copy "
                 "is running. Wait for it to finish and close it before starting this tool.");
            return UNAVAILABLE;
        }
        Link link = {.out=stdout, .now=seconds, .waitUntil=waitUntil, .connected=connected,
                     .confirm=mode == REPAIR ? confirm : NULL, .exchange=exchange};
        NSString *folder = reportDirectory();
        if (mode == REPAIR && priorAttempt(folder))
            puts("A previous attempt is on file. Do not repeat the repair on that pair.");
        Journal journal = {0};
        bool started = beginJournal(&journal, folder, mode == DIAGNOSE ? "diagnose" :
                                    mode == REPAIR ? "repair" : "check");
        link.report = journal.stream;
        int result;
        if (!started && mode == REPAIR) {
            say(&link, "Cannot save a local report. No settings change sent.\n");
            result = UNAVAILABLE;
        } else {
            result = runMode(&link, mode, closedHinge, &journal);
        }
        if (link.report) fprintf(link.report, "exit=%d\n", result);
        const char *state = !journal.attempted ? "no_write" : result == SUCCESS ? "verified" : "uncertain";
        NSData *data = reportData(&journal, state);
        if (persistReport(&journal, data)) {
            printf("Local report saved at ~/Library/Application Support/Solo Pro Recovery/Reports/%s\n",
                   [NSString stringWithUTF8String:journal.path].lastPathComponent.UTF8String);
        } else {
            puts("Could not save the complete local report. Copy it before closing.");
            if (data) fwrite(data.bytes, 1, data.length, stdout);
        }
        if (data && (save || mode == DIAGNOSE)) saveReport(data.bytes, data.length);
        closeJournal(&journal);
        close(lock);
        return result;
    }
}
