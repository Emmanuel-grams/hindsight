/* Filters on a sound source, like OBS's: a chain run on the source's sound as it's recorded, in place.

   The chain is given as text, a filter a line: "<id> <kind> <value> <value> ...". It can be changed while sound runs
   through it: a filter that keeps its id and kind keeps what it has learnt and where it is (a compressor doesn't jump
   while its threshold is dragged, noise suppression keeps the noise it measured). Kinds and their values:

     gain        gain dB
     invert      -
     noise       suppression dB (0 or less): steady noise measured while it runs and taken out (11 ms late; told back)
     gate        open dB, close dB, attack ms, hold ms, release ms
     expander    ratio, threshold dB, attack ms, release ms, output gain dB
     compressor  ratio, threshold dB, attack ms, release ms, output gain dB
     limiter     threshold dB, release ms
     eq          low dB (below 800 Hz), middle dB, high dB (above 5 kHz)
     lowcut      frequency Hz (24 dB an octave)
     highcut     frequency Hz (24 dB an octave)

   Sound comes in the capture's own format (32-bit float, or 16, 24 or 32-bit integers) and goes back in it. One lock per
   chain: the caller's thread changes it, the feed's thread runs it. Included by egcapture.c. */

#define FX_MAX 32
#define FX_CH 8
#define FX_P 6
#define NS_N 512                    /* noise suppression's window: 10.7 ms at 48 kHz, half of it the step */
#define NS_H (NS_N / 2)
#define NS_B (NS_N / 2 + 1)

enum { FX_GAIN, FX_INVERT, FX_NOISE, FX_GATE, FX_EXPANDER, FX_COMPRESSOR, FX_LIMITER, FX_EQ, FX_LOWCUT, FX_HIGHCUT,
       FX_KINDS };
static const char *fx_kind_names[FX_KINDS] = {"gain", "invert", "noise", "gate", "expander", "compressor", "limiter",
                                              "eq", "lowcut", "highcut"};

typedef struct NoiseState {
    float in[FX_CH][NS_N];          /* the last window in: its second half fills as sound comes */
    float ola[FX_CH][NS_N];         /* windows added together */
    float out[FX_CH][NS_H];         /* finished: what goes out during this step */
    double re[FX_CH][NS_N], im[FX_CH][NS_N];
    double noise[NS_B], prev_gain[NS_B], prev_post[NS_B];
    int fill;                       /* samples in since the last window */
    long frames;
} NoiseState;

typedef struct Fx {
    int id, kind;
    double p[FX_P];                 /* the values given */
    double k[6];                    /* worked out from them */
    Biquad bq[3];
    int nbq;
    double z[3][FX_CH][2];          /* the biquads' state, each channel */
    double env, att, held;          /* dynamics: level followed, gate's opening, time held */
    int open;
    NoiseState *ns;
} Fx;

typedef struct FxChain {
    CRITICAL_SECTION cs;
    int rate;
    int n;
    Fx *fx;
    float *buf;                     /* integer formats: the sound as floats while the filters run */
    int buf_len;
    double peak[2][2], sq[2][2];    /* after the filters, since each of two readers last asked */
    long long sq_n[2];
} FxChain;

/* ---- the FFT for noise suppression (radix 2, NS_N points) */
static double ns_cos[NS_N / 2], ns_sin[NS_N / 2], ns_win[NS_N];
static int ns_rev[NS_N];
static INIT_ONCE ns_once = INIT_ONCE_STATIC_INIT;

static BOOL CALLBACK ns_init(PINIT_ONCE once, PVOID p, PVOID *ctx) {
    (void)once; (void)p; (void)ctx;
    int bits = 0;
    while ((1 << bits) < NS_N) bits++;
    for (int i = 0; i < NS_N; i++) {
        int r = 0;
        for (int b = 0; b < bits; b++) if (i >> b & 1) r |= 1 << (bits - 1 - b);
        ns_rev[i] = r;
        ns_win[i] = sqrt(0.5 - 0.5 * cos(2 * PI * i / NS_N));     /* square root of a periodic Hann: in and out */
    }
    for (int i = 0; i < NS_N / 2; i++) { ns_cos[i] = cos(2 * PI * i / NS_N); ns_sin[i] = sin(2 * PI * i / NS_N); }
    return TRUE;
}

