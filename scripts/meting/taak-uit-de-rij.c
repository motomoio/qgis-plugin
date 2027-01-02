// SPDX-License-Identifier: GPL-2.0-or-later
// Meting voor motomoio/core#4904: haalt de taakbeheerder van QGIS een taak uit de rij van zijn draadpool?
// Een laagje dat vóór Qt wordt geladen (LD_PRELOAD, alleen Linux). Het onthoudt de laatste aanroepen van
// QThreadPool::start en QThreadPool::tryTake met het adres van de runnable; shim_dump() schrijft ze uit. Schrijven
// op het moment zelf verschuift de timing, daarom alleen onthouden.
//
//   gcc -shared -fPIC -O1 -o taak-uit-de-rij.so taak-uit-de-rij.c -ldl
//   LD_PRELOAD=$PWD/taak-uit-de-rij.so python3 -m pytest tests/qgis/test_offline_ververs_ui.py
//   en op het moment dat een taak blijft hangen, in Python: ctypes.CDLL(None).shim_dump()
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdio.h>
#include <stdbool.h>
#include <time.h>
#define N 64
static struct { char soort; void *r; bool ok; long ns; } log_[N];
static volatile unsigned n_;
static void *echte(const char *naam) {
  void *f = dlsym(RTLD_NEXT, naam);
  if (!f) { void *h = dlopen("libQt6Core.so.6", RTLD_NOLOAD | RTLD_LAZY); if (h) f = dlsym(h, naam); }
  if (!f) { void *h = dlopen("libQt5Core.so.5", RTLD_NOLOAD | RTLD_LAZY); if (h) f = dlsym(h, naam); }
  return f;
}
static void noteer(char soort, void *r, bool ok) {
  struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
  unsigned i = __sync_fetch_and_add(&n_, 1) % N;
  log_[i].soort = soort; log_[i].r = r; log_[i].ok = ok; log_[i].ns = t.tv_sec * 1000000000L + t.tv_nsec;
}
bool _ZN11QThreadPool7tryTakeEP9QRunnable(void *self, void *r) {
  static bool (*echt)(void *, void *);
  if (!echt) echt = echte("_ZN11QThreadPool7tryTakeEP9QRunnable");
  bool ok = echt(self, r);
  noteer('T', r, ok);
  return ok;
}
void _ZN11QThreadPool5startEP9QRunnablei(void *self, void *r, int p) {
  static void (*echt)(void *, void *, int);
  if (!echt) echt = echte("_ZN11QThreadPool5startEP9QRunnablei");
  echt(self, r, p);
  noteer('S', r, true);
}
void shim_dump(void) {
  unsigned einde = n_, begin = einde > 24 ? einde - 24 : 0;
  long t0 = log_[begin % N].ns;
  for (unsigned i = begin; i < einde; i++)
    fprintf(stderr, "SHIM %s %p %s +%.3f ms\n", log_[i % N].soort == 'S' ? "start  " : "tryTake", log_[i % N].r,
            log_[i % N].soort == 'T' ? (log_[i % N].ok ? "UIT DE RIJ GEHAALD" : "niets") : "", (log_[i % N].ns - t0) / 1e6);
  fflush(stderr);
}
