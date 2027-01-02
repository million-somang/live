/**
 * Live Bridge — Mobile Audio 24kHz IMA-ADPCM Codec (window.MobileAudioCodec)
 *
 * Compresses 48kHz Int16 mono PCM (768 kbps) down to 24kHz 4-bit IMA-ADPCM (96 kbps, -87.5%).
 * Packet header (6 bytes, little-endian):
 *   [0]    0x49 ('I')
 *   [1]    0x41 ('A')
 *   [2..3] sample0 (Int16 LE) — first 24kHz sample AND initial predictor
 *   [4]    stepIndex (0..88)  — initial IMA step index before encoding sample 1
 *   [5]    flags (bit0 = 1 if (n24 - 1) is odd, meaning last byte has only low nibble)
 * Samples 1..n24-1 are packed low-nibble-first.
 */
(function (root) {
    'use strict';

    var STEP_TABLE = [
        7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
        19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
        50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
        130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
        337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
        876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
        2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358,
        5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
        15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767
    ];

    var INDEX_TABLE = [
        -1, -1, -1, -1, 2, 4, 6, 8,
        -1, -1, -1, -1, 2, 4, 6, 8
    ];

    function clampInt16(v) {
        if (v > 32767) return 32767;
        if (v < -32768) return -32768;
        return v;
    }

    function createImaAdpcm24kEncoder() {
        var stepIndex = 0;

        function reset() {
            stepIndex = 0;
        }

        function encodePcm48k(int16Array) {
            if (!int16Array || int16Array.length < 2) {
                return new Uint8Array(0);
            }
            var n24 = int16Array.length >> 1;
            var s0 = (int16Array[0] + int16Array[1]) >> 1;
            s0 = clampInt16(s0);

            var nRest = n24 - 1;
            var payloadBytes = (nRest + 1) >> 1;
            var out = new Uint8Array(6 + payloadBytes);

            var initStepIdx = stepIndex;
            if (initStepIdx < 0) initStepIdx = 0;
            else if (initStepIdx > 88) initStepIdx = 88;

            out[0] = 0x49; // 'I'
            out[1] = 0x41; // 'A'
            out[2] = s0 & 0xFF;
            out[3] = (s0 >> 8) & 0xFF;
            out[4] = initStepIdx;
            out[5] = nRest & 1;

            var predictor = s0;
            var idx = initStepIdx;
            var outPos = 6;
            var hasLow = false;
            var lowNib = 0;

            for (var i = 1; i < n24; i++) {
                var sample = (int16Array[i * 2] + int16Array[i * 2 + 1]) >> 1;
                var diff = sample - predictor;
                var code = 0;
                if (diff < 0) {
                    code = 8;
                    diff = -diff;
                }
                var step = STEP_TABLE[idx];
                var vpdiff = step >> 3;
                if (diff >= step) {
                    code |= 4;
                    diff -= step;
                    vpdiff += step;
                }
                step >>= 1;
                if (diff >= step) {
                    code |= 2;
                    diff -= step;
                    vpdiff += step;
                }
                step >>= 1;
                if (diff >= step) {
                    code |= 1;
                    vpdiff += step;
                }
                if (code & 8) {
                    predictor = clampInt16(predictor - vpdiff);
                } else {
                    predictor = clampInt16(predictor + vpdiff);
                }
                idx += INDEX_TABLE[code];
                if (idx < 0) idx = 0;
                else if (idx > 88) idx = 88;

                if (!hasLow) {
                    lowNib = code & 0x0F;
                    hasLow = true;
                } else {
                    out[outPos++] = lowNib | ((code & 0x0F) << 4);
                    hasLow = false;
                }
            }
            if (hasLow) {
                out[outPos] = lowNib;
            }
            stepIndex = idx;
            return out;
        }

        return {
            encodePcm48k: encodePcm48k,
            reset: reset,
            getStepIndex: function () { return stepIndex; }
        };
    }

    var api = {
        MAGIC0: 0x49,
        MAGIC1: 0x41,
        ENCODING_NAME: 'ima_adpcm_24k',
        STEP_TABLE: STEP_TABLE,
        INDEX_TABLE: INDEX_TABLE,
        createImaAdpcm24kEncoder: createImaAdpcm24kEncoder
    };

    if (typeof root !== 'undefined' && root) {
        root.MobileAudioCodec = api;
    }
    if (typeof module !== 'undefined' && module && module.exports) {
        module.exports = api;
    }
})(typeof window !== 'undefined' ? window : (typeof self !== 'undefined' ? self : globalThis));
