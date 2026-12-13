# Sonic Source

Upstream: https://android.googlesource.com/platform/external/sonic/

Revision: b290403dc9d28f89f133eb7e190ea8185d440ecd

Tree: 603702161a00517d79dbd6509e8333e13c4d34a0

Imported files: sonic.c, sonic.h, LICENSE, NOTICE.

The source is built into the MadeInHeaven audio DSO with SONIC_INTERNAL and
hidden visibility. It does not replace the device's installed libsonic.

Local changes retain fractional sample accounting across pitch periods,
fix flush input-time accounting, and propagate processing allocation errors.
These are arithmetic corrections to
the existing algorithm; they do not cap or substitute the requested speed.
