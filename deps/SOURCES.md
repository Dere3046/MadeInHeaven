# 构建输入来源

本目录存放 `build.sh` / `build.ps1` 使用的 8 个固定构建输入。仓库不再从网络
下载任何文件：`scripts/build.py deps` 只校验这里的文件，然后展开到
`build/deps/`。`deps.txt` 记录每个文件的大小和 SHA-256，此处记录来源。

目标设备是 Redmi 23054RA19C（代号 `pearl`），Android 15，
HyperOS `OS3.0.3.0.VLHCNXM`，指纹
`Redmi/pearl/pearl:15/AP3A.240905.015.A2/OS3.0.3.0.VLHCNXM:user/release-keys`。
运行内核：

```
Linux version 5.10.236-android12-9-00003-gfb24cf99ad97-ab14313284
(build-user@build-host) #1 SMP PREEMPT Tue Oct 21 03:03:12 UTC 2025 aarch64
```

它是 Google Android Common Kernel（ACK）`kernel/common` 的 `android12-5.10`
GKI 分支：基础提交 `fb24cf99ad97`（`UPSTREAM: perf/core: Fix potential NULL
deref`，2023-10-24，见 `aosp-mirror/kernel_common`），版本 `5.10.236`
加 3 个厂商提交，尾部 `ab14313284` 是 Google 内核构建号
（`android-build.googleplex.com/builds/ab/14313284`，仅 Google 内网可访问）。
内核由 Android clang 12.0.5 编译，字符串与下面工具链一致。

内核模块必须与这颗内核的 vermagic、导出符号 CRC 和 CFI 类型完全一致，所以
这三个内核输入来自设备本身，不能用通用内核或发行版源码代替。

## 设备提取（3 个）

### kernel-headers.tar.xz

- 来源：设备 ROM 内 `/sys/kernel/kheaders.tar.xz`，由 `CONFIG_KHEADERS=y`
  在编译内核时打包，root 可读，不是公开仓库里的文件。
- 设备上的原包：3,611,180 字节，9,263 个条目，`include/generated/utsrelease.h`
  的内容为 `5.10.236-android12-9-00003-gfb24cf99ad97-ab14313284`。
- 本文件：设备包中构建实际需要的 7,727 个文件（共 7,735 个），去掉 8 个
  未使用的 netfilter uapi 头（`xt_CONNMARK.h`、`xt_DSCP.h`、`xt_MARK.h`、
  `xt_RATEEST.h`、`xt_TCPMSS.h`、`ipt_ECN.h`、`ipt_TTL.h`、`ip6t_HL.h`），
  再以 xz 重新压缩。抽查 `include/linux/sched.h`，两边 SHA-256 均为
  `7facc33a1b74c348ba809fd63a1c7489947b42636afb7b9cee6f952f6e438e95`。
- 只读复现：`adb exec-out su -c 'cat /sys/kernel/kheaders.tar.xz' > kheaders.tar.xz`。

### kernel-kallsyms.txt.xz

- 来源：设备运行中的 `/proc/kallsyms`，432,283 行。符号名与行数来自 ROM 内核。
- 地址部分来自一次临时把 `/proc/sys/kernel/kptr_restrict` 设为 `0` 的导出，
  采集后已恢复为 `2`；设备默认状态下地址全部显示为 0。该文件保留真实地址，
  用于定位 `__ksymtab` / `__kcrctab` 表。
- 以 xz 压缩存放，展开后为纯文本（`地址 类型 符号 [模块]`）。

### kernel-export-crcs.bin

- 来源：内核镜像里的导出符号 CRC 表，不是设备上的普通文件。运行时
  `__start___kcrctab` 到 `__stop___kcrctab_gpl` 之间每个导出符号 4 字节，
  通过临时探针模块从内核内存读出，共 7,252 项 × 4 = 29,008 字节。
- 这台设备没有 `/proc/kcore`，所以无法用只读方式导出；CRC 由内核编译时的
  `genksyms` 生成，只有同一份源码、配置和编译器重新编译才能复现。

## AOSP 预编译工具链（5 个）

来源：AOSP `platform/prebuilts/clang/host/linux-x86` 的 `clang-r416183b`，
即 Android clang/LLD 12.0.5，build 7284624，LLVM 提交
`c935d99d7cf2016289302412d708641d52d2f7ee`。自报版本：

```
Android (7284624, based on r416183b) clang version 12.0.5
(https://android.googlesource.com/toolchain/llvm-project c935d99d7cf2016289302412d708641d52d2f7ee)
Target: x86_64-unknown-linux-gnu
```

| 文件 | 上游路径 | 原始大小 | 原始 SHA-256 |
| --- | --- | --- | --- |
| `clang-12.xz` | `clang-r416183b/bin/clang-12` | 91,448,808 | `5c190576d99caae4d351993a8160c092e3fe07c469fbdf6f7e36a4a9ca7c2dc5` |
| `lld.xz` | `clang-r416183b/bin/lld` | 57,640,312 | `51dc9705420c136f583478ac08a3258cd970710296928b3bf24dc3ee2e6208e3` |
| `libc++.so.1.xz` | `clang-r416183b/lib64/libc++.so.1` | 1,342,960 | `5450238a6bea2b55c64af01468608f5f84b41fc691aa5d38d766c1f435e95159` |
| `libxml2.so.2.9.10.xz` | `clang-r416183b/lib64/libxml2.so.2.9.10` | 1,843,480 | `868168612d58598a7f80a97c6095ed327bbbb6d0027423083dbd85a2e61c1807` |
| `clang-resource.tar.xz` | `clang-r416183b/lib64/clang/12.0.5/include` | 目录 | 目录打包，无单一上游文件 |

`.xz` / `.tar.xz` 外壳是本地压缩，上表 SHA-256 是解压后内容的哈希；
`deps.txt` 里的哈希是压缩文件的哈希。`clang-resource` 是 clang 的内建头目录
（`stddef.h`、`stdarg.h`、`arm_neon.h` 等），打包后作为 `-isystem` 资源目录。

`libc++.so.1` 和 `libxml2.so.2.9.10` 是 clang/lld 在 Linux 宿主机上运行时
加载的库，不是目标机（aarch64 Android）的库。

## 许可

- 内核头文件及内核导出的符号/CRC 数据来自 Linux 内核，GPL-2.0
  （uapi 头为 GPL-2.0 WITH Linux-syscall-note）。
- clang、LLD 为 Apache-2.0 WITH LLVM-exception；libc++ 为 MIT/BSD 风格；
  libxml2 为 MIT。上游 `NOTICE` / `MODULE_LICENSE_*` 随预编译包提供。