static void ns_fft(double *re, double *im, int inverse) {
    for (int i = 0; i < NS_N; i++) {
        int j = ns_rev[i];
        if (j > i) { double t = re[i]; re[i] = re[j]; re[j] = t; t = im[i]; im[i] = im[j]; im[j] = t; }
    }
    for (int len = 2; len <= NS_N; len <<= 1) {
        int half = len / 2, step = NS_N / len;
        for (int i = 0; i < NS_N; i += len)
            for (int k = 0; k < half; k++) {
                double wr = ns_cos[k * step], wi = inverse ? ns_sin[k * step] : -ns_sin[k * step];
                double *ar = re + i + k, *ai = im + i + k, *br = re + i + k + half, *bi = im + i + k + half;
                double xr = *br * wr - *bi * wi, xi = *br * wi + *bi * wr;
                *br = *ar - xr; *bi = *ai - xi; *ar += xr; *ai += xi;
            }
    }
    if (inverse) for (int i = 0; i < NS_N; i++) { re[i] /= NS_N; im[i] /= NS_N; }
}

/* one window: the noise measured (it follows the quietest the sound gets, slowly up when it's louder for long), each
   band kept as much as the sound in it stands above the noise (a Wiener gain with decision-directed SNR), never less
   than the suppression chosen */
static void ns_window(NoiseState *s, int ch, double floor_gain) {
    double pw[NS_B], g[NS_B];
    for (int c = 0; c < ch; c++) {
        for (int i = 0; i < NS_N; i++) { s->re[c][i] = s->in[c][i] * ns_win[i]; s->im[c][i] = 0; }
        ns_fft(s->re[c], s->im[c], 0);
    }
    for (int k = 0; k < NS_B; k++) {
        double p = 0;
        for (int c = 0; c < ch; c++) p += s->re[c][k] * s->re[c][k] + s->im[c][k] * s->im[c][k];
        pw[k] = p / ch + 1e-20;
    }
    s->frames++;
    for (int k = 0; k < NS_B; k++) {
        double *n = &s->noise[k];
        if (s->frames <= 1) *n = pw[k];
        else if (s->frames <= 20) *n = (*n * (s->frames - 1) + fmin(pw[k], *n * 4)) / s->frames;   /* the start */
        else if (pw[k] < *n) *n = 0.7 * *n + 0.3 * pw[k];             /* quieter: down quickly */
        else if (pw[k] < *n * 4) *n = 0.98 * *n + 0.02 * pw[k];       /* about the noise: learnt slowly */
        else *n *= 1.0015;                                            /* sound over it: drifts up (~1 dB a second) */
        double post = pw[k] / (*n * 2.0 + 1e-20);                     /* over the measured noise: it varies */
        double prio = 0.98 * s->prev_gain[k] * s->prev_gain[k] * s->prev_post[k] + 0.02 * fmax(post - 1, 0);
        double gain = prio / (1 + prio);
        s->prev_gain[k] = gain;
        s->prev_post[k] = post;
        g[k] = gain;
    }
    for (int k = 0; k < NS_B; k++) {                                  /* smoothed across bands: less "musical" noise */
        double a = g[k > 0 ? k - 1 : k], b = g[k], c2 = g[k < NS_B - 1 ? k + 1 : k];
        pw[k] = fmax(floor_gain, 0.25 * a + 0.5 * b + 0.25 * c2);
    }
    for (int c = 0; c < ch; c++) {
        for (int k = 0; k < NS_N; k++) {
            double gk = pw[k < NS_B ? k : NS_N - k];
            s->re[c][k] *= gk;
            s->im[c][k] *= gk;
        }
        ns_fft(s->re[c], s->im[c], 1);
        for (int i = 0; i < NS_N; i++) s->ola[c][i] += (float)(s->re[c][i] * ns_win[i]);
        memcpy(s->out[c], s->ola[c], sizeof(float) * NS_H);
        memmove(s->ola[c], s->ola[c] + NS_H, sizeof(float) * NS_H);
        memset(s->ola[c] + NS_H, 0, sizeof(float) * NS_H);
        memmove(s->in[c], s->in[c] + NS_H, sizeof(float) * NS_H);
    }
}

