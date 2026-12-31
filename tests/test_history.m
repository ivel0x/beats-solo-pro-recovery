// Recovery records only. No IOKit linkage, devices or access to a real report directory.
#import "history.h"
#include <assert.h>
#include <sys/stat.h>
#include <unistd.h>

static NSString *snapshot(Journal *j) {
    struct stat info;
    assert(!stat(j->path, &info) && !(info.st_mode & 0077));
    return [NSString stringWithContentsOfFile:[NSString stringWithUTF8String:j->path]
                                     encoding:NSUTF8StringEncoding error:nil];
}

int main(int argc, char **argv) {
    @autoreleasepool {
        assert(argc == 2);
        NSString *dir = [NSString stringWithUTF8String:argv[1]];
        NSString *folder = [dir stringByAppendingPathComponent:@"test reports"];
        Journal first = {0}, second = {0}, failed = {0};
        assert(beginJournal(&first, folder, "repair"));
        assert([snapshot(&first) containsString:@"state=checking"]);
        assert(!priorAttempt(folder));
        fprintf(first.stream, "Controller 1.9.12 verified.\n");
        assert(persistReport(&first, reportData(&first, "armed")));
        NSString *armed = snapshot(&first);
        assert([armed containsString:@"state=armed"] && [armed containsString:@"Do not repeat"]);
        assert(![armed containsString:dir] && priorAttempt(folder));
        // Simulate an interrupted run and a later read-only check.
        closeJournal(&first);
        assert(beginJournal(&second, folder, "check"));
        assert(strcmp(first.path, second.path) && priorAttempt(folder));
        assert(persistReport(&second, reportData(&second, "no_write")));
        assert([snapshot(&second) containsString:@"state=no_write"]);
        assert(priorAttempt(folder));
        // A file in place of the report folder cannot authorize a write.
        assert(!beginJournal(&failed, [NSString stringWithUTF8String:second.path], "repair"));
        assert(!persistReport(&failed, reportData(&failed, "armed")));
        closeJournal(&failed);
        assert(!unlink(first.path) && !priorAttempt(folder));
        for (const char **p = (const char *[]){"uncertain", "verified", NULL}; *p; p++) {
            assert(persistReport(&second, reportData(&second, *p)));
            assert(priorAttempt(folder));
        }
        closeJournal(&second);
        assert(!unlink(second.path));
        assert(!rmdir(folder.fileSystemRepresentation));
        puts("Passed native report persistence, interruption and storage tests.");
    }
    return 0;
}
