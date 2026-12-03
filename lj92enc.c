/* Minimal lossless JPEG (ITU T.81 process 14, SOF3) encoder for DNG tiles.
 * Encodes a 16-bit Bayer tile the way Adobe DNG Converter does:
 * 2 interleaved components, each width/2 wide, predictor 1, one shared
 * Huffman table built from the tile's statistics (Annex K.2, 16-bit limit).
 *
 * int lj92_encode_tile(const uint16_t *img, int width, int height, int stride,
 *                      uint8_t *out, int outcap)  -> bytes written, <0 on error
 */
#include <stdint.h>
#include <string.h>
#include <stdlib.h>

typedef struct { uint8_t *p; int n, cap; uint32_t acc; int nbits; int err; } bw_t;

static void put_byte(bw_t *b, uint8_t v) {
    if (b->n >= b->cap) { b->err = 1; return; }
    b->p[b->n++] = v;
}
static void put_bits(bw_t *b, uint32_t v, int n) {
    while (n > 0) {
        int take = n > 16 ? 16 : n;
        n -= take;
        b->acc = (b->acc << take) | ((v >> n) & ((1u << take) - 1));
        b->nbits += take;
        while (b->nbits >= 8) {
            uint8_t byte = (uint8_t)(b->acc >> (b->nbits - 8));
            put_byte(b, byte);
            if (byte == 0xFF) put_byte(b, 0x00);   /* byte stuffing */
            b->nbits -= 8;
        }
        b->acc &= (1u << b->nbits) - 1;
    }
}
static void flush_bits(bw_t *b) {
    if (b->nbits > 0) put_bits(b, (1u << (8 - b->nbits)) - 1, 8 - b->nbits); /* pad with 1s */
}

static int ssss_of(int d) {
    if (d == 0) return 0;
    if (d == -32768) return 16;
    unsigned a = (unsigned)(d < 0 ? -d : d);
    return 32 - __builtin_clz(a);
}

/* Prediction differences, wrapped mod 2^16 into [-32768, 32767]. */
static int diff_at(const uint16_t *img, int stride, int x, int y) {
    int px;
    if (x < 2) px = (y == 0) ? 32768 : img[(y - 1) * stride + x];      /* first sample of line */
    else       px = img[y * stride + x - 2];                            /* Ra of same component */
    int d = ((int)img[y * stride + x] - px) & 0xFFFF;
    return d >= 32768 ? d - 65536 : d;
}

/* JPEG Annex K.2: code sizes from frequencies, limited to 16 bits. */
static void build_table(long freq_in[17], uint8_t bits[17], uint8_t huffval[17], int *nval,
                        uint16_t code[17], uint8_t len[17]) {
    long freq[18]; int codesize[18], others[18];
    for (int i = 0; i < 17; i++) freq[i] = freq_in[i];
    freq[17] = 1;                          /* reserved symbol so no code is all 1s */
    for (int i = 0; i < 18; i++) { codesize[i] = 0; others[i] = -1; }
    for (;;) {
        int v1 = -1, v2 = -1;
        for (int i = 0; i < 18; i++) if (freq[i] > 0 && (v1 < 0 || freq[i] <= freq[v1])) v1 = i;
        for (int i = 0; i < 18; i++) if (i != v1 && freq[i] > 0 && (v2 < 0 || freq[i] <= freq[v2])) v2 = i;
        if (v2 < 0) break;
        freq[v1] += freq[v2]; freq[v2] = 0;
        codesize[v1]++; while (others[v1] >= 0) { v1 = others[v1]; codesize[v1]++; }
        others[v1] = v2;
        codesize[v2]++; while (others[v2] >= 0) { v2 = others[v2]; codesize[v2]++; }
    }
    int cnt[40] = {0};
    for (int i = 0; i < 18; i++) if (codesize[i]) cnt[codesize[i]]++;
    for (int i = 39; i > 16; i--) {
        while (cnt[i] > 0) {
            int j = i - 2; while (cnt[j] == 0) j--;
            cnt[i] -= 2; cnt[i - 1]++; cnt[j + 1] += 2; cnt[j]--;
        }
    }
    int i = 16; while (cnt[i] == 0) i--; cnt[i]--;   /* drop reserved symbol */
    memset(bits, 0, 17);
    for (int k = 1; k <= 16; k++) bits[k] = (uint8_t)cnt[k];
    /* huffval: symbols sorted by code size, then value */
    int n = 0;
    for (int sz = 1; sz <= 32; sz++)
        for (int s = 0; s < 17; s++) if (codesize[s] == sz) huffval[n++] = (uint8_t)s;
    *nval = n;
    /* canonical codes */
    memset(len, 0, 17); memset(code, 0, 17 * sizeof(uint16_t));
    int k = 0; uint16_t c = 0;
    for (int sz = 1; sz <= 16; sz++) {
        for (int m = 0; m < bits[sz]; m++, k++) { code[huffval[k]] = c++; len[huffval[k]] = (uint8_t)sz; }
        c <<= 1;
    }
}

