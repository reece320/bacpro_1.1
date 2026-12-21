/*
 * Test-only: make a pseudo-terminal's drain take as long as a UART's.
 *
 * A station on the virtual RS-485 trunk (tools/rs485_hub.py) writes to a
 * pseudo-terminal.  write() and tcdrain() return at once there, but on a
 * UART tcdrain() returns only once the last stop bit has left the line.
 * bacnet-stack's Linux driver starts its silence timer after the drain
 * (ports/linux/rs485.c, RS485_Send_Frame), so on a pseudo-terminal its
 * Tusage_timeout began up to a whole frame early.
 *
 * Preloaded into a station process (LD_PRELOAD), this keeps, for each
 * terminal, the time at which the octets written so far would have left
 * the line at BACNET_MSTP_BAUD (10 bit times per octet, 8N1), and makes
 * tcdrain() and ioctl(fd, TCSBRK, nonzero) -- Linux's drain -- wait for it.
 * Nothing else changes.  Built by tools/uart_shim.py.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <stdarg.h>
#include <stdlib.h>
#include <sys/ioctl.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

#define MAX_FD 1024

static double busy_until[MAX_FD];
static double octet_seconds;

static double now_seconds(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

static double octet_time(void)
{
    if (octet_seconds == 0.0) {
        const char *text = getenv("BACNET_MSTP_BAUD");
        long baud = text ? atol(text) : 0;
        if (baud <= 0) {
            baud = 38400;           /* bacnet-stack's default */
        }
        octet_seconds = 10.0 / (double)baud;
    }
    return octet_seconds;
}

static void wait_for_line(int fd)
{
    double wait;
    struct timespec ts;

    if (fd < 0 || fd >= MAX_FD) {
        return;
    }
    wait = busy_until[fd] - now_seconds();
    if (wait <= 0.0) {
        return;
    }
    ts.tv_sec = (time_t)wait;
    ts.tv_nsec = (long)((wait - (double)ts.tv_sec) * 1e9);
    while (nanosleep(&ts, &ts) == -1 && errno == EINTR) {
    }
}

ssize_t write(int fd, const void *buf, size_t count)
{
    static ssize_t (*real_write)(int, const void *, size_t);
    ssize_t written;
    int saved;

    if (!real_write) {
        real_write = (ssize_t (*)(int, const void *, size_t))dlsym(RTLD_NEXT, "write");
    }
    written = real_write(fd, buf, count);
    saved = errno;
    if (written > 0 && fd >= 0 && fd < MAX_FD && isatty(fd)) {
        double now = now_seconds();
        double start = busy_until[fd] > now ? busy_until[fd] : now;
        busy_until[fd] = start + (double)written * octet_time();
    }
    errno = saved;
    return written;
}

int tcdrain(int fd)
{
    static int (*real_tcdrain)(int);

    if (!real_tcdrain) {
        real_tcdrain = (int (*)(int))dlsym(RTLD_NEXT, "tcdrain");
    }
    wait_for_line(fd);
    return real_tcdrain(fd);
}

int ioctl(int fd, unsigned long request, ...)
{
    static int (*real_ioctl)(int, unsigned long, ...);
    va_list args;
    void *arg;

    if (!real_ioctl) {
        real_ioctl = (int (*)(int, unsigned long, ...))dlsym(RTLD_NEXT, "ioctl");
    }
    va_start(args, request);
    arg = va_arg(args, void *);
    va_end(args);
    if (request == TCSBRK && arg != NULL) {
        wait_for_line(fd);          /* TCSBRK with a nonzero argument drains */
    }
    return real_ioctl(fd, request, arg);
}
