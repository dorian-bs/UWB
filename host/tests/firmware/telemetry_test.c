#include "qorvo_telemetry.h"
#include <assert.h>
#include <math.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>

static qorvo_range_record_t sample_record(void)
{
    qorvo_range_record_t r = {
        .board = 1, .peer = 2, .seq = 229086, .time_ms = 5730394, .raw_m = 0.9791, .corrected_m = 0.9791,
        .radio_revision = 7,
        .answer = {.fp_index = 47117, .accum_count = 459, .power = 699, .f1 = 38571, .f2 = 43546, .f3 = 25252, .dgc = 3},
        .cia_diag1 = 535487241, .ra_dtu = 83190451, .rb_dtu = 186639636, .da_dtu = 83189822, .db_dtu = 186639693,
        .has_peer = true,
        .poll = {.fp_index = 47301, .accum_count = 459, .power = 712, .f1 = 40001, .f2 = 44002, .f3 = 26003, .dgc = 2},
        .fin = {.fp_index = 47822, .accum_count = 460, .power = 4000000001U, .f1 = 70000, .f2 = 1, .f3 = 0, .dgc = 7},
        .temp_init_cdeg = 3412, .temp_resp_cdeg = -250, .boot_id = 0x0badf00dU,
    };
    return r;
}

static bool same_rxq(const qorvo_rxq_t *a, const qorvo_rxq_t *b) /* field by field: the struct has padding */
{
    return a->fp_index == b->fp_index && a->accum_count == b->accum_count && a->power == b->power &&
           a->f1 == b->f1 && a->f2 == b->f2 && a->f3 == b->f3 && a->dgc == b->dgc;
}

static void test_report_extension_roundtrip(void)
{
    qorvo_range_record_t r = sample_record();
    qorvo_report_ext_t in = {.poll = r.poll, .fin = r.fin, .temp_cdeg = -250}, out;
    uint8_t wire[QORVO_REPORT_EXT_LEN + 4];
    memset(wire, 0xEE, sizeof(wire));
    qorvo_report_ext_pack(wire, &in);
    assert(wire[QORVO_REPORT_EXT_LEN] == 0xEE); /* writes exactly the documented length */
    assert(wire[0] == QORVO_REPORT_EXT_VERSION);
    assert(qorvo_report_ext_unpack(wire, sizeof(wire), &out));
    assert(out.temp_cdeg == -250);
    assert(same_rxq(&out.poll, &in.poll));
    assert(same_rxq(&out.fin, &in.fin));
    assert(out.poll.dgc == 2 && out.fin.dgc == 7); /* the gain step of each reception survives the wire */
    assert(wire[3 + QORVO_RXQ_WIRE_LEN - 1] == 2 && wire[QORVO_REPORT_EXT_LEN - 1] == 7);
    assert(!qorvo_report_ext_unpack(wire, QORVO_REPORT_EXT_LEN - 1, &out)); /* truncated frame */
    wire[QORVO_REPORT_EXT_LEN - 1] = 8;
    assert(!qorvo_report_ext_unpack(wire, sizeof(wire), &out)); /* gain step out of range */
    wire[QORVO_REPORT_EXT_LEN - 1] = 7;
    wire[0] = 1;
    assert(!qorvo_report_ext_unpack(wire, sizeof(wire), &out)); /* the previous extension layout */
    wire[0] = 9;
    assert(!qorvo_report_ext_unpack(wire, sizeof(wire), &out)); /* unknown extension version */
}

static void test_temperature_and_boot_id(void)
{
    assert(qorvo_celsius_to_cdeg(34.126f) == 3413);
    assert(qorvo_celsius_to_cdeg(-2.504f) == -250);
    assert(qorvo_celsius_to_cdeg(500.0f) == QORVO_TEMP_UNAVAILABLE);
    assert(qorvo_celsius_to_cdeg(NAN) == QORVO_TEMP_UNAVAILABLE);
    uint32_t a = qorvo_boot_id_mix(1, 2, 3, 1000), b = qorvo_boot_id_mix(1, 2, 3, 1001);
    assert(a != 0 && b != 0 && a != b);
    assert(a == qorvo_boot_id_mix(1, 2, 3, 1000)); /* deterministic given its inputs */
    assert(qorvo_boot_id_mix(0, 0, 0, 0) != 0);
}

