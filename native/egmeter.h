/* Meters for egaudio.c: loudness by ITU-R BS.1770-4 and EBU R 128 (momentary, short-term, integrated, loudness range by EBU Tech
   3342), true peak by four times oversampling, sample peaks, clips, VU, PPM and the RMS of the K-System, correlation and balance.

   Everything is kept in 10 ms pieces. Momentary is the last 400 ms of them and short-term the last 3 s, so both move a hundred
   times a second; the blocks for the integrated loudness and the short-term values for the range are taken every 100 ms, as the
   recommendations say. Their loudness is counted in steps of 0.01 LU with the energy kept exactly, so the gates cost no memory however
   long the measurement runs. */

#define GH 8001                 /* steps of 0.01 LU from -70 to +10 LUFS */
#define GLOW -70.0
#define SUBS 300                /* 10 ms pieces in 3 s */
#define TPT 24                  /* taps for each phase of the oversampling filter */
#define NEG -200.0              /* nothing at all */
#define LVB 200                 /* the histogram of levels: half-dB steps from -100 to 0 dBFS */

typedef struct Meter {
    int rate, sub_n, sub_i, os;
    Biquad k1, k2;
    double kz[2][2][2];         /* the K filter's memory: channel, stage, two values */
    double acc[2];
    double sub[SUBS][2];        /* mean squares of the last 3 s of pieces */
    int s_w;
    LONG64 subs;                /* pieces since the start */
    int step;
    unsigned hi[GH], hs[GH];    /* how many 400 ms blocks and 3 s windows had this loudness */
    double hie[GH], hse[GH];    /* and their energies */
    double m, s, m_max, s_max;
    double h[64 * TPT];         /* the oversampling filter, phases interleaved */
    double tpbuf[2][TPT];
    int tp_i;
    double tp_poll[2], pk_poll[2], tp_max[2], pk_max[2];
    LONG64 clips[2], overs[2];
    double vu1[2], vu2[2], ppm[2], ms[2], a_vu, a_ppm, ppm_fall, a_ms;
    double cxy, cxx, cyy, a_c;
    int paused;
    LONG64 frames;
    unsigned lv[2][LVB + 2];    /* how many samples had each level; then those below -100 dBFS, then those at 0 dBFS or above */
} Meter;

typedef struct MeterOut {
    double m, s, i, lra, m_max, s_max;
    double tp[2], tp_max[2], peak[2], peak_max[2];
    double vu[2], ppm[2], rms[2];
    double corr, balance, seconds;
    LONG64 clips[2], overs[2];
    int running, oversampling;
} MeterOut;

static double m_db(double x) { return x > 1e-20 ? 10 * log10(x) : NEG; }
static double m_lufs(double e) { return e > 1e-20 ? -0.691 + 10 * log10(e) : NEG; }

static double bessel0(double x) {
    double s = 1, t = 1;
    for (int k = 1; k < 40; k++) { t *= (x / (2 * k)) * (x / (2 * k)); s += t; }
    return s;
}

static void meter_reset(Meter *m) {
    int rate = m->rate;
    memset(m->kz, 0, sizeof m->kz);
    memset(m->sub, 0, sizeof m->sub);
    memset(m->hi, 0, sizeof m->hi); memset(m->hs, 0, sizeof m->hs);
    memset(m->hie, 0, sizeof m->hie); memset(m->hse, 0, sizeof m->hse);
    memset(m->tpbuf, 0, sizeof m->tpbuf);
    m->acc[0] = m->acc[1] = 0;
    m->sub_i = m->s_w = m->step = m->tp_i = 0;
    m->subs = m->frames = 0;
    m->m = m->s = m->m_max = m->s_max = NEG;
    for (int c = 0; c < 2; c++) {
        m->tp_poll[c] = m->pk_poll[c] = m->tp_max[c] = m->pk_max[c] = 0;
        m->clips[c] = m->overs[c] = 0;
        m->vu1[c] = m->vu2[c] = m->ppm[c] = m->ms[c] = 0;
    }
    m->cxy = m->cxx = m->cyy = 0;
    memset(m->lv, 0, sizeof m->lv);
    m->rate = rate;
}

