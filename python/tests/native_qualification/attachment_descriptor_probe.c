/* Descriptor identity witness for disposable fixtures. */
#define _GNU_SOURCE
#include <fcntl.h>
#include <linux/stat.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    char *end;
    long fd = strtol(argv[1], &end, 10);
    if (*end || fd < 0 || fd > 1000000) return 2;
    struct { struct file_handle info; unsigned char data[128]; } handle = {
        .info.handle_bytes = 128
    };
    struct statx x;
    int mount;
    if (statx((int)fd, "", AT_EMPTY_PATH,
              STATX_BASIC_STATS | STATX_MNT_ID_UNIQUE, &x) == -1 ||
        name_to_handle_at((int)fd, "", &handle.info, &mount, AT_EMPTY_PATH) == -1) {
        perror("descriptor identity");
        return 3;
    }
    if (!(x.stx_mask & STATX_MNT_ID_UNIQUE) ||
        handle.info.handle_type != 77 || handle.info.handle_bytes != 20) return 4;
    int kind = S_ISDIR(x.stx_mode) ? 2 : S_ISREG(x.stx_mode) ? 0 : -1;
    if (kind < 0) return 5;
    printf("%llu %u %u %d %llu ", (unsigned long long)x.stx_mnt_id,
           x.stx_dev_major, x.stx_dev_minor, kind,
           (unsigned long long)x.stx_ino);
    for (unsigned i = 0; i < handle.info.handle_bytes; ++i)
        printf("%02x", handle.data[i]);
    puts("");
    return 0;
}