/* ---- biquads (RBJ's cookbook) */
static Biquad fx_bq(int type, double rate, double f, double q, double db) {
    Biquad b = {1, 0, 0, 0, 0};
    f = fmin(fmax(f, 10), rate * 0.45);
    double w = 2 * PI * f / rate, cw = cos(w), sw = sin(w), A = pow(10, db / 40), alpha = sw / (2 * q);
    double b0, b1, b2, a0, a1, a2;
    if (type == 0) {                        /* high-pass */
        b0 = (1 + cw) / 2; b1 = -(1 + cw); b2 = (1 + cw) / 2; a0 = 1 + alpha; a1 = -2 * cw; a2 = 1 - alpha;
    } else if (type == 1) {                 /* low-pass */
        b0 = (1 - cw) / 2; b1 = 1 - cw; b2 = (1 - cw) / 2; a0 = 1 + alpha; a1 = -2 * cw; a2 = 1 - alpha;
    } else if (type == 2) {                 /* peak */
        b0 = 1 + alpha * A; b1 = -2 * cw; b2 = 1 - alpha * A; a0 = 1 + alpha / A; a1 = -2 * cw; a2 = 1 - alpha / A;
    } else {                                /* 3: low shelf, 4: high shelf (q is the slope) */
        double s = 2 * sqrt(A) * (sw / 2) * sqrt((A + 1 / A) * (1 / q - 1) + 2);
        if (type == 3) {
            b0 = A * ((A + 1) - (A - 1) * cw + s); b1 = 2 * A * ((A - 1) - (A + 1) * cw); b2 = A * ((A + 1) - (A - 1) * cw - s);
            a0 = (A + 1) + (A - 1) * cw + s; a1 = -2 * ((A - 1) + (A + 1) * cw); a2 = (A + 1) + (A - 1) * cw - s;
        } else {
            b0 = A * ((A + 1) + (A - 1) * cw + s); b1 = -2 * A * ((A - 1) + (A + 1) * cw); b2 = A * ((A + 1) + (A - 1) * cw - s);
            a0 = (A + 1) - (A - 1) * cw + s; a1 = 2 * ((A - 1) - (A + 1) * cw); a2 = (A + 1) - (A - 1) * cw - s;
        }
    }
    b.b0 = b0 / a0; b.b1 = b1 / a0; b.b2 = b2 / a0; b.a1 = a1 / a0; b.a2 = a2 / a0;
    return b;
}

static double fx_db(double db) { return pow(10, db / 20); }
static double fx_coef(double ms, int rate) { return ms <= 0 ? 0 : exp(-1.0 / (ms / 1000.0 * rate)); }

