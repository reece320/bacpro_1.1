/*
 * bacnet-stack's MS/TP frame encoder and Receive Frame state machine, driven
 * line by line from stdin, for tests/test_conformance_independent_mstp_frames.py.
 *
 * Test-only.  It is compiled against a bacnet-stack source tree and its
 * apps/lib/libbacnet.a (the tree CI builds bacserv from), so the frames and
 * the receive verdicts come from bacnet-stack's own mstp.c and crc.c, not
 * from bacpro.  Time is virtual: the test says when each octet arrives.
 *
 * Commands (one per line; every answer ends with a line "ok"):
 *   config STATION BUFSIZE  fresh receive state, This_Station, buffer size;
 *                           answers "tframe_abort N" (milliseconds)
 *   at MS                   the clock moves to MS; the state machine runs
 *                           once with no octet (where a silence is noticed)
 *   rx HEX                  each octet arrives now, one state machine step
 *                           per octet
 *   frame TYPE DEST SRC HEX MSTP_Create_Frame; answers "bytes HEX" or
 *                           "bytes none" when it refuses ("-" = no data)
 *   long TYPE DEST SRC HEX  a standard frame of any length, laid out and
 *                           CRC'd with crc.c exactly as MSTP_Create_Frame
 *                           does below 502 octets (MSTP_Create_Frame itself
 *                           turns a longer one into an extended frame)
 * Receive events: "valid TYPE DEST SRC LEN HEX", "notforus TYPE DEST SRC LEN"
 * and "invalid".
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "bacnet/datalink/crc.h"
#include "bacnet/datalink/mstp.h"
#include "bacnet/datalink/mstpdef.h"

static struct mstp_port_struct_t port;
static uint8_t *input;
static uint32_t now_ms;
static uint32_t reset_ms;

static uint32_t silence(void *arg)
{
    (void)arg;
    return now_ms - reset_ms;
}

static void silence_reset(void *arg)
{
    (void)arg;
    reset_ms = now_ms;
}

/* The master node state machine is not used; these satisfy the linker
   without pulling bacnet-stack's serial port code in. */
uint16_t MSTP_Put_Receive(struct mstp_port_struct_t *p)
{
    (void)p;
    return 0;
}

uint16_t MSTP_Get_Send(struct mstp_port_struct_t *p, unsigned timeout)
{
    (void)p;
    (void)timeout;
    return 0;
}

uint16_t MSTP_Get_Reply(struct mstp_port_struct_t *p, unsigned timeout)
{
    (void)p;
    (void)timeout;
    return 0;
}

void MSTP_Send_Frame(struct mstp_port_struct_t *p, const uint8_t *b, uint16_t n)
{
    (void)p;
    (void)b;
    (void)n;
}

static size_t unhex(const char *text, uint8_t *out, size_t room)
{
    size_t n = 0;
    unsigned value;

    if (strcmp(text, "-") == 0) {
        return 0;
    }
    while (text[0] && text[1] && n < room && sscanf(text, "%2x", &value) == 1) {
        out[n++] = (uint8_t)value;
        text += 2;
    }
    return n;
}

/* MSTP_Create_Frame's standard (non-COBS) path, without its length limit. */
static size_t long_frame(uint8_t *out, uint8_t type, uint8_t dest, uint8_t src,
    const uint8_t *data, size_t len)
{
    uint8_t crc8 = 0xFF;
    uint16_t crc16 = 0xFFFF;
    size_t i;

    out[0] = 0x55;
    out[1] = 0xFF;
    out[2] = type;
    out[3] = dest;
    out[4] = src;
    out[5] = (uint8_t)(len >> 8);
    out[6] = (uint8_t)(len & 0xFF);
    for (i = 2; i < 7; i++) {
        crc8 = CRC_Calc_Header(out[i], crc8);
    }
    out[7] = (uint8_t)~crc8;
    if (len == 0) {
        return 8;
    }
    for (i = 0; i < len; i++) {
        out[8 + i] = data[i];
        crc16 = CRC_Calc_Data(data[i], crc16);
    }
    crc16 = (uint16_t)~crc16;
    out[8 + len] = (uint8_t)(crc16 & 0xFF);
    out[9 + len] = (uint8_t)(crc16 >> 8);
    return 10 + len;
}

static void report(void)
{
    unsigned i;

    if (port.ReceivedValidFrame) {
        port.ReceivedValidFrame = 0;
        printf("valid %u %u %u %u ", port.FrameType, port.DestinationAddress,
            port.SourceAddress, port.DataLength);
        for (i = 0; i < port.DataLength && i < port.InputBufferSize; i++) {
            printf("%02x", port.InputBuffer[i]);
        }
        printf("\n");
    }
    if (port.ReceivedValidFrameNotForUs) {
        port.ReceivedValidFrameNotForUs = 0;
        printf("notforus %u %u %u %u\n", port.FrameType,
            port.DestinationAddress, port.SourceAddress, port.DataLength);
    }
    if (port.ReceivedInvalidFrame) {
        port.ReceivedInvalidFrame = 0;
        printf("invalid\n");
    }
}

int main(void)
{
    static char line[20000];
    static uint8_t octets[8192];
    static uint8_t frame[8192];
    char word[16];
    char hex[16384];
    unsigned a, b, c, d;
    size_t n, i;

    while (fgets(line, sizeof(line), stdin)) {
        if (sscanf(line, "config %u %u", &a, &b) == 2) {
            free(input);
            input = calloc(b ? b : 1, 1);
            memset(&port, 0, sizeof(port));
            port.receive_state = MSTP_RECEIVE_STATE_IDLE;
            port.InputBuffer = input;
            port.InputBufferSize = (uint16_t)b;
            port.This_Station = (uint8_t)a;
            port.Tframe_abort = DEFAULT_Tframe_abort;
            port.SilenceTimer = silence;
            port.SilenceTimerReset = silence_reset;
            reset_ms = now_ms;
            printf("tframe_abort %u\n", port.Tframe_abort);
        } else if (sscanf(line, "at %u", &a) == 1) {
            now_ms = a;
            MSTP_Receive_Frame_FSM(&port);
            report();
        } else if (sscanf(line, "rx %16383s", hex) == 1) {
            n = unhex(hex, octets, sizeof(octets));
            for (i = 0; i < n; i++) {
                port.DataRegister = octets[i];
                port.DataAvailable = 1;
                MSTP_Receive_Frame_FSM(&port);
                report();
            }
        } else if (sscanf(line, "frame %u %u %u %16383s", &a, &b, &c, hex) == 4) {
            n = unhex(hex, octets, sizeof(octets));
            d = MSTP_Create_Frame(frame, sizeof(frame), (uint8_t)a, (uint8_t)b,
                (uint8_t)c, n ? octets : NULL, (uint16_t)n);
            printf("bytes ");
            if (d == 0) {
                printf("none");
            }
            for (i = 0; i < d; i++) {
                printf("%02x", frame[i]);
            }
            printf("\n");
        } else if (sscanf(line, "long %u %u %u %16383s", &a, &b, &c, hex) == 4) {
            n = unhex(hex, octets, sizeof(octets));
            d = (unsigned)long_frame(frame, (uint8_t)a, (uint8_t)b, (uint8_t)c,
                octets, n);
            printf("bytes ");
            for (i = 0; i < d; i++) {
                printf("%02x", frame[i]);
            }
            printf("\n");
        } else if (sscanf(line, "%15s", word) == 1) {
            printf("error unknown command %s\n", word);
        }
        printf("ok\n");
        fflush(stdout);
    }
    free(input);
    return 0;
}
