/* What bdmf's framework headers take from the Linux bdmf_system.h, without
 * the kernel's: the stub reads none of these, and the structures that end in
 * them it pads (rdpa_stub.c). */
#ifndef RDPA_STUB_BDMF_SYSTEM_H
#define RDPA_STUB_BDMF_SYSTEM_H
#include <linux/types.h>
#include <stdarg.h>
#include <bdmf_queue.h>
#include <bdmf_errno.h>

typedef struct { char b[128]; } bdmf_mutex;
typedef struct { char b[64]; } bdmf_fastlock;
typedef void *bdmf_task;
typedef void *bdmf_sysb;
typedef void *bdmf_file;

#endif