/* the values given made into what the filter uses */
static void fx_prepare(Fx *f, int rate) {
    double *p = f->p;
    f->nbq = 0;
    switch (f->kind) {
    case FX_GAIN: f->k[0] = fx_db(p[0]); break;
    case FX_NOISE: f->k[0] = fx_db(fmin(p[0], 0)); break;
    case FX_GATE:
        f->k[0] = fx_db(p[0]); f->k[1] = fx_db(p[1]);
        f->k[2] = p[2] > 0 ? 1.0 / (p[2] / 1000.0 * rate) : 1;      /* opening a sample */
        f->k[3] = p[3] / 1000.0;                                   /* held, seconds */
        f->k[4] = p[4] > 0 ? 1.0 / (p[4] / 1000.0 * rate) : 1;      /* closing a sample */
        f->k[5] = fx_coef(20, rate);                               /* the level it follows falls back in ~20 ms */
        break;
    case FX_EXPANDER: case FX_COMPRESSOR:
        f->k[0] = fmax(p[0], 1); f->k[1] = p[1];
        f->k[2] = fx_coef(p[2], rate); f->k[3] = fx_coef(p[3], rate); f->k[4] = p[4];
        break;
    case FX_LIMITER: f->k[0] = fx_db(fmin(p[0], 0)); f->k[1] = fx_coef(fmax(p[1], 1), rate); break;
    case FX_EQ:
        f->bq[0] = fx_bq(3, rate, 800, 1.0, p[0]);
        f->bq[1] = fx_bq(2, rate, 2000, 0.5, p[1]);
        f->bq[2] = fx_bq(4, rate, 5000, 1.0, p[2]);
        f->nbq = 3;
        break;
    case FX_LOWCUT: case FX_HIGHCUT:                               /* two Butterworth stages: 24 dB an octave */
        f->bq[0] = fx_bq(f->kind == FX_LOWCUT ? 0 : 1, rate, p[0], 0.5412, 0);
        f->bq[1] = fx_bq(f->kind == FX_LOWCUT ? 0 : 1, rate, p[0], 1.3066, 0);
        f->nbq = 2;
        break;
    }
}

static void fx_run_one(Fx *f, float *x, int frames, int ch, int rate) {
    int i, c;
    switch (f->kind) {
    case FX_GAIN: {
        float g = (float)f->k[0];
        for (i = 0; i < frames * ch; i++) x[i] *= g;
        break;
    }
    case FX_INVERT:
        for (i = 0; i < frames * ch; i++) x[i] = -x[i];
        break;
    case FX_NOISE: {
        NoiseState *s = f->ns;
        if (!s) break;
        int nc = ch < FX_CH ? ch : FX_CH;
        for (i = 0; i < frames; i++) {
            for (c = 0; c < nc; c++) {
                float v = x[i * ch + c];
                x[i * ch + c] = s->out[c][s->fill];
                s->in[c][NS_H + s->fill] = v;
            }
            if (++s->fill == NS_H) { ns_window(s, nc, f->k[0]); s->fill = 0; }
        }
        break;
    }
    case FX_GATE: {
        double dt = 1.0 / rate;
        for (i = 0; i < frames; i++) {
            double cur = 0;
            for (c = 0; c < ch; c++) cur = fmax(cur, fabs(x[i * ch + c]));
            f->env = fmax(cur, f->env * f->k[5]);
            if (!f->open && f->env > f->k[0]) f->open = 1;
            else if (f->open && f->env < f->k[1]) { f->open = 0; f->held = 0; }
            if (f->open) f->att = fmin(1, f->att + f->k[2]);
            else if ((f->held += dt) > f->k[3]) f->att = fmax(0, f->att - f->k[4]);
            for (c = 0; c < ch; c++) x[i * ch + c] *= (float)f->att;
        }
        break;
    }
    case FX_EXPANDER: case FX_COMPRESSOR: {
        double ratio = f->k[0], thr = f->k[1], up = f->k[2], down = f->k[3], out = f->p[4];
        int comp = f->kind == FX_COMPRESSOR;
        for (i = 0; i < frames; i++) {
            double cur = 0;
            for (c = 0; c < ch; c++) cur = fmax(cur, fabs(x[i * ch + c]));
            f->env = cur > f->env ? cur + up * (f->env - cur) : cur + down * (f->env - cur);
            double lv = 20 * log10(f->env + 1e-12), g;
            if (comp) g = lv > thr ? (1 - 1 / ratio) * (thr - lv) : 0;
            else g = lv < thr ? fmax((ratio - 1) * (lv - thr), -96) : 0;
            float m = (float)fx_db(g + out);
            for (c = 0; c < ch; c++) x[i * ch + c] *= m;
        }
        break;
    }
    case FX_LIMITER: {
        double thr = f->k[0], rel = f->k[1];
        for (i = 0; i < frames; i++) {
            double cur = 0;
            for (c = 0; c < ch; c++) cur = fmax(cur, fabs(x[i * ch + c]));
            f->env = fmax(cur, f->env * rel);
            if (f->env > thr) {
                float m = (float)(thr / f->env);
                for (c = 0; c < ch; c++) x[i * ch + c] *= m;
            }
        }
        break;
    }
    default:
        for (int b = 0; b < f->nbq; b++) {
            Biquad q = f->bq[b];
            for (c = 0; c < ch && c < FX_CH; c++) {
                double s1 = f->z[b][c][0], s2 = f->z[b][c][1];
                for (i = 0; i < frames; i++) {
                    double v = x[i * ch + c], y = q.b0 * v + s1;
                    s1 = q.b1 * v - q.a1 * y + s2;
                    s2 = q.b2 * v - q.a2 * y;
                    x[i * ch + c] = (float)y;
                }
                if (!isfinite(s1) || !isfinite(s2)) s1 = s2 = 0;
                f->z[b][c][0] = s1; f->z[b][c][1] = s2;
            }
        }
    }
}

