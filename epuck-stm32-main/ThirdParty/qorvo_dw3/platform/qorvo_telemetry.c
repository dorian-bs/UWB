#include "qorvo_telemetry.h"

#include <inttypes.h>
#include <stdio.h>

static void put16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)(v & 0xFFU);
    p[1] = (uint8_t)(v >> 8);
}

static void put32(uint8_t *p, uint32_t v)
{
    for (unsigned i = 0; i < 4U; i++) p[i] = (uint8_t)(v >> (8U * i));
}

static uint16_t get16(const uint8_t *p) { return (uint16_t)(p[0] | (p[1] << 8)); }

static uint32_t get32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void pack_rxq(uint8_t *p, const qorvo_rxq_t *q)
{
    put16(p, q->fp_index);
    put16(p + 2, q->accum_count);
    put32(p + 4, q->power);
    put32(p + 8, q->f1);
    put32(p + 12, q->f2);
    put32(p + 16, q->f3);
    p[20] = q->dgc;
}

static void unpack_rxq(const uint8_t *p, qorvo_rxq_t *q)
{
    q->fp_index = get16(p);
    q->accum_count = get16(p + 2);
    q->power = get32(p + 4);
    q->f1 = get32(p + 8);
    q->f2 = get32(p + 12);
    q->f3 = get32(p + 16);
    q->dgc = p[20];
}

void qorvo_report_ext_pack(uint8_t *out, const qorvo_report_ext_t *ext)
{
    out[0] = (uint8_t)QORVO_REPORT_EXT_VERSION;
    put16(out + 1, (uint16_t)ext->temp_cdeg);
    pack_rxq(out + 3, &ext->poll);
    pack_rxq(out + 3U + QORVO_RXQ_WIRE_LEN, &ext->fin);
}

bool qorvo_report_ext_unpack(const uint8_t *in, size_t len, qorvo_report_ext_t *ext)
{
    if (len < QORVO_REPORT_EXT_LEN || in[0] != QORVO_REPORT_EXT_VERSION) return false;
    ext->temp_cdeg = (int16_t)get16(in + 1);
    unpack_rxq(in + 3, &ext->poll);
    unpack_rxq(in + 3U + QORVO_RXQ_WIRE_LEN, &ext->fin);
    return ext->poll.dgc <= QORVO_DGC_MAX && ext->fin.dgc <= QORVO_DGC_MAX;
}

int16_t qorvo_celsius_to_cdeg(float celsius)
{
    if (!(celsius >= -100.0f && celsius <= 200.0f)) return QORVO_TEMP_UNAVAILABLE; /* also NaN */
    float scaled = celsius * 100.0f;
    return (int16_t)(scaled >= 0.0f ? scaled + 0.5f : scaled - 0.5f);
}

uint32_t qorvo_boot_id_mix(uint32_t uid0, uint32_t uid1, uint32_t uid2, uint32_t entropy)
{
    const uint32_t words[4] = {uid0, uid1, uid2, entropy};
    uint32_t h = 0x9E3779B9U;
    for (unsigned i = 0; i < 4U; i++) {
        h ^= words[i];
        h ^= h >> 16;
        h *= 0x85EBCA6BU;
        h ^= h >> 13;
        h *= 0xC2B2AE35U;
        h ^= h >> 16;
    }
    return h != 0U ? h : 1U;
}

static int rxq_json(char *buf, size_t cap, const char *prefix, const qorvo_rxq_t *q)
{
    return snprintf(buf, cap,
                    ",\"%sfp_index\":%u,\"%saccum\":%u,\"%spower\":%" PRIu32 ",\"%sf1\":%" PRIu32
                    ",\"%sf2\":%" PRIu32 ",\"%sf3\":%" PRIu32 ",\"%sdgc\":%u",
                    prefix, (unsigned)q->fp_index, prefix, (unsigned)q->accum_count, prefix, q->power,
                    prefix, q->f1, prefix, q->f2, prefix, q->f3, prefix, (unsigned)q->dgc);
}

