#ifndef QORVO_TELEMETRY_H
#define QORVO_TELEMETRY_H

/*
 * Pure data formatting for the range telemetry (no radio, no HAL), so it is compiled and
 * tested natively. Wire format: docs/REFERENCE.md.
 *
 *  - REPORT extension: the responder's CIA diagnostics of the two frames it received (POLL and
 *    FINAL) plus its die temperature, appended to the REPORT payload.
 *  - range record (v4): one JSON line per exchange, written on the initiator.
 *  - CIR window: an occasional JSON line with raw accumulator samples around the first path.
 *  - boot id: a per-boot 32-bit identifier, mixed from the chip UID and timing entropy.
 */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define QORVO_RECORD_VERSION     4U
#define QORVO_TEMP_UNAVAILABLE   INT16_MIN
#define QORVO_CIR_WINDOW         32U /* complex samples per CIR line */
#define QORVO_CIR_PRE_TAPS       8U  /* taps before the first path inside the window */

/* CIA diagnostics of one received frame (fields of dwt_rxdiag_t, Ipatov sequence) and the receiver's
 * gain step. power, f1..f3 are measured after the digital gain control (DGC), so they only become a
 * received level once 6 dB x dgc is added back (docs/REFERENCE.md, "Derived power metrics"). */
typedef struct {
    uint16_t fp_index;     /* first path, 10.6 fixed point: tap = fp_index >> 6 */
    uint16_t accum_count;  /* accumulated preamble symbols */
    uint32_t power;
    uint32_t f1;           /* first-path amplitudes, 2 fractional bits */
    uint32_t f2;
    uint32_t f3;
    uint8_t dgc;           /* DGC_DECISION, 0..7: dwt_get_dgcdecision() right after the reception */
} qorvo_rxq_t;

/* REPORT payload extension. Layout (little endian), 45 bytes:
 *   [0]      extension version (2)
 *   [1..2]   responder die temperature, centi-degrees C (int16, 0x8000 = unavailable)
 *   [3..23]  POLL reception:  fp_index u16, accum_count u16, power u32, f1 u32, f2 u32, f3 u32, dgc u8
 *   [24..44] FINAL reception: same layout */
#define QORVO_REPORT_EXT_VERSION 2U
#define QORVO_REPORT_EXT_LEN     45U
#define QORVO_RXQ_WIRE_LEN       21U
#define QORVO_DGC_MAX            7U  /* DGC_DECISION is a 3-bit index */

typedef struct {
    qorvo_rxq_t poll;
    qorvo_rxq_t fin;
    int16_t temp_cdeg;
} qorvo_report_ext_t;

void qorvo_report_ext_pack(uint8_t *out, const qorvo_report_ext_t *ext);
/* False when len is too short, the version is unknown or a gain step is out of range (a board running
 * other firmware, or a corrupted frame). */
bool qorvo_report_ext_unpack(const uint8_t *in, size_t len, qorvo_report_ext_t *ext);

/* Centi-degrees C for a plausible reading (-100..200 C), QORVO_TEMP_UNAVAILABLE otherwise. */
int16_t qorvo_celsius_to_cdeg(float celsius);

/* Never 0 (0 means "not seeded yet"). uid0..2 are the chip's unique ID, entropy any timing noise. */
uint32_t qorvo_boot_id_mix(uint32_t uid0, uint32_t uid1, uint32_t uid2, uint32_t entropy);

typedef struct {
    uint8_t board;
    uint8_t peer;
    uint32_t seq;
    uint32_t time_ms;
    double raw_m;
    double corrected_m;
    uint32_t radio_revision;
    qorvo_rxq_t answer;    /* initiator, ANSWER reception */
    uint32_t cia_diag1;
    uint32_t ra_dtu;
    uint32_t rb_dtu;
    uint32_t da_dtu;
    uint32_t db_dtu;
    bool has_peer;         /* responder diagnostics present */
    qorvo_rxq_t poll;      /* responder, POLL reception */
    qorvo_rxq_t fin;       /* responder, FINAL reception */
    int16_t temp_init_cdeg;
    int16_t temp_resp_cdeg;
    uint32_t boot_id;
} qorvo_range_record_t;

/* Writes one JSON object plus "\r\n". Returns the length, or -1 when it does not fit in cap. */
int qorvo_format_range_json(char *buf, size_t cap, const qorvo_range_record_t *r);

/* raw = n x 6 bytes as read from the accumulator: 24-bit little-endian real, then imaginary. */
int qorvo_format_cir_json(char *buf, size_t cap, uint8_t board, uint32_t seq, uint32_t time_ms,
                          uint32_t boot_id, uint16_t fp_index, uint16_t first_tap,
                          const uint8_t *raw, uint16_t n);

/* First tap of the CIR window around a first path (clamped to the accumulator). */
uint16_t qorvo_cir_window_start(uint16_t fp_index, uint16_t accumulator_len);

#endif
