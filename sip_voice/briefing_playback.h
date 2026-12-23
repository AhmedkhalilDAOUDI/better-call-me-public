/* Controller policy: a stopped player is not evidence of delivery. */
#ifndef BRIEFING_PLAYBACK_H
#define BRIEFING_PLAYBACK_H
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static inline unsigned briefing_le16(const unsigned char *b) {
    return (unsigned)b[0] | (unsigned)b[1] << 8;
}
static inline uint32_t briefing_le32(const unsigned char *b) {
    return briefing_le16(b) | (uint32_t)briefing_le16(b+2) << 16;
}

/* PCM16 mono WAV; allow standard ancillary chunks, bound file and duration. */
static inline int briefing_wav_ms(const char *path) {
    FILE *wav = fopen(path, "rb");
    if (!wav) return -1;
    unsigned char h[16];
    int duration = -1;
    if (fseek(wav, 0, SEEK_END) || ftell(wav) > 12000000 || fseek(wav, 0, SEEK_SET)) goto done;
    if (fread(h, 1, 12, wav) != 12 || memcmp(h,"RIFF",4) || memcmp(h+8,"WAVE",4)) goto done;
    long end = (long)briefing_le32(h+4) + 8;
    unsigned rate = 0;
    while (ftell(wav) + 8 <= end && fread(h, 1, 8, wav) == 8) {
        long length = briefing_le32(h+4), offset = ftell(wav);
        if (offset + length + (length & 1) > end || length > 12000000) goto done;
        if (!memcmp(h,"fmt ",4)) {
            if (length < 16 || fread(h, 1, 16, wav) != 16 ||
                    briefing_le16(h) != 1 || briefing_le16(h+2) != 1 || briefing_le16(h+14) != 16)
                goto done;
            rate = briefing_le32(h+4);
            if (rate < 8000 || rate > 48000 || briefing_le16(h+12) != 2 || briefing_le32(h+8) != 2 * rate)
                goto done;
        } else if (!memcmp(h,"data",4)) {
            if (!rate || !length || length % 2 || fseek(wav, 0, SEEK_END) || ftell(wav) < end) goto done;
            int ms = (int)((length * (int64_t)1000 + 2 * rate - 1) / (2 * rate));
            if (ms > 0 && ms <= 120000) duration = ms;
            goto done;
        }
        if (fseek(wav, offset + length + (length & 1), SEEK_SET)) goto done;
    }
done:
    fclose(wav);
    return duration;
}

#define BRIEFING_DRAIN_MS 1200

enum briefing_decision { BRIEFING_WAIT, BRIEFING_COMPLETE, BRIEFING_EARLY_EOF, BRIEFING_STOPPED, BRIEFING_STALLED };

static inline enum briefing_decision briefing_progress(int expected, int64_t elapsed,
                                                          int64_t eof, int playing) {
    if (eof >= 0) {
        if (eof + 250 < expected)
            return BRIEFING_EARLY_EOF;
        return elapsed >= eof + BRIEFING_DRAIN_MS ? BRIEFING_COMPLETE : BRIEFING_WAIT;
    }
    if (elapsed >= expected + 5000) return BRIEFING_STALLED;
    if (elapsed >= 500 && !playing && elapsed + 1000 < expected)
        return BRIEFING_STOPPED;
    return BRIEFING_WAIT;
}
#endif
