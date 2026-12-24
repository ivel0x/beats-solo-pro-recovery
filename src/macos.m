#import <Foundation/Foundation.h>
#import <IOKit/hid/IOHIDManager.h>
#include <fcntl.h>
#include <string.h>
#include <sys/file.h>
#include <time.h>
#include <unistd.h>
#include "solo.h"

typedef struct {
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

static Result exchange(void *context, Request req, uint8_t seq, double cue, Reply *out) {
    USB *u = context;
    uint8_t tx[REPORT_SIZE];
    if (u->detached || !requestReport(req, seq, tx))
        return req == CLEAR_PENDING ? LATE : FAILED;
    if (req == CLEAR_PENDING) {
        if (!u->permission || u->attempted || !connected(u)) return LATE;
        u->attempted = true;
        u->permission = false;
    }
    u->request = req;
    u->seq = seq;
    u->parsed = IGNORE;
    double start = seconds(NULL);
    if (req == CLEAR_PENDING && (start - cue < .046 || start - cue > .081))
        return LATE;
    u->listening = true;
    IOReturn rc = IOHIDDeviceSetReport(u->device, kIOHIDReportTypeOutput, REPORT_ID, tx, sizeof tx);
    double end = start + (req == CLEAR_PENDING ? 3.0 : 1.85);
    double left;
    while (!rc && !u->detached && u->parsed == IGNORE && (left = end - seconds(NULL)) > 0)
        CFRunLoopRunInMode(kCFRunLoopDefaultMode, left, true);
    u->listening = false;
    if (rc || u->detached || u->parsed == BAD_REPORT) return FAILED;
    if (u->parsed != RECEIVED || u->incoming.at > end) return TIMEOUT;
    *out = u->incoming;
    return OK;
}

static bool confirm(void *context) {
    USB *u = context;
    char line[48];
    if (!isatty(STDIN_FILENO) || !isatty(STDOUT_FILENO)) return false;
    fputs("Type CLEAR AE to proceed once, or press Return to cancel > ", stdout);
    fflush(stdout);
    if (!fgets(line, sizeof line, stdin) || !validConfirmation(line)) return false;
    u->permission = true;
    return true;
}

static int sessionLock(void) {
    // Serialize local invocations. No personal or device data is written.
    NSString *path = [NSTemporaryDirectory() stringByAppendingPathComponent:@"solo-pro-recovery.lock"];
    int fd = open(path.fileSystemRepresentation, O_CREAT | O_RDWR | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd >= 0 && flock(fd, LOCK_EX | LOCK_NB) != 0) { close(fd); return -1; }
    return fd;
}

static int runUSB(bool repair) {
    USB usb = {.device = findSolo()};
    if (!usb.device) {
        puts("Expected exactly one supported Solo Pro USB interface. Check your data cable and model.");
        return UNAVAILABLE;
    }
    usb.original = identity(usb.device);
    if (!usb.original || IOHIDDeviceOpen(usb.device, 0) != kIOReturnSuccess) {
        puts("Cannot open this Solo Pro. Close other USB tools and check the connection.");
        CFRelease(usb.device);
        return UNAVAILABLE;
    }
    IOHIDDeviceRegisterRemovalCallback(usb.device, removed, &usb);
    IOHIDDeviceRegisterInputReportCallback(usb.device, usb.input, sizeof usb.input, input, &usb);
    IOHIDDeviceScheduleWithRunLoop(usb.device, CFRunLoopGetCurrent(), kCFRunLoopDefaultMode);
    Link link = {&usb, stdout, seconds, waitUntil, connected, confirm, exchange};
    waitUntil(&usb, seconds(NULL) + .38);
    Outcome outcome = runSession(&link, repair);
    IOHIDDeviceUnscheduleFromRunLoop(usb.device, CFRunLoopGetCurrent(), kCFRunLoopDefaultMode);
    IOHIDDeviceClose(usb.device, 0);
    CFRelease(usb.device);
    if (usb.detached) puts("USB connection lost.");
    if (!usb.attempted) puts("No settings change sent.");
    if (outcome == STOP) puts("Stopped. A required reading, timing or device check failed.");
    if (outcome == CANCELED) puts("Canceled.");
    return outcome;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        setbuf(stdout, NULL);
        bool repair = argc == 2 && !strcmp(argv[1], "--repair");
        bool check = argc == 1 || (argc == 2 && !strcmp(argv[1], "--check"));
        if (!repair && !check) {
            puts("Usage: ./solo-pro [--check | --repair | --help]\n"
                 "  --check    Read-only diagnosis (default)\n"
                 "  --repair   Diagnose, ask for confirmation, then try one update cleanup\n"
                 "Beats Solo Pro A1881 only. Review README.md before any change.");
            return argc == 2 && !strcmp(argv[1], "--help") ? 0 : USAGE;
        }
        if (repair && (!isatty(STDIN_FILENO) || !isatty(STDOUT_FILENO))) {
            puts("Repair requires an interactive terminal. No settings change sent.");
            return CANCELED;
        }
        int lock = sessionLock();
        if (lock < 0) {
            puts("Could not take the session lock. Close other copies of this tool.");
            return UNAVAILABLE;
        }
        int result = runUSB(repair);
        close(lock);
        return result;
    }
}
