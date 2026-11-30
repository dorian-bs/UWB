#ifndef QORVO_CONTROL_H
#define QORVO_CONTROL_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct {
    uint32_t revision;
    uint32_t period_ms;
    uint32_t channel;
    uint32_t preamble;
    uint32_t data_rate;
    uint32_t tx_power;
    /* Absolute DW register values, each limited to 0..65535. */
    uint32_t tx_ant_dly;
    uint32_t rx_ant_dly;
    /* Each TX exchange interval is period_ms plus a uniform random -jitter_ms..+jitter_ms (0 = off).
     * It breaks the fixed sampling cadence so periodic ranging errors do not alias to a tone. */
    uint32_t jitter_ms;
    bool running;
    /* Filled by the platform hook, never set by the host: identify this boot and firmware image. */
    uint32_t boot_id;
    const char *fw_build;
} qorvo_radio_state_t;

void qorvo_control_init(uint8_t board, bool responder);
/* Main-loop only: discard USB-session input/ACKs, not the actual radio state. */
void qorvo_control_reset_transport(void);
/* Main-loop only. Stops after one complete frame while its ACK is pending. */
size_t qorvo_control_receive(const uint8_t *data, size_t len);
void qorvo_control_process(void);
bool qorvo_control_ack_pending(void);
/* Loss diagnostics. 0 is the normal behaviour (queued logging, cycle-counter scheduling);
 * 1=legacy blocking log writes, 2=SysTick scheduling, 4=drop all text lines, 8=per-exchange
 * narration (A/B tests and bring-up). Resets the diagnostic counters; emit enables one
 * {"type":"diag"} line per second. */
void qorvo_diag_set(uint32_t flags, bool emit);
const qorvo_radio_state_t *qorvo_control_state(void);

/* Called for every well-formed host command (before it is executed): lets the platform seed the
 * boot id from something that varies between boots. Weak no-op by default. */
void qorvo_control_host_activity(void);
/* Raw CIR window around the first path every N-th exchange on the initiator; 0 = off. Not part of
 * the radio revision and not persisted (a reboot turns it off). Weak no-op by default. */
void qorvo_cir_set(uint32_t every);

/* Fixed platform hooks; no radio or transmit work happens in USB callbacks. */
void qorvo_control_read(qorvo_radio_state_t *state);
void qorvo_control_pause(void);
/* Called only while paused: switch between initiator (false) and responder (true) at run time. */
void qorvo_control_set_role(bool responder);
bool qorvo_control_apply(const qorvo_radio_state_t *requested);
bool qorvo_control_resume(void);
bool qorvo_control_send(const char *data, size_t len);

/* Non-volatile copy of the last applied settings (period, radio, delays). */
bool qorvo_settings_load(qorvo_radio_state_t *state);
bool qorvo_settings_save(const qorvo_radio_state_t *state);

#endif