API void *egc_fx_new(int rate) {
    InitOnceExecuteOnce(&ns_once, ns_init, NULL, NULL);
    FxChain *h = (FxChain *)calloc(1, sizeof(FxChain));
    if (!h) return NULL;
    InitializeCriticalSection(&h->cs);
    h->rate = rate > 0 ? rate : 48000;
    return h;
}

static void fx_free_list(Fx *fx, int n) {
    for (int i = 0; i < n; i++) free(fx[i].ns);
    free(fx);
}

/* The chain from its text (see the top). Returns how late the sound comes out of it, in frames (noise suppression). */
API int egc_fx_set(void *hp, const char *spec) {
    FxChain *h = (FxChain *)hp;
    if (!h) return 0;
    Fx *fx = (Fx *)calloc(FX_MAX, sizeof(Fx));
    if (!fx) return 0;
    int n = 0, late = 0;
    const char *s = spec ? spec : "";
    char kind[32];
    while (*s && n < FX_MAX) {
        const char *end = strchr(s, '\n');
        int len = end ? (int)(end - s) : (int)strlen(s);
        char line[256];
        if (len > 255) len = 255;
        memcpy(line, s, len);
        line[len] = 0;
        s += len + (end ? 1 : 0);
        Fx f;
        memset(&f, 0, sizeof f);
        int used = 0;
        if (sscanf(line, "%d %31s%n", &f.id, kind, &used) < 2) continue;
        f.kind = -1;
        for (int k = 0; k < FX_KINDS; k++) if (!strcmp(kind, fx_kind_names[k])) f.kind = k;
        if (f.kind < 0) continue;
        char *rest = line + used;
        for (int j = 0; j < FX_P; j++) {
            char *after;
            double v = strtod(rest, &after);
            if (after == rest) break;
            f.p[j] = isfinite(v) ? v : 0;
            rest = after;
        }
        fx[n++] = f;
    }
    EnterCriticalSection(&h->cs);
    for (int i = 0; i < n; i++) {
        Fx *f = &fx[i];
        for (int j = 0; j < h->n; j++) {
            Fx *o = &h->fx[j];
            if (o->id == f->id && o->kind == f->kind) {             /* the same filter: it keeps its state */
                double p[FX_P];
                memcpy(p, f->p, sizeof p);
                *f = *o;
                memcpy(f->p, p, sizeof p);
                o->ns = NULL;
                o->id = -1;
                break;
            }
        }
        if (f->kind == FX_NOISE) {
            if (!f->ns) f->ns = (NoiseState *)calloc(1, sizeof(NoiseState));
            late += NS_N;
        }
        fx_prepare(f, h->rate);
    }
    Fx *old = h->fx;
    int old_n = h->n;
    h->fx = fx;
    h->n = n;
    LeaveCriticalSection(&h->cs);
    if (old) fx_free_list(old, old_n);
    return late;
}