static void meter_init(Meter *m, int rate) {
    int paused = m->paused;
    memset(m, 0, sizeof *m);
    m->rate = rate;
    m->paused = paused;
    m->sub_n = rate / 100;
    /* the K filter: a shelf that lifts what's above 1.5 kHz by 4 dB, then a high-pass at 38 Hz (BS.1770-4, for any rate) */
    double f0 = 1681.974450955533, G = 3.999843853973347, Q = 0.7071752369554196;
    double K = tan(PI * f0 / rate), Vh = pow(10, G / 20), Vb = pow(Vh, 0.4996667741545416), a0 = 1 + K / Q + K * K;
    m->k1.b0 = (Vh + Vb * K / Q + K * K) / a0; m->k1.b1 = 2 * (K * K - Vh) / a0; m->k1.b2 = (Vh - Vb * K / Q + K * K) / a0;
    m->k1.a1 = 2 * (K * K - 1) / a0; m->k1.a2 = (1 - K / Q + K * K) / a0;
    f0 = 38.13547087602444; Q = 0.5003270373238773; K = tan(PI * f0 / rate); a0 = 1 + K / Q + K * K;
    m->k2.b0 = 1; m->k2.b1 = -2; m->k2.b2 = 1;
    m->k2.a1 = 2 * (K * K - 1) / a0; m->k2.a2 = (1 - K / Q + K * K) / a0;
    /* true peak: four times as many samples below 96 kHz, twice below 192 kHz (BS.1770-4 annex 2); a Kaiser-windowed sinc */
    m->os = rate < 96000 ? 4 : rate < 192000 ? 2 : 1;
    int N = m->os * TPT;
    double c = (N - 1) / 2.0, beta = 8.0, i0 = bessel0(beta);
    for (int k = 0; k < N; k++) {
        double x = (k - c) / m->os, s = fabs(x) < 1e-12 ? 1 : sin(PI * x) / (PI * x);
        double r = (k - c) / c, w = bessel0(beta * sqrt(fmax(0, 1 - r * r))) / i0;
        m->h[(k % m->os) * TPT + k / m->os] = s * w;
    }
    /* ballistics: VU to 99 % in 300 ms (two equal poles), PPM rises in about 10 ms and falls 24 dB in 2.8 s, the K-System's RMS in 600 ms */
    m->a_vu = 1 - exp(-1 / (0.0452 * rate));
    m->a_ppm = 1 - exp(-1 / (0.0017 * rate));
    m->ppm_fall = pow(10, -(24.0 / 2.8) / 20 / rate);
    m->a_ms = 1 - exp(-1 / (0.13 * rate));
    m->a_c = 1 - exp(-1 / (0.3 * rate));
    meter_reset(m);
}

static inline double k_run(const Biquad *b, double *z, double x) {
    double y = b->b0 * x + z[0];
    z[0] = b->b1 * x - b->a1 * y + z[1];
    z[1] = b->b2 * x - b->a2 * y;
    return y;
}

static void meter_hist(unsigned *h, double *he, double e) {
    double l = m_lufs(e);
    if (l <= GLOW) return;
    int i = (int)((l - GLOW) * 100);
    if (i >= GH) i = GH - 1;
    h[i]++;
    he[i] += e;
}

static void meter_piece(Meter *m) {
    /* a 10 ms piece is full */
    for (int c = 0; c < 2; c++) { m->sub[m->s_w][c] = m->acc[c] / m->sub_n; m->acc[c] = 0; }
    m->s_w = (m->s_w + 1) % SUBS;
    m->subs++;
    double em = 0, es = 0;
    for (int k = 1; k <= SUBS; k++) {
        int j = (m->s_w - k + SUBS) % SUBS;
        double v = m->sub[j][0] + m->sub[j][1];
        if (k <= 40) em += v;
        es += v;
    }
    em /= 40; es /= SUBS;
    m->m = m_lufs(em);
    m->s = m_lufs(es);
    if (m->subs >= 40 && m->m > m->m_max) m->m_max = m->m;
    if (m->subs >= SUBS && m->s > m->s_max) m->s_max = m->s;
    if (++m->step >= 10) {         /* every 100 ms: a gating block, and a short-term value for the range */
        m->step = 0;
        if (m->subs >= 40) meter_hist(m->hi, m->hie, em);
        if (m->subs >= SUBS) meter_hist(m->hs, m->hse, es);
    }
}

static void meter_run(Meter *m, const double *buf, int n, int rate) {
    if (n <= 0) return;
    if (m->rate != rate) meter_init(m, rate);
    if (m->paused) return;
    int os = m->os;
    for (int i = 0; i < n; i++) {
        double x[2] = { buf[i * 2], buf[i * 2 + 1] };
        for (int c = 0; c < 2; c++) {
            double v = x[c], a = fabs(v);
            /* loudness */
            double k = k_run(&m->k2, m->kz[c][1], k_run(&m->k1, m->kz[c][0], v));
            m->acc[c] += k * k;
            /* peaks */
            if (a > m->pk_poll[c]) m->pk_poll[c] = a;
            if (a >= 1.0) m->clips[c]++;
            double tp = a;
            if (os > 1) {
                double *b = m->tpbuf[c];
                b[m->tp_i] = v;
                for (int p = 0; p < os; p++) {
                    const double *h = m->h + p * TPT;
                    double y = 0;
                    for (int t = 0, j = m->tp_i; t < TPT; t++, j = j ? j - 1 : TPT - 1) y += h[t] * b[j];
                    y = fabs(y);
                    if (y > tp) tp = y;
                }
            }
            if (tp > m->tp_poll[c]) m->tp_poll[c] = tp;
            if (a >= 1.0) m->lv[c][LVB + 1]++;
            else if (a < 1e-5) m->lv[c][LVB]++;
            else { int b = (int)((20 * log10(a) + 100) * 2); m->lv[c][b < 0 ? 0 : b >= LVB ? LVB - 1 : b]++; }
            if (tp > 1.0) m->overs[c]++;
            /* VU (rectified, two poles), PPM (quick up, slow down), the RMS of the K-System */
            m->vu1[c] += m->a_vu * (a - m->vu1[c]);
            m->vu2[c] += m->a_vu * (m->vu1[c] - m->vu2[c]);
            if (a > m->ppm[c]) m->ppm[c] += m->a_ppm * (a - m->ppm[c]); else m->ppm[c] *= m->ppm_fall;
            m->ms[c] += m->a_ms * (v * v - m->ms[c]);
        }
        if (os > 1) m->tp_i = (m->tp_i + 1) % TPT;
        m->cxy += m->a_c * (x[0] * x[1] - m->cxy);
        m->cxx += m->a_c * (x[0] * x[0] - m->cxx);
        m->cyy += m->a_c * (x[1] * x[1] - m->cyy);
        if (++m->sub_i >= m->sub_n) { m->sub_i = 0; meter_piece(m); }
    }
    m->frames += n;
}

