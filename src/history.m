#import "history.h"
#include <fcntl.h>
#include <unistd.h>

static const char header[] = "Solo Pro A1881 | USB report v3\nstate=";

NSString *reportDirectory(void) {
    NSURL *base = [NSFileManager.defaultManager URLsForDirectory:NSApplicationSupportDirectory
                                                      inDomains:NSUserDomainMask].firstObject;
    return [base.path stringByAppendingPathComponent:@"Solo Pro Recovery/Reports"];
}

bool priorAttempt(NSString *folder) {
    if (!folder) return false;
    for (NSString *name in [NSFileManager.defaultManager contentsOfDirectoryAtPath:folder error:nil]) {
        if (![name hasPrefix:@"solo-pro-"] || ![name hasSuffix:@".txt"]) continue;
        int fd = open([folder stringByAppendingPathComponent:name].fileSystemRepresentation,
                      O_RDONLY | O_NONBLOCK | O_NOFOLLOW);
        if (fd < 0) continue;
        char buf[96] = {0};
        ssize_t n = read(fd, buf, sizeof buf - 1);
        close(fd);
        if (n <= 0 || strncmp(buf, header, sizeof header-1)) continue;
        char *state = buf + sizeof header-1;
        if (!strncmp(state, "armed\n", 6) || !strncmp(state, "uncertain\n", 10) ||
            !strncmp(state, "verified\n", 9)) return true;
    }
    return false;
}

NSData *reportData(Journal *j, const char *state) {
    if (!j->stream || fflush(j->stream) || ferror(j->stream) || !j->bytes) return nil;
    NSString *prefix = [NSString stringWithFormat:@"%s%s\n", header, state];
    if (!strcmp(state, "armed"))
        prefix = [prefix stringByAppendingString:@"A repair may have started. Its outcome is unknown. "
                    "Do not repeat the repair. Test Bluetooth and use only read-only checks on this pair.\n"];
    NSMutableData *data = [[prefix dataUsingEncoding:NSUTF8StringEncoding] mutableCopy];
    [data appendBytes:j->bytes length:j->size];
    return data;
}

bool persistReport(Journal *j, NSData *data) {
    if (!data || !j->path[0]) return false;
    char tmp[PATH_MAX];
    if (snprintf(tmp, sizeof tmp, "%s.XXXXXX", j->path) >= (int)sizeof tmp) return false;
    int fd = mkstemp(tmp);
    if (fd < 0) return false;
    bool ok = write(fd, data.bytes, data.length) == (ssize_t)data.length && !fsync(fd);
    if (close(fd) || !ok || rename(tmp, j->path)) {
        unlink(tmp);
        return false;
    }
    NSString *path = [NSString stringWithUTF8String:j->path];
    int dir = open(path.stringByDeletingLastPathComponent.fileSystemRepresentation, O_RDONLY);
    if (dir < 0) return false;
    ok = !fsync(dir);
    close(dir);
    return ok;
}

bool beginJournal(Journal *j, NSString *folder, const char *mode) {
    j->stream = open_memstream(&j->bytes, &j->size);
    if (!j->stream) return false;
    NSOperatingSystemVersion os = NSProcessInfo.processInfo.operatingSystemVersion;
    fprintf(j->stream, "mode=%s version=0.2.0-beta.1 platform=macOS %ld.%ld native IOKit\n"
            "Times are relative to session start. Durations are host round trips.\n",
            mode, (long)os.majorVersion, (long)os.minorVersion);
    if (!folder || ![NSFileManager.defaultManager createDirectoryAtPath:folder
            withIntermediateDirectories:YES attributes:@{NSFilePosixPermissions:@0700} error:nil]) return false;
    time_t now = time(NULL);
    struct tm date;
    localtime_r(&now, &date);
    char stamp[20];
    strftime(stamp, sizeof stamp, "%Y%m%d-%H%M%S", &date);
    NSString *name = [NSString stringWithFormat:@"solo-pro-%s-%@.txt", stamp, NSUUID.UUID.UUIDString];
    if (![[folder stringByAppendingPathComponent:name] getFileSystemRepresentation:j->path
                                                                         maxLength:sizeof j->path]) {
        j->path[0] = 0;
        return false;
    }
    return persistReport(j, reportData(j, "checking"));
}

void closeJournal(Journal *j) {
    if (j->stream) fclose(j->stream);
    free(j->bytes);
}
