// SPDX-License-Identifier: GPL-2.0
#include <linux/fs.h>
#include <linux/kernel.h>
#include <linux/miscdevice.h>
#include <linux/module.h>
#include <linux/uaccess.h>
#include <linux/timekeeping.h>

#ifdef MADEINHEAVEN_VDSO_SHADOW
#include "vdso_shadow.h"
#endif

#ifdef MADEINHEAVEN_OBSERVE_CLOCKS
#include <linux/atomic.h>
#include <linux/kprobes.h>

struct madeinheaven_probe {
    struct kprobe probe;
    atomic64_t hits;
    bool registered;
};

static int madeinheaven_observe(struct kprobe *probe, struct pt_regs *regs)
{
    struct madeinheaven_probe *entry = container_of(probe, struct madeinheaven_probe, probe);

    atomic64_inc(&entry->hits);
    return 0;
}
NOKPROBE_SYMBOL(madeinheaven_observe);

#define CM_OBSERVER(symbol) { \
    .probe = { .symbol_name = symbol, .pre_handler = madeinheaven_observe }, \
    .hits = ATOMIC64_INIT(0), \
}

static struct madeinheaven_probe madeinheaven_probes[] = {
    CM_OBSERVER("update_vsyscall"),
    CM_OBSERVER("clockevents_program_event"),
    CM_OBSERVER("ktime_get"),
};

static void madeinheaven_stop_observer(void)
{
    int i;

    for (i = ARRAY_SIZE(madeinheaven_probes) - 1; i >= 0; --i) {
        if (madeinheaven_probes[i].registered) {
            unregister_kprobe(&madeinheaven_probes[i].probe);
            madeinheaven_probes[i].registered = false;
        }
    }
}

static int madeinheaven_start_observer(void)
{
    int i, result;

    for (i = 0; i < ARRAY_SIZE(madeinheaven_probes); ++i) {
        result = register_kprobe(&madeinheaven_probes[i].probe);
        if (result) {
            pr_err("madeinheaven: cannot observe %s: %d\n",
                   madeinheaven_probes[i].probe.symbol_name, result);
            madeinheaven_stop_observer();
            return result;
        }
        madeinheaven_probes[i].registered = true;
        pr_info("madeinheaven: observing %s\n", madeinheaven_probes[i].probe.symbol_name);
    }
    return 0;
}
#endif

static ssize_t madeinheaven_read(struct file *file, char __user *buffer,
                                 size_t length, loff_t *position)
{
#ifdef MADEINHEAVEN_CAPTURE_CRCS
    return simple_read_from_buffer(buffer, length, position,
                                   (const void *)CM_CRC_START, CM_CRC_SIZE);
#elif defined(MADEINHEAVEN_VDSO_SHADOW)
    return madeinheaven_shadow_read(file, buffer, length, position);
#elif defined(MADEINHEAVEN_OBSERVE_CLOCKS)
    char status[768];
    int i, size;

    size = scnprintf(status, sizeof(status), "backend=clock-observer\nrate=1/1\n");
    for (i = 0; i < ARRAY_SIZE(madeinheaven_probes); ++i)
        size += scnprintf(status + size, sizeof(status) - size,
                          "%s_hits=%lld missed=%lu\n",
                          madeinheaven_probes[i].probe.symbol_name,
                          atomic64_read(&madeinheaven_probes[i].hits),
                          READ_ONCE(madeinheaven_probes[i].probe.nmissed));
    return simple_read_from_buffer(buffer, length, position, status, size);
#else
    char status[256];
    int size;

    size = scnprintf(status, sizeof(status),
                     "backend=diagnostic\nrate=1/1\nmonotonic_ns=%lld\n",
                     ktime_get());
    return simple_read_from_buffer(buffer, length, position, status, size);
#endif
}

static const struct file_operations madeinheaven_operations = {
    .owner = THIS_MODULE,
    .read = madeinheaven_read,
#ifdef MADEINHEAVEN_VDSO_SHADOW
    .write = madeinheaven_shadow_write,
    .unlocked_ioctl = madeinheaven_control_ioctl,
    .compat_ioctl = madeinheaven_control_ioctl,
#endif
    .llseek = no_llseek,
};

static struct miscdevice madeinheaven_device = {
    .minor = MISC_DYNAMIC_MINOR,
    .name = "madeinheaven",
    .fops = &madeinheaven_operations,
    .mode = 0600,
};

static int __init madeinheaven_init(void)
{
    int result;
#ifdef MADEINHEAVEN_CAPTURE_CRCS
    unsigned long actual_ktime_get;
#endif

#ifdef MADEINHEAVEN_CAPTURE_CRCS
    /* CFI function addresses name a local jump table, not the kernel export. */
    asm volatile("adrp %0, ktime_get\n\t"
                 "add %0, %0, :lo12:ktime_get" : "=r" (actual_ktime_get));
    if (actual_ktime_get != CM_KTIME_ADDR &&
        actual_ktime_get != CM_KTIME_CFI_ADDR)
        return -ESTALE;
    CM_VALIDATE_CRC_VALUES();
#endif
#ifdef MADEINHEAVEN_OBSERVE_CLOCKS
    result = madeinheaven_start_observer();
    if (result)
        return result;
#endif
#ifdef MADEINHEAVEN_VDSO_SHADOW
    result = madeinheaven_shadow_start();
    if (result)
        return result;
#endif
    result = misc_register(&madeinheaven_device);
#ifdef MADEINHEAVEN_OBSERVE_CLOCKS
    if (result)
        madeinheaven_stop_observer();
#endif
#ifdef MADEINHEAVEN_VDSO_SHADOW
    if (result)
        madeinheaven_shadow_stop();
#endif

    if (!result)
        pr_info("madeinheaven: diagnostic backend loaded\n");
#ifdef MADEINHEAVEN_VDSO_SHADOW
    if (!result)
        cm_ui_start();
#endif
    return result;
}

static void __exit madeinheaven_exit(void)
{
#ifdef MADEINHEAVEN_VDSO_SHADOW
    if (cm_shadow_registered) {
        int result = cm_native_handoff();

        if (result)
            pr_err("madeinheaven: unloading with incomplete native handoff: %d\n", result);
    }
    cm_ui_stop();
#endif
    misc_deregister(&madeinheaven_device);
#ifdef MADEINHEAVEN_OBSERVE_CLOCKS
    madeinheaven_stop_observer();
#endif
#ifdef MADEINHEAVEN_VDSO_SHADOW
    madeinheaven_shadow_stop();
#endif
    pr_info("madeinheaven: unloaded\n");
}

module_init(madeinheaven_init);
module_exit(madeinheaven_exit);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("Device-specific reversible virtual clock mapping");
