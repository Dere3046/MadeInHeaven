/* SPDX-License-Identifier: GPL-2.0 */
struct cm_module_trailer {
    unsigned char magic[8];
    uint32_t compressed, original, crc, reserved;
    char release[72];
};
_Static_assert(sizeof(struct cm_module_trailer) == 96, "invalid module trailer ABI");
static int cm_read_exact(int fd, void *buffer, size_t length, off_t start)
{
    unsigned char *out = buffer;
    while (length) {
        ssize_t n = pread(fd, out, length, start);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return -1;
        out += n;
        length -= (size_t)n;
        start += n;
    }
    return 0;
}
static int cm_read_module(struct cm_module_trailer *trailer, unsigned char **blob)
{
    struct stat st;
    int fd = open("/proc/self/exe", O_RDONLY | O_CLOEXEC);
    int ok = -1;
    if (fd < 0) return -1;
    if (!fstat(fd, &st) && st.st_size > (off_t)sizeof(*trailer) &&
        !cm_read_exact(fd, trailer, sizeof(*trailer), st.st_size - sizeof(*trailer)) &&
        !memcmp(trailer->magic, "MIHKOv1\0", 8) && !trailer->reserved &&
        trailer->compressed && trailer->original &&
        trailer->original <= 128U*1024U*1024U &&
        trailer->compressed < (uint64_t)st.st_size - sizeof(*trailer) &&
        memchr(trailer->release, 0, sizeof(trailer->release)) && trailer->release[0]) {
        if (!blob) {
            ok = 0;
        } else {
            *blob = malloc(trailer->compressed);
            if (*blob && !cm_read_exact(fd, *blob, trailer->compressed,
                  st.st_size - sizeof(*trailer) - trailer->compressed))
                ok = 0;
        }
    }
    close(fd);
    if (ok) errno = EILSEQ;
    return ok;
}
