/* Read-only witness for disposable paths. No production ABI. */
#define _GNU_SOURCE
#include <fcntl.h>
#include <linux/stat.h>
#include <stdio.h>
#include <sys/stat.h>
#include <unistd.h>

static int report(int parent, const char *name) {
    struct {
        struct file_handle h;
        unsigned char bytes[128];
    } handle = { .h.handle_bytes = 128 };
    struct statx info;
    int mount;
    int fd = openat(parent, name, O_PATH | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return 1;
    if (name_to_handle_at(fd, "", &handle.h, &mount, AT_EMPTY_PATH) < 0 ||
        statx(fd, "", AT_EMPTY_PATH, STATX_BASIC_STATS | STATX_MNT_ID_UNIQUE, &info) < 0) {
        perror("native key");
        close(fd);
        return 1;
    }
    close(fd);
    if (!(info.stx_mask & STATX_MNT_ID_UNIQUE) ||
        handle.h.handle_type != 77 || handle.h.handle_bytes != 20) {
        return 2;
    }
    printf("%s %llu %llu %o ", name, (unsigned long long)info.stx_mnt_id,
           (unsigned long long)info.stx_ino, info.stx_mode);
    for (unsigned i = 0; i < handle.h.handle_bytes; i++) {
        printf("%02x", handle.bytes[i]);
    }
    puts("");
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 3) return 2;
    int root = open(argv[1], O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (root < 0) return 1;
    int status = 0;
    for (int i = 2; i < argc && status == 0; i++) status = report(root, argv[i]);
    close(root);
    return status;
}
