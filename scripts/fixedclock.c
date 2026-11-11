/* Only CVTRES/LINK see the original build timestamps. Host and monotonic clocks
 * remain unchanged; this library is injected into the selected Wine command only.
 */
#define _GNU_SOURCE
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <strings.h>
#include <sys/time.h>
#include <time.h>

#ifdef __APPLE__
#include <crt_externs.h>
#else
#include <dlfcn.h>
#include <stdio.h>
#endif

static int active = -1;
static time_t frozen;

static int realtime_clock(clockid_t id)
{
    return id == CLOCK_REALTIME
#ifdef CLOCK_REALTIME_COARSE
        || id == CLOCK_REALTIME_COARSE
#endif
        ;
}

static int names_image(const char *argument, const char *image)
{
    size_t length = strlen(argument), wanted = strlen(image);
    return length > wanted
        && (argument[length - wanted - 1] == '\\' || argument[length - wanted - 1] == '/')
        && strcasecmp(argument + length - wanted, image) == 0;
}

static int enabled(void)
{
    if (active < 0) {
        const char *value = getenv("YODESK_FIXED_UNIX_TIME");
        const char *image = getenv("YODESK_FIXED_IMAGE");
        active = 0;
        if (!value || !*value || !image
                || (strcasecmp(image, "LINK.EXE") && strcasecmp(image, "CVTRES.EXE")))
            return 0;
#ifdef __APPLE__
        {
            int argc = *_NSGetArgc(), index;
            char **argv = *_NSGetArgv();
            for (index = 1; index < argc && index <= 3; ++index)
                if (argv[index] && names_image(argv[index], image))
                    active = 1;
        }
#else
        {
            char arguments[32768];
            size_t size, offset = 0;
            int index = 0;
            FILE *file = fopen("/proc/self/cmdline", "rb");
            if (file) {
                size = fread(arguments, 1, sizeof(arguments) - 1, file);
                fclose(file);
                arguments[size] = '\0';
                while (offset < size && index <= 3) {
                    if (index && names_image(arguments + offset, image))
                        active = 1;
                    offset += strlen(arguments + offset) + 1;
                    ++index;
                }
            }
        }
#endif
        if (active)
            frozen = (time_t)strtoll(value, NULL, 10);
    }
    return active;
}

#ifdef __APPLE__
#define REAL(name) name
#define WRAP(name) fixed_##name
#else
#define REAL(name) real_##name
#define WRAP(name) name
static int (*real_clock_gettime)(clockid_t, struct timespec *);
static int (*real_gettimeofday)(struct timeval *, void *);
static time_t (*real_time)(time_t *);
#define RESOLVE(name) do { \
    if (!real_##name) real_##name = dlsym(RTLD_NEXT, #name); \
    if (!real_##name) abort(); \
} while (0)
#endif

int WRAP(clock_gettime)(clockid_t id, struct timespec *ts)
{
#ifndef __APPLE__
    RESOLVE(clock_gettime);
#endif
    if (realtime_clock(id) && enabled()) {
        ts->tv_sec = frozen;
        ts->tv_nsec = 0;
        return 0;
    }
    return REAL(clock_gettime)(id, ts);
}

int WRAP(gettimeofday)(struct timeval *tv, void *tz)
{
#ifndef __APPLE__
    RESOLVE(gettimeofday);
#endif
    if (tv && enabled()) {
        struct timeval current;
        int result = REAL(gettimeofday)(&current, tz);
        tv->tv_sec = frozen;
        tv->tv_usec = 0;
        return result;
    }
    return REAL(gettimeofday)(tv, tz);
}

time_t WRAP(time)(time_t *out)
{
#ifndef __APPLE__
    RESOLVE(time);
#endif
    if (enabled()) {
        if (out)
            *out = frozen;
        return frozen;
    }
    return REAL(time)(out);
}

#if !defined(__APPLE__) && __SIZEOF_POINTER__ == 4
/* Ubuntu's 32-bit Wine imports glibc's time64 ABI, not the time32 names. */
struct timespec64 {
    int64_t tv_sec;
    int32_t tv_nsec;
    int32_t padding;
};

struct timeval64 {
    int64_t tv_sec;
    int64_t tv_usec;
};

static int (*real___clock_gettime64)(clockid_t, struct timespec64 *);
static int (*real___gettimeofday64)(struct timeval64 *, void *);
static int64_t (*real___time64)(int64_t *);

int __clock_gettime64(clockid_t id, struct timespec64 *ts)
{
    RESOLVE(__clock_gettime64);
    if (realtime_clock(id) && enabled()) {
        ts->tv_sec = frozen;
        ts->tv_nsec = 0;
        ts->padding = 0;
        return 0;
    }
    return real___clock_gettime64(id, ts);
}

int __gettimeofday64(struct timeval64 *tv, void *tz)
{
    RESOLVE(__gettimeofday64);
    if (tv && enabled()) {
        struct timeval64 current;
        int result = real___gettimeofday64(&current, tz);
        tv->tv_sec = frozen;
        tv->tv_usec = 0;
        return result;
    }
    return real___gettimeofday64(tv, tz);
}

int64_t __time64(int64_t *out)
{
    RESOLVE(__time64);
    if (enabled()) {
        if (out)
            *out = frozen;
        return frozen;
    }
    return real___time64(out);
}
#endif

#ifdef __APPLE__
static __uint64_t fixed_clock_gettime_nsec_np(clockid_t id)
{
    if (realtime_clock(id) && enabled())
        return (__uint64_t)frozen * 1000000000ull;
    return clock_gettime_nsec_np(id);
}

#define INTERPOSE(replacement, original) \
    __attribute__((used)) static const struct { const void *r; const void *o; } \
    interpose_##original __attribute__((section("__DATA,__interpose"))) = \
        { (const void *)&replacement, (const void *)&original }

INTERPOSE(fixed_clock_gettime, clock_gettime);
INTERPOSE(fixed_gettimeofday, gettimeofday);
INTERPOSE(fixed_time, time);
INTERPOSE(fixed_clock_gettime_nsec_np, clock_gettime_nsec_np);
#endif