/* integrated loudness: blocks above -70 LUFS, then those above 10 LU below their mean (BS.1770-4) */
static double meter_integrated(const Meter *m) {
    double e = 0; LONG64 n = 0;
    for (int i = 0; i < GH; i++) { e += m->hie[i]; n += m->hi[i]; }
    if (!n) return NEG;
    double gate = m_lufs(e / n) - 10;
    int from = (int)ceil((gate - GLOW) * 100);
    if (from < 0) from = 0;
    e = 0; n = 0;
    for (int i = from; i < GH; i++) { e += m->hie[i]; n += m->hi[i]; }
    return n ? m_lufs(e / n) : NEG;
}

/* loudness range: short-term values above -70 LUFS and above 20 LU below their mean; from the 10th to the 95th percentile (Tech 3342) */
static double meter_range(const Meter *m) {
    double e = 0; LONG64 n = 0;
    for (int i = 0; i < GH; i++) { e += m->hse[i]; n += m->hs[i]; }
    if (!n) return 0;
    double gate = m_lufs(e / n) - 20;
    int from = (int)ceil((gate - GLOW) * 100);
    if (from < 0) from = 0;
    n = 0;
    for (int i = from; i < GH; i++) n += m->hs[i];
    if (!n) return 0;
    LONG64 lo = (LONG64)floor(0.10 * (n - 1)), hi = (LONG64)floor(0.95 * (n - 1)), seen = 0;
    double l10 = NEG, l95 = NEG;
    for (int i = from; i < GH; i++) {
        if (!m->hs[i]) continue;
        double l = GLOW + (i + 0.5) / 100.0;
        if (l10 == NEG && seen + m->hs[i] > lo) l10 = l;
        if (seen + m->hs[i] > hi) { l95 = l; break; }
        seen += m->hs[i];
    }
    return l95 > l10 ? l95 - l10 : 0;
}

static void meter_read(Meter *m, MeterOut *o) {
    memset(o, 0, sizeof *o);
    o->m = m->subs ? m->m : NEG;
    o->s = m->subs ? m->s : NEG;
    o->m_max = m->m_max;
    o->s_max = m->s_max;
    o->i = meter_integrated(m);
    o->lra = meter_range(m);
    for (int c = 0; c < 2; c++) {
        if (m->tp_poll[c] > m->tp_max[c]) m->tp_max[c] = m->tp_poll[c];
        if (m->pk_poll[c] > m->pk_max[c]) m->pk_max[c] = m->pk_poll[c];
        o->tp[c] = 2 * m_db(m->tp_poll[c]);
        o->peak[c] = 2 * m_db(m->pk_poll[c]);
        o->tp_max[c] = 2 * m_db(m->tp_max[c]);
        o->peak_max[c] = 2 * m_db(m->pk_max[c]);
        o->vu[c] = 2 * m_db(m->vu2[c] * 1.1107207345);      /* a sine reads its RMS */
        o->ppm[c] = 2 * m_db(m->ppm[c]);
        o->rms[c] = m_db(m->ms[c]);
        o->clips[c] = m->clips[c];
        o->overs[c] = m->overs[c];
        m->tp_poll[c] = m->pk_poll[c] = 0;
    }
    double l = 0, r = 0;
    for (int j = 0; j < SUBS; j++) { l += m->sub[j][0]; r += m->sub[j][1]; }
    o->balance = l > 1e-12 && r > 1e-12 ? 10 * log10(r / l) : 0;
    o->corr = m->cxx * m->cyy > 1e-18 ? m->cxy / sqrt(m->cxx * m->cyy) : 0;
    o->seconds = m->rate ? (double)m->frames / m->rate : 0;
    o->running = !m->paused;
    o->oversampling = m->os;
}
