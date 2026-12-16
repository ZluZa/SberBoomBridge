// Temporary stdin PCM sink for an authorized development TV. No networking,
// recording, audio focus, routing requests, volume changes or background service.
#include <aaudio/AAudio.h>
#include <stddef.h>

extern __PTRDIFF_TYPE__ read(int, void *, size_t);
extern int usleep(unsigned int);

int main(void) {
    AAudioStreamBuilder *builder = NULL;
    AAudioStream *stream = NULL;
    if (AAudio_createStreamBuilder(&builder) != AAUDIO_OK) return 20;
    AAudioStreamBuilder_setDirection(builder, AAUDIO_DIRECTION_OUTPUT);
    AAudioStreamBuilder_setSharingMode(builder, AAUDIO_SHARING_MODE_SHARED);
    AAudioStreamBuilder_setFormat(builder, AAUDIO_FORMAT_PCM_I16);
    AAudioStreamBuilder_setSampleRate(builder, 48000);
    AAudioStreamBuilder_setChannelCount(builder, 2);
    int status = AAudioStreamBuilder_openStream(builder, &stream);
    AAudioStreamBuilder_delete(builder);
    if (status != AAUDIO_OK) return 21;
    int result = 0;
    if (AAudioStream_getSharingMode(stream) != AAUDIO_SHARING_MODE_SHARED ||
        AAudioStream_getFormat(stream) != AAUDIO_FORMAT_PCM_I16 ||
        AAudioStream_getChannelCount(stream) != 2 || AAudioStream_getSampleRate(stream) != 48000) {
        result = 22;
        goto cleanup;
    }
    if (AAudioStream_requestStart(stream) != AAUDIO_OK) {
        result = 23;
        goto cleanup;
    }
    for (;;) {
        int16_t block[960 * 2];
        size_t used = 0;
        while (used < sizeof(block)) {
            __PTRDIFF_TYPE__ n = read(0, ((unsigned char *)block)+used, sizeof(block)-used);
            if (n <= 0) {
                if (n < 0 || used) result = 24;
                else usleep(200000); // Allow the last short test note to drain.
                goto cleanup;
            }
            used += (size_t)n;
        }
        for (int frames=0; frames < 960;) {
            int n = AAudioStream_write(stream, block + 2 * frames, 960-frames, 500000000LL);
            if (n <= 0) { result = 25; goto cleanup; }
            frames += n;
        }
    }
cleanup:
    AAudioStream_requestStop(stream);
    AAudioStream_close(stream);
    return result;
}