static void test_range_json_shape_and_limits(void)
{
    char buf[1024];
    qorvo_range_record_t r = sample_record();
    int n = qorvo_format_range_json(buf, sizeof(buf), &r);
    assert(n > 0 && (size_t)n == strlen(buf));
    assert(buf[0] == '{' && buf[n - 3] == '}' && buf[n - 2] == '\r' && buf[n - 1] == '\n');
    assert(strstr(buf, "\"v\":4"));
    assert(strstr(buf, "\"ipatov_accum_count\":459,\"ipatov_dgc\":3,\"cia_diag1\""));
    assert(strstr(buf, "\"pl_dgc\":2") && strstr(buf, "\"fn_dgc\":7"));
    assert(strstr(buf, "\"pl_fp_index\":47301"));
    assert(strstr(buf, "\"fn_power\":4000000001"));
    assert(strstr(buf, "\"temp_init_cdeg\":3412,\"temp_resp_cdeg\":-250"));
    assert(strstr(buf, "\"boot\":\"0badf00d\""));
    assert(strlen(buf) < 900); /* one log line is at most QORVO_LOG_LINE_MAX (1024) bytes */

    r.has_peer = false; /* old responder firmware: no peer diagnostics, no responder temperature */
    r.temp_init_cdeg = QORVO_TEMP_UNAVAILABLE;
    n = qorvo_format_range_json(buf, sizeof(buf), &r);
    assert(n > 0 && !strstr(buf, "pl_") && !strstr(buf, "temp_"));

    assert(qorvo_format_range_json(buf, 100, &r) == -1); /* never emits a truncated record */
}

static void test_cir_window(void)
{
    uint8_t raw[6 * 3] = {0};
    char buf[1024];
    raw[0] = 0x01; /* re[0] = 1 */
    raw[3] = 0xFF; raw[4] = 0xFF; raw[5] = 0xFF; /* im[0] = -1 */
    raw[6] = 0xFF; raw[7] = 0xFF; raw[8] = 0x03; /* re[1] = 262143 (18-bit max) */
    raw[12] = 0x00; raw[13] = 0x00; raw[14] = 0xFC; /* re[2] = -262144 */
    int n = qorvo_format_cir_json(buf, sizeof(buf), 1, 5, 1234, 0xAB, 47117, 728, raw, 3);
    assert(n > 0);
    assert(strstr(buf, "\"re\":[1,262143,-262144],\"im\":[-1,"));
    assert(qorvo_cir_window_start(47117, 1016) == (47117 >> 6) - QORVO_CIR_PRE_TAPS);
    assert(qorvo_cir_window_start(3 << 6, 1016) == 0);
    assert(qorvo_cir_window_start(1010 << 6, 1016) == 1016 - QORVO_CIR_WINDOW);
    uint8_t full[6 * QORVO_CIR_WINDOW] = {0};
    char big[1024];
    memset(full, 0x7F, sizeof(full)); /* worst case digits */
    assert(qorvo_format_cir_json(big, sizeof(big), 2, 4294967295U, 4294967295U, 0xFFFFFFFFU, 65535, 1000,
                                 full, QORVO_CIR_WINDOW) > 0);
}

int main(int argc, char **argv)
{
    if (argc > 1 && strcmp(argv[1], "emit") == 0) { /* lines for the host-side parser tests */
        char buf[1024];
        qorvo_range_record_t r = sample_record();
        fputs(qorvo_format_range_json(buf, sizeof(buf), &r) > 0 ? buf : "ERROR\n", stdout);
        r.has_peer = false;
        r.temp_init_cdeg = QORVO_TEMP_UNAVAILABLE;
        fputs(qorvo_format_range_json(buf, sizeof(buf), &r) > 0 ? buf : "ERROR\n", stdout);
        uint8_t raw[6 * 4] = {1, 0, 0, 2, 0, 0, 0xFF, 0xFF, 0xFF, 3, 0, 0, 4, 0, 0, 0xFE, 0xFF, 0xFF, 5, 0, 0, 6, 0, 0};
        fputs(qorvo_format_cir_json(buf, sizeof(buf), 1, 9, 4242, 0x0badf00dU, 47117, 728, raw, 4) > 0 ? buf : "ERROR\n",
              stdout);
        return 0;
    }
    test_report_extension_roundtrip();
    test_temperature_and_boot_id();
    test_range_json_shape_and_limits();
    test_cir_window();
    puts("native telemetry tests passed");
    return 0;
}