int qorvo_format_range_json(char *buf, size_t cap, const qorvo_range_record_t *r)
{
    size_t used = 0;
    int n = snprintf(buf, cap,
        "{\"type\":\"range\",\"v\":%u,\"board\":%u,\"peer\":%u,\"seq\":%" PRIu32 ",\"time_ms\":%" PRIu32 ","
        "\"raw_m\":%.4f,\"corrected_m\":%.4f,\"valid\":true,\"radio_revision\":%" PRIu32 ","
        "\"ipatov_power\":%" PRIu32 ",\"ipatov_f1\":%" PRIu32 ",\"ipatov_f2\":%" PRIu32
        ",\"ipatov_f3\":%" PRIu32 ",\"ipatov_fp_index\":%u,\"ipatov_accum_count\":%u,"
        "\"ipatov_dgc\":%u,\"cia_diag1\":%" PRIu32 ",\"ra_dtu\":%" PRIu32 ",\"rb_dtu\":%" PRIu32 ",\"da_dtu\":%" PRIu32
        ",\"db_dtu\":%" PRIu32,
        QORVO_RECORD_VERSION, (unsigned)r->board, (unsigned)r->peer, r->seq, r->time_ms, r->raw_m,
        r->corrected_m, r->radio_revision, r->answer.power, r->answer.f1, r->answer.f2, r->answer.f3,
        (unsigned)r->answer.fp_index, (unsigned)r->answer.accum_count, (unsigned)r->answer.dgc,
        r->cia_diag1, r->ra_dtu, r->rb_dtu, r->da_dtu, r->db_dtu);
    if (n < 0 || (size_t)n >= cap) return -1;
    used = (size_t)n;

    if (r->has_peer) {
        n = rxq_json(buf + used, cap - used, "pl_", &r->poll);
        if (n < 0 || (size_t)n >= cap - used) return -1;
        used += (size_t)n;
        n = rxq_json(buf + used, cap - used, "fn_", &r->fin);
        if (n < 0 || (size_t)n >= cap - used) return -1;
        used += (size_t)n;
    }
    if (r->temp_init_cdeg != QORVO_TEMP_UNAVAILABLE) {
        n = snprintf(buf + used, cap - used, ",\"temp_init_cdeg\":%d", (int)r->temp_init_cdeg);
        if (n < 0 || (size_t)n >= cap - used) return -1;
        used += (size_t)n;
    }
    if (r->has_peer && r->temp_resp_cdeg != QORVO_TEMP_UNAVAILABLE) {
        n = snprintf(buf + used, cap - used, ",\"temp_resp_cdeg\":%d", (int)r->temp_resp_cdeg);
        if (n < 0 || (size_t)n >= cap - used) return -1;
        used += (size_t)n;
    }
    n = snprintf(buf + used, cap - used, ",\"boot\":\"%08" PRIx32 "\"}\r\n", r->boot_id);
    if (n < 0 || (size_t)n >= cap - used) return -1;
    return (int)(used + (size_t)n);
}

static int32_t sign24(const uint8_t *p)
{
    uint32_t v = (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16);
    return (v & 0x800000UL) ? (int32_t)v - 0x1000000L : (int32_t)v;
}

int qorvo_format_cir_json(char *buf, size_t cap, uint8_t board, uint32_t seq, uint32_t time_ms,
                          uint32_t boot_id, uint16_t fp_index, uint16_t first_tap,
                          const uint8_t *raw, uint16_t n)
{
    size_t used = 0;
    int w = snprintf(buf, cap,
        "{\"type\":\"cir\",\"v\":1,\"board\":%u,\"seq\":%" PRIu32 ",\"time_ms\":%" PRIu32
        ",\"boot\":\"%08" PRIx32 "\",\"fp_index\":%u,\"first_tap\":%u,\"n\":%u,\"re\":[",
        (unsigned)board, seq, time_ms, boot_id, (unsigned)fp_index, (unsigned)first_tap, (unsigned)n);
    if (w < 0 || (size_t)w >= cap) return -1;
    used = (size_t)w;
    for (int part = 0; part < 2; part++) {
        for (uint16_t i = 0; i < n; i++) {
            w = snprintf(buf + used, cap - used, "%s%" PRId32, i ? "," : "",
                         sign24(raw + 6U * i + 3U * (unsigned)part));
            if (w < 0 || (size_t)w >= cap - used) return -1;
            used += (size_t)w;
        }
        w = snprintf(buf + used, cap - used, "%s", part == 0 ? "],\"im\":[" : "]}\r\n");
        if (w < 0 || (size_t)w >= cap - used) return -1;
        used += (size_t)w;
    }
    return (int)used;
}

uint16_t qorvo_cir_window_start(uint16_t fp_index, uint16_t accumulator_len)
{
    uint16_t tap = (uint16_t)(fp_index >> 6);
    uint16_t start = tap > QORVO_CIR_PRE_TAPS ? (uint16_t)(tap - QORVO_CIR_PRE_TAPS) : 0U;
    if (accumulator_len > QORVO_CIR_WINDOW && start > accumulator_len - QORVO_CIR_WINDOW) {
        start = (uint16_t)(accumulator_len - QORVO_CIR_WINDOW);
    }
    return start;
}