int lj92_encode_tile(const uint16_t *img, int width, int height, int stride,
                     uint8_t *out, int outcap) {
    if (width % 2) return -1;
    long freq[17] = {0};
    for (int y = 0; y < height; y++)
        for (int x = 0; x < width; x++) freq[ssss_of(diff_at(img, stride, x, y))]++;

    uint8_t bits[17], huffval[17], len[17]; uint16_t code[17]; int nval;
    build_table(freq, bits, huffval, &nval, code, len);

    bw_t b = { out, 0, outcap, 0, 0, 0 };
    int cw = width / 2;
    /* SOI */ put_byte(&b, 0xFF); put_byte(&b, 0xD8);
    /* SOF3 */ put_byte(&b, 0xFF); put_byte(&b, 0xC3);
    put_byte(&b, 0); put_byte(&b, 14); put_byte(&b, 16);
    put_byte(&b, height >> 8); put_byte(&b, height & 0xFF);
    put_byte(&b, cw >> 8); put_byte(&b, cw & 0xFF);
    put_byte(&b, 2);
    put_byte(&b, 0); put_byte(&b, 0x11); put_byte(&b, 0);
    put_byte(&b, 1); put_byte(&b, 0x11); put_byte(&b, 0);
    /* DHT */ put_byte(&b, 0xFF); put_byte(&b, 0xC4);
    int lh = 2 + 1 + 16 + nval;
    put_byte(&b, lh >> 8); put_byte(&b, lh & 0xFF); put_byte(&b, 0x00);
    for (int i = 1; i <= 16; i++) put_byte(&b, bits[i]);
    for (int i = 0; i < nval; i++) put_byte(&b, huffval[i]);
    /* SOS */ put_byte(&b, 0xFF); put_byte(&b, 0xDA);
    put_byte(&b, 0); put_byte(&b, 10); put_byte(&b, 2);
    put_byte(&b, 0); put_byte(&b, 0x00);
    put_byte(&b, 1); put_byte(&b, 0x00);
    put_byte(&b, 1); put_byte(&b, 0); put_byte(&b, 0);   /* Ss=1 predictor, Se=0, Ah/Al=0 */

    for (int y = 0; y < height; y++)
        for (int x = 0; x < width; x++) {
            int d = diff_at(img, stride, x, y);
            int s = ssss_of(d);
            put_bits(&b, code[s], len[s]);
            if (s && s < 16) {
                uint32_t v = d < 0 ? (uint32_t)(d + (1 << s) - 1) : (uint32_t)d;
                put_bits(&b, v, s);
            }
        }
    flush_bits(&b);
    /* EOI */ put_byte(&b, 0xFF); put_byte(&b, 0xD9);
    return b.err ? -2 : b.n;
}
