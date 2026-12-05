/* Analysis for Studio's analyzer, included by egaudio.c after its fft(): spectra of 256 to 65,536 points of left, right, both, the
   middle or the sides, or the phase between left and right, spread over columns that are evenly spaced in octaves.

   Levels are those of sines: a full-scale sine reads 0 dB, whatever the size and window. With the flat-top window that holds to within
   0.02 dB wherever the tone falls between two lines; Hann and Blackman-Harris draw sharper lines but read a tone up to 1.4 and 0.8 dB low
   between them. */

#define ANA_MAX 65536
enum { CH_BOTH, CH_LEFT, CH_RIGHT, CH_MID, CH_SIDE, CH_PAIR, CH_PHASE };
enum { WIN_HANN, WIN_BH, WIN_FLAT };

static double ana_window(int type, int i, int n) {
    double x = 2 * PI * i / n;
    switch (type) {
    case WIN_BH: return 0.35875 - 0.48829 * cos(x) + 0.14128 * cos(2 * x) - 0.01168 * cos(3 * x);
    case WIN_FLAT: return 0.21557895 - 0.41663158 * cos(x) + 0.277263158 * cos(2 * x) - 0.083578947 * cos(3 * x) + 0.006947368 * cos(4 * x);
    default: return 0.5 - 0.5 * cos(x);
    }
}

/* the power of one line, and of the cross product of left and right there, for the pairs */
typedef struct Bin { double p, q, cr, ci; } Bin;

static Bin ana_line(const double *re, const double *im, int n, int k, int chan, double scale) {
    Bin o = { 0, 0, 0, 0 };
    if (k < 0 || k > n / 2) return o;
    if (chan == CH_BOTH || chan == CH_PAIR || chan == CH_PHASE) {
        int j = k ? n - k : 0;
        double lr = (re[k] + re[j]) / 2, li = (im[k] - im[j]) / 2;      /* left: (X[k] + conj X[n-k]) / 2 */
        double rr = (im[k] + im[j]) / 2, ri = (re[j] - re[k]) / 2;      /* right: (X[k] - conj X[n-k]) / 2i */
        double a = (lr * lr + li * li) * scale * scale, b = (rr * rr + ri * ri) * scale * scale;
        if (chan == CH_BOTH) o.p = (a + b) / 2;
        else { o.p = a; o.q = b; }
        o.cr = lr * rr + li * ri;                                       /* left times the conjugate of right */
        o.ci = li * rr - lr * ri;
    } else {
        o.p = (re[k] * re[k] + im[k] * im[k]) * scale * scale;
    }
    if (k == 0 || k == n / 2) { o.p /= 4; o.q /= 4; }                    /* the sum and the highest line have no mirror */
    return o;
}

/* lr: n frames, left and right by turns */
static int ana_core(const float *lr, int n, int rate, int chan, int win, int reduce, float *out, float *out2, int cols, double fmin, double fmax) {
    if (n < 256 || n > ANA_MAX || (n & (n - 1)) || cols < 1 || fmin <= 0 || fmax <= fmin || rate <= 0) return 0;
    double *re = malloc(sizeof(double) * n), *im = malloc(sizeof(double) * n);
    if (!re || !im) { free(re); free(im); return 0; }
    int pair = chan == CH_BOTH || chan == CH_PAIR || chan == CH_PHASE;
    double wsum = 0;
    for (int i = 0; i < n; i++) {
        double w = ana_window(win, i, n), l = lr[i * 2], r = lr[i * 2 + 1];
        wsum += w;
        if (pair) { re[i] = l * w; im[i] = r * w; }
        else {
            double v = chan == CH_LEFT ? l : chan == CH_RIGHT ? r : chan == CH_MID ? (l + r) * 0.5 : (l - r) * 0.5;
            re[i] = v * w; im[i] = 0;
        }
    }
    fft(re, im, n);
    double scale = 2 / wsum;                     /* a sine of amplitude a reads a */
    double span = log(fmax / fmin);
    for (int c = 0; c < cols; c++) {
        double f0 = fmin * exp(span * c / cols), f1 = fmin * exp(span * (c + 1) / cols);
        double k0 = f0 * n / rate, k1 = f1 * n / rate;
        double p = 0, q = 0, cr = 0, ci = 0;
        int got = 0;
        if (k1 - k0 < 1) {                       /* narrower than a line: between the two nearest */
            double m = (k0 + k1) / 2;
            int k = (int)floor(m);
            double x = m - k;
            Bin a = ana_line(re, im, n, k, chan, scale), b = ana_line(re, im, n, k + 1, chan, scale);
            p = a.p * (1 - x) + b.p * x; q = a.q * (1 - x) + b.q * x;
            cr = a.cr * (1 - x) + b.cr * x; ci = a.ci * (1 - x) + b.ci * x;
            got = 1;
        } else {
            for (int k = (int)ceil(k0); k < k1 && k <= n / 2; k++) {
                Bin a = ana_line(re, im, n, k, chan, scale);
                if (reduce) { p += a.p; q += a.q; }
                else { if (a.p > p) p = a.p; if (a.q > q) q = a.q; }
                cr += a.cr; ci += a.ci;
                got++;
            }
            if (reduce && got) { p /= got; q /= got; }
        }
        if (chan == CH_PHASE) {
            out[c] = got ? (float)(atan2(ci, cr) * 180 / PI) : 0;
            if (out2) out2[c] = (float)(10 * log10(p + q + 1e-30));
        } else {
            out[c] = (float)(10 * log10(p + 1e-30));
            if (out2) out2[c] = (float)(10 * log10(q + 1e-30));
        }
    }
    free(re);
    free(im);
    return 1;
}