static float fx_in(const unsigned char *p, int bits) {
    if (bits == 16) { short y; memcpy(&y, p, 2); return y / 32768.0f; }
    if (bits == 24) return ((int)((unsigned)p[0] << 8 | (unsigned)p[1] << 16 | (unsigned)p[2] << 24) >> 8) / 8388608.0f;
    int y; memcpy(&y, p, 4); return (float)(y / 2147483648.0);
}

static void fx_out(unsigned char *p, int bits, float v) {
    double x = v > 1 ? 1 : v < -1 ? -1 : v;
    if (bits == 16) { short y = (short)(x >= 1 ? 32767 : lrint(x * 32768)); memcpy(p, &y, 2); }
    else if (bits == 24) {
        int y = (int)(x >= 1 ? 8388607 : lrint(x * 8388608));
        p[0] = (unsigned char)(y & 255); p[1] = (unsigned char)(y >> 8 & 255); p[2] = (unsigned char)(y >> 16 & 255);
    } else { int y = (int)(x >= 1 ? 2147483647 : llrint(x * 2147483648.0)); memcpy(p, &y, 4); }
}

/* The chain run on sound in the capture's own format, in place. */
API void egc_fx_run(void *hp, unsigned char *data, int frames, int ch, int bits, int flt) {
    FxChain *h = (FxChain *)hp;
    if (!h || frames <= 0 || ch <= 0) return;
    EnterCriticalSection(&h->cs);
    float *x;
    int bps = bits / 8;
    if (flt) x = (float *)data;
    else {
        if (h->buf_len < frames * ch) {
            float *b = (float *)realloc(h->buf, sizeof(float) * frames * ch);
            if (!b) { LeaveCriticalSection(&h->cs); return; }
            h->buf = b;
            h->buf_len = frames * ch;
        }
        x = h->buf;
        for (int i = 0; i < frames * ch; i++) x[i] = fx_in(data + (size_t)i * bps, bits);
    }
    for (int i = 0; i < h->n; i++) fx_run_one(&h->fx[i], x, frames, ch, h->rate);
    for (int i = 0; i < frames; i++)
        for (int c = 0; c < 2; c++) {
            float v = x[i * ch + (c < ch ? c : 0)];
            if (!isfinite(v)) v = 0;
            double a = fabs(v), q = (double)v * v;
            for (int r = 0; r < 2; r++) {
                if (a > h->peak[r][c]) h->peak[r][c] = a;
                h->sq[r][c] += q;
            }
        }
    h->sq_n[0] += frames;
    h->sq_n[1] += frames;
    if (!flt) for (int i = 0; i < frames * ch; i++) fx_out(data + (size_t)i * bps, bits, x[i]);
    LeaveCriticalSection(&h->cs);
}

/* How loud it was after the filters since this reader (0 or 1) last asked: peak and RMS of the first two channels,
   linear. */
API void egc_fx_levels(void *hp, int reader, double *out) {
    FxChain *h = (FxChain *)hp;
    if (!h) return;
    int r = reader ? 1 : 0;
    EnterCriticalSection(&h->cs);
    for (int c = 0; c < 2; c++) {
        out[c] = h->peak[r][c];
        out[2 + c] = h->sq_n[r] ? sqrt(h->sq[r][c] / h->sq_n[r]) : 0;
        h->peak[r][c] = h->sq[r][c] = 0;
    }
    h->sq_n[r] = 0;
    LeaveCriticalSection(&h->cs);
}

API void egc_fx_free(void *hp) {
    FxChain *h = (FxChain *)hp;
    if (!h) return;
    DeleteCriticalSection(&h->cs);
    if (h->fx) fx_free_list(h->fx, h->n);
    free(h->buf);
    free(h);
}
