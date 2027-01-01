/*
 * Wildfire mem_probe.c - bounded memory verification and latency/throughput helper.
 *
 * Build: cc -O2 -o mem_probe wildfire/probes/mem_probe.c
 * Usage: ./mem_probe [size_mib 1..1024]
 *
 * Fills a bounded buffer with a deterministic pattern, verifies it, measures
 * sequential read throughput and pointer-chasing latency, and prints one JSON
 * object to stdout. Kept single-threaded and bounded so it can run on a live host.
 */

#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#define DEFAULT_MIB 64
#define MAX_MIB 1024
#define MIN_MIB 1
#define CACHELINE 64

static double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

int main(int argc, char **argv) {
    long mib = DEFAULT_MIB;
    if (argc > 1) {
        char *end = NULL;
        mib = strtol(argv[1], &end, 10);
        if (!end || *end != '\0' || mib < MIN_MIB || mib > MAX_MIB) {
            fprintf(stderr, "usage: %s [size_mib %d..%d]\n", argv[0], MIN_MIB, MAX_MIB);
            return 2;
        }
    }

    size_t bytes = (size_t)mib * 1024u * 1024u;
    size_t count = bytes / sizeof(uint64_t);
    uint64_t *buf = (uint64_t *)malloc(bytes);
    if (!buf) {
        fprintf(stderr, "mem_probe: allocation of %ld MiB failed\n", mib);
        return 1;
    }

    const uint64_t seed = 0x9E3779B97F4A7C15ULL;
    const uint64_t mult = 0xBF58476D1CE4E5B9ULL;
    struct timespec fill_t0, fill_t1;
    clock_gettime(CLOCK_MONOTONIC, &fill_t0);

    for (size_t i = 0; i < count; ++i)
        buf[i] = seed ^ ((uint64_t)i * mult);

    size_t mismatches = 0;
    uint64_t sink = 0;
    for (size_t i = 0; i < count; ++i) {
        uint64_t expected = seed ^ ((uint64_t)i * mult);
        sink += buf[i];
        if (buf[i] != expected)
            ++mismatches;
    }
    clock_gettime(CLOCK_MONOTONIC, &fill_t1);

    double fill_secs = (double)(fill_t1.tv_sec - fill_t0.tv_sec)
        + (double)(fill_t1.tv_nsec - fill_t0.tv_nsec) * 1e-9;
    double gib_moved = (double)(bytes * 2ULL) / (1024.0 * 1024.0 * 1024.0);
    double throughput_gib_s = fill_secs > 0.0 ? gib_moved / fill_secs : 0.0;

    /* Sequential read throughput over the now-resident buffer. */
    volatile uint64_t read_sink = sink;
    double read_t0 = now_sec();
    uint64_t sum = 0;
    for (size_t i = 0; i < bytes; i += CACHELINE)
        sum += ((unsigned char *)buf)[i];
    double read_dt = now_sec() - read_t0;
    read_sink = read_sink + sum;
    double read_throughput_mib_s = read_dt > 0.0 ? (double)mib / read_dt : 0.0;

    /* Pointer-chase latency: scrambled walk across cache lines. */
    size_t nodes = bytes / CACHELINE;
    size_t *next = (size_t *)malloc(nodes * sizeof(size_t));
    double latency_ns = 0.0;
    if (next) {
        for (size_t i = 0; i < nodes; ++i)
            next[i] = (i * 2654435761u) % nodes;
        size_t idx = 0;
        const size_t hops = nodes < 1000000 ? nodes : 1000000;
        double chase_t0 = now_sec();
        for (size_t i = 0; i < hops; ++i)
            idx = next[idx];
        double chase_dt = now_sec() - chase_t0;
        latency_ns = hops > 0 ? (chase_dt / (double)hops) * 1e9 : 0.0;
        read_sink = read_sink + (uint64_t)idx;
        free(next);
    }
    free(buf);

    printf(
        "{\"size_mib\": %ld, \"elapsed_ms\": %.2f, \"throughput_gib_s\": %.2f, "
        "\"mismatches\": %zu, \"read_throughput_mib_s\": %.1f, \"chase_latency_ns\": %.1f, "
        "\"sink\": %llu}\n",
        mib,
        fill_secs * 1000.0,
        throughput_gib_s,
        mismatches,
        read_throughput_mib_s,
        latency_ns,
        (unsigned long long)read_sink
    );
    return 0;
}
