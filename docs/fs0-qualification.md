# FS0 — итоговая квалификация файловых систем writable root

**Статус E:** DONE на техническом уровне. Документ не является ACCEPTED,
не выбирает окончательно корневую ФС и не объявляет ОС продуктово готовой.
Решение по умолчанию принимает архитектор после review; проект ADR —
`docs/adr/ADR-011-writable-root-filesystem.md` (DRAFT).

**Фактическая версия архитектурного документа на момент E:**
`docs/OS_ARCHITECTURE.md` **v0.2.4** (2026-12-09), файл пользователя,
не изменён в задаче E. Предлагаемое изменение оформлено проектом в ADR-011
и не применено до review.

**Источники (проверены по файлам, а не только по заявлениям DONE):**
`build/fs0/a/`, `build/fs0/b1/`, `build/fs0/b1/r1/`, `build/fs0/b2-a/`,
`build/fs0/b2-b/`, `build/fs0/c1/`, `build/fs0/c2/`, `build/fs0/d1/`
(+ `r1/`), `build/fs0/d2/{a,b1,b2}/`, `build/fs0/d3/{a,b1,b2}/` —
CHECKPOINT, results/metrics/stats TSV, summary-final.json;
`docs/fs0-test-plan.md` §1–28. В ходе E выборочно сверены медианы
`stats.tsv` (B1-R1, B2-A, B2-B), `space-timings.tsv` (A) и
`summary-final.json` (D2/D3/D1-R1) с таблицами checkpoint — расхождений
не найдено. QEMU в E: 0.

## 1. Терминология измерений (не смешивать)

| Метрика | Что означает | Пример ловушки |
|---|---|---|
| logical size | сумма байтов файлов (видимое содержимое) | W2 corpus 50 534 337 B одинаков на всех ФС |
| FS used / df delta | занято в ФС по учёту файловой системы | Btrfs df может уменьшаться (delayed alloc, переиспользование чанков); у B2-A zstd минимум df-delta = 0 — артефакт истории аллокаций, не «бесплатная запись» |
| shared/exclusive extents | `btrfs du`: total / exclusive / shared | снимок S0: exclusive 0, shared 21 381 120 B — снимок не занимает второе место, но и не является независимой копией |
| device write bytes | байты, записанные guest в блочное устройство (`/proc/diskstats`) | zstd W1: 52 125 696 B против logical 100 663 296 B |
| host backing allocation | фактически выделенное место sparse-образов на хосте | кумулятивно после всех повторов, не per-workload; включает метаданные и чанки |

`du` на Btrfs-zstd не отражает сжатие; авторитетны `df`, `bytes_used` и
host `dump-tree` extent-ов.

## 2. Методика и её границы (применимо ко всем числам ниже)

- Среда одна: QEMU/KVM, Q35, 4 vCPU, 4096 MiB, WSL2-хост, `cache=writeback`.
  Физического SSD, холодного кеша и отключения питания **не было**;
  read I/O в A/B повторах ≈ 0 (тёплый guest page cache, сброс кеша не делался).
- A/B: ФС готовятся на хосте, guest только монтирует (guest `btrfs` userspace
  отсутствует с FS0-A); 2 GiB тестовые диски, не root. B1-R1/B2-A/B2-B:
  3 повтора на одних и тех же дисках — история аллокаций общая, не независимые
  fresh-ФС; n=3, p95/p99 не вычисляются, приводятся медиана и min–max.
- Различие mount options между этапами: FS0-A Btrfs — `discard=async`;
  B1-R1/B2 — `nodiscard`. Сравнивать A и B между собой напрямую нельзя.
- C1/C2: реальный writable root 1 GiB, Boot 1 — настоящий first boot с пустого
  состояния, Boot 2 — ordinary.
- D-серия: ordinary-boot путь на seeded `/etc` (workaround расы
  `systemd-sysusers`, причина не установлена — см. §8). D не доказывает
  first boot.
- Выбросы сохранены и не отброшены: Btrfs DB create repeat-3 = 7 894 ms
  (B2-A); ext4 L1 repeat-3 write 2 861 ms, rewrite 1 779 ms и V1 initial
  write 3 662 ms (B2-B) — коррелируют с `clocksource: Watchdog` в guest
  журнале (шум планировщика хоста). Единый балл производительности не
  вычисляется.

## 3. Сравнительная таблица трёх профилей

Профили: **ext4** | **Btrfs** (без сжатия) | **Btrfs zstd:3**.
Числа — медианы (min–max), если не указано иное. Источник указан в строке.

### 3.1 Занимаемое место

| Измерение | ext4 | Btrfs | Btrfs zstd:3 | Источник |
|---|---:|---:|---:|---|
| A pilot, FS used delta (logical 71 204 864 B) | 71 245 824 | 72 679 424 | 36 044 800 | `a/space-timings.tsv` |
| A pilot, host delta | 71 503 872 | 75 661 312 | 36 601 856 | `a/CHECKPOINT.md` §5 |
| W1 96 MiB mixed, FS used delta | 100 667 392 | 100 765 696 (+0,1%) | 52 051 968 (−48,3%) | `b1/r1/stats.tsv` |
| W2 real `/usr/share` 14 001 файл, 50 534 337 B logical, FS delta | 84 627 456 | 72 253 440 (−14,6%) | 48 046 080 (−43,2%) | `b1/r1/stats.tsv` |
| W3 small files, FS delta | 6 213 632 | 7 245 824 (+16,6%) | 970 752 (−84,4%) | `b1/r1/stats.tsv` |
| W4 32 MiB rewrite file, FS delta | 33 554 432 | 33 591 296 (+0,1%) | 17 358 848 (−48,3%) | `b1/r1/stats.tsv` |
| DB1 SQLite, FS used delta median (min–max) | 29 753 344 | 51 580 928 (49 020 928–82 739 200) | 13 987 840 (0–14 274 560)* | `b2-a/stats.tsv` |
| DB1 host backing cumulative after | 157 614 080 | 170 995 712 | 42 618 880 | `b2-a/CHECKPOINT.md` §9 |
| L1 192 MiB, FS used delta | 201 326 592 | 218 337 280 (+8,4%) | 104 079 360 (−48,3%) | `b2-b/stats.tsv` |
| V1 raw image 128 MiB, FS used delta | 134 217 728 | 151 158 784 (+12,6%) | 64 352 256 (−52,1%) | `b2-b/stats.tsv` |
| C2 offline root `bytes_used` после corpus | — | C1: 30 707 712 | 30 707 712 → после D3-B2 workload 23 834 624 против 39 567 360 у B1 на той же логике | `c2/CHECKPOINT.md` §6; `d3/b2` offline |

\* минимум 0 и максимум Btrfs 82 739 200 — эффекты переиспользования дисков
между повторами (delayed allocation, освобождение файлов предыдущего повтора);
защищаемые цифры — медианы и кумулятивный host backing.

Extent-уровень (не только mount option): B1-R1 W1 zstd compressible.bin
1 048 576 B disk / 33 554 432 B RAM (32:1); incompressible — 33 554 432/33 554 432
none; mixed — смешанно. C2: compressible 524 288 B disk на 16 777 216 B
(32:1), random — none; файл, созданный после reboot, также сжат (32:1).
B2-B L1 dump-tree: compressible 2 097 152 / 67 108 864 (32:1); incompressible
none; mixed 34 603 008 / 67 108 864.

### 3.2 Последовательная запись и чтение

| Измерение | ext4 | Btrfs | Btrfs zstd:3 | Источник |
|---|---:|---:|---:|---|
| W1 write+sync, ms (96 MiB) | 173 | 156 | 144 | `b1/r1` |
| W1 read+hash, ms | 68 | 69 | 68 | `b1/r1` |
| A pilot write+sync, ms (71 MiB, 1 запуск) | 328 | 385 | 218 | `a` — другая методика (1 run, discard=async) |
| W2 write+sync, ms (14 001 файл) | 971 | 1 144 | 1 114 | `b1/r1` |
| W2 read+hash, ms | 255 | 248 | 246 | `b1/r1` |
| L1 write+sync, ms (192 MiB) | 439 (271–2 861) | 252 (223–531) | 196 (194–232) | `b2-b` |
| L1 read+hash, ms (тёплый кеш) | 125 | 126 | 125 | `b2-b` |
| W4 fdatasync / fsync, ms | 15 / 18 | 20 / 19 | 15 / 17 | `b1/r1` |
| L1 rewrite+sync, ms | 42 (30–1 779) | 40 (34–46) | 23 (22–33) | `b2-b` |

Вывод ограниченный: на сжимаемых корпусах zstd пишет меньше байтов
(device write W1: 100 728 832 / 100 810 752 / 52 125 696 B) и не медленнее;
на уже-сжатых реальных данных W2 обе Btrfs-варианты медленнее ext4 по
write+sync. Одного запуска A для ранжирования недостаточно — см. расхождение A/B.

### 3.3 Мелкие файлы (W3: 2000×4 KiB create/read/update/rename/delete)

| Фаза, median ms | ext4 | Btrfs | Btrfs zstd:3 |
|---|---:|---:|---:|
| create | 4 415 | 4 445 | 4 503 |
| update 500 | 1 170 | 1 179 | 1 147 |
| rename 500 | 1 032 | 1 038 | 1 024 |
| delete 500 | 956 | 975 | 970 |
| device write bytes | 12 677 120 | 13 119 488 | 2 863 104 |

Источник: `b1/r1/stats.tsv`. Различия по времени малы; zstd существенно
меньше пишет на устройство.

### 3.4 SQLite DB1 (B2-A: настоящий sqlite3 3.54.1, WAL, synchronous=FULL,
wal_autocheckpoint=0, DB 29 626 368 B, WAL peak 51 261 072 B на всех профилях)

| Фаза median (min–max), ms | ext4 | Btrfs | Btrfs zstd:3 |
|---|---:|---:|---:|
| create 16 000 строк | 1 472,5 (1 426,9–1 903,0) | 1 129,7 (746,5–7 894,0)† | 860,7 (855,4–1 155,0) |
| insert | 843,6 | 435,4 | 482,2 |
| update | 835,9 | 417,4 | 476,2 |
| delete | 448,0 | 272,8 | 279,3 |
| indexed select 2000 | 41,4 | 42,3 | 41,3 |
| explicit checkpoint | 184,6 | 175,2 | 148,5 |
| total wall | 4 095 (3 985–5 956) | 3 217 (2 331–9 468) | 2 563 (2 535–3 307) |
| device write bytes | 91 131 904 | 92 917 760 | 31 305 728 (−65,6%) |
| whole-guest busy CPU, ms | 780 | 1 140 (+46,2%) | 1 390 (+78,2%) |

† выброс Btrfs repeat-3 сохранён в сырых данных; CPU занято было только
1 140 ms — ожидание/stall, не CPU. Integrity после remount: `ok`, checksum
идентичен на всех профилях (`be857734…c5`), 20 000 строк.

### 3.5 journald J1 (B2-A: настоящий namespace journald, 10 000 сообщений)

| Метрика median | ext4 | Btrfs | Btrfs zstd:3 |
|---|---:|---:|---:|
| send→disk total, ms | 500 | 481 | 494 |
| sync (`journalctl --sync`+sync), ms | 68 | 55 | 49 |
| journal file logical / disk-usage | 16 777 216 B / 16M | то же | то же |
| device write bytes | 7 974 912 | 8 179 712 | 8 224 768 |
| journald CPU, ms | 320 | 320 | 330 |

Источник: `b2-a`. `j1_df_delta` ненадёжен (у Btrfs медиана отрицательная:
снимок после пред-аллокации файла журналом) — не используется как метрика
размера. journald сам сжимает сообщения (`COMPRESSED-ZSTD` в заголовке);
extent-ы `system.journal` на zstd — compression `none`: двойного выигрыша
не ожидается и не получено. `--verify` PASS на всех 9 единицах до и после
remount, SHA-256 содержимого идентичен.

### 3.6 Rust (B2-B: синтетический малый workspace, не реальное приложение)

| Метрика median | ext4 | Btrfs | Btrfs zstd:3 |
|---|---:|---:|---:|
| R1 clean build wall, ms | 319 | 318 | 313 |
| R1 FS used delta, B | 2 220 032 | 2 109 440 | 1 581 056 |
| R1 device write, B | 2 580 480 | 2 285 568 | 1 789 952 |
| R2 no-op build, ms | 374,9 | 367,3 | 369,8 |
| R2 incremental build, ms | 555,8 | 555,6 | 565,1 |
| R1 process HWM, kB | ≈29 748 | ≈29 220 | ≈29 924 |
| R2 process HWM | не захвачен (sampler) | не захвачен | не захвачен |

Источник: `b2-b/stats.tsv`. Workspace специально мал; доминирует старт cargo.
Большой существующий Rust-проект **не испытан**.

### 3.7 Большие файлы (L1) и перезапись образов дисков (V1)

L1 (192 MiB): см. §3.1–3.2. V1 — **raw-образ файла** 128 MiB внутри ФС
(guest без `qemu-img`; не QCOW2, не вложенная VM), 16×1 MiB rewrite с
fdatasync:

| V1 median | ext4 | Btrfs | Btrfs zstd:3 |
|---|---:|---:|---:|
| total, ms | 441,7 (289,2–3 786,4) | 351,9 | 315,1 |
| rewrite+sync, ms | 78 (76–90) | 141 (132–181) | 128 (107–142) |
| device write, B | 151 121 920 | 151 674 880 | 70 647 808 |
| whole-guest busy CPU, ms | 190 | 210 | 310 (+63,2%) |
| extents / encoded lines | 2 / 0 | 32 / 0 | 560 / 552 |

Источник: `b2-b`. CoW-перезапись на обеих Btrfs-вариантах медленнее ext4;
zstd не улучшает rewrite latency. NOCOW **не испытан** — отдельный вопрос.

### 3.8 CPU / RAM (наблюдаемые величины, не PSS)

| Измерение | ext4 | Btrfs | Btrfs zstd:3 | Источник |
|---|---:|---:|---:|---|
| W1 whole-guest busy CPU, ms | 200 | 200 | 230 | b1/r1 |
| W2 whole-guest busy CPU, ms | 1 420 | 2 060 | 2 440 | b1/r1 |
| W3 whole-guest busy CPU, ms | 10 760 | 10 950 | 11 000 | b1/r1 |
| DB1 sqlite user+sys, s | 0,277/0,627 | 0,295/0,746 | 0,327/0,696 | b2-a |
| DB1 sqlite peak RSS, kB | 13 640 | 13 632 | 13 640 | b2-a |
| J1 journald peak RSS, kB | 17 172 | 17 496 | 17 400 | b2-a |
| MemAvailable минимум | ~3,0–3,4 GiB на всех этапах (MemTotal ≈3,81–3,99 GiB) | | | все этапы |

PSS не измерялся. R2 HWM отсутствует (см. §3.6). Cold-cache CPU/RAM не измерены.

### 3.9 First boot и ordinary boot (реальный writable root, C1/C2)

| | ext4 (C1/L0) | Btrfs (C1) | Btrfs zstd:3 (C2) |
|---|---|---|---|
| Boot 1 (first boot, credential, пустое состояние) | PASS 74/74 | PASS 74/74 | PASS 75/75 |
| Boot 2 (ordinary, без credential) | PASS 72/72 | PASS 72/72 | PASS 73/73 |
| Boot seconds B1/B2 | в C1 PASS-контексте | 15,849 / 14,368 | 15,801 / 14,183 |
| Journal poweroff interval B1/B2, s | 0,774 / 0,435 | 0,807 / 0,453 | 0,792 / 0,436 |
| root options | ext4 rw | btrfs rw, без compress | `...,compress=zstd:3,...` оба boot при первом shell, без remount |

Источники: `c1/CHECKPOINT.md`, `c2/CHECKPOINT.md` §3–4, §8. Различия времени
внутри разброса C1; регрессии от zstd по одной паре boot не заявляется.
EROFS `/usr` ro + dm-verity + usrhash во всех boot всех профилей PASS.

### 3.10 Persistence

C1/C2: markers `/etc`, `/var/lib/ladentra`, `/home`, login.defs, accounts
18 passwd / 50 group, root shadow hash, machine-id, пресеты 48/48 и оба boot
ID в журнале переживают reboot на всех трёх профилях. D1 (ext4), D1-R1
(обе Btrfs), D2 (все), D3 (все): machine-id/accounts/markers/manifests
стабильны boot1→boot2, PAM без повторного credential, failed units 0.
Источники: `c1`, `c2` §7, `d1` §10/§18, `d2/*`, `d3/*`.

### 3.11 Archive / snapshot / restore (D1, D1-R1)

| Аспект | ext4 (archive) | Btrfs (snapshot) | Btrfs zstd:3 (snapshot) |
|---|---|---|---|
| Механизм | tar 21 585 920 B + xattrs + SHA-256 | ro subvolume snapshot UUID/parent/subvolid | то же |
| Save / restore | 1 080 / 948 ms | save total 2 567 ms (op 13 ms) / restore 1 932 ms | 2 488 ms (op 54 ms) / 1 901 ms |
| Восстановленный manifest | == S0 byte-for-byte | == S0; S1-only отсутствуют | == S0 |
| Shared/exclusive (`btrfs du`) | n/a (независимая копия) | total 21 381 120 / exclusive 0 / shared 21 381 120 | total 20 971 520 / exclusive 0 / shared 5 357 568 |
| Негативы fail-closed | 5/5 PASS (truncated/corrupt/missing checksum/archive) | ro-write, missing, wrong UUID, manifest-mismatch — PASS (R1) | то же PASS |
| Переживает reboot + сжатие | n/a | да | да: filefrag encoded compressible = 128 на обоих boot |

Источники: `d1/CHECKPOINT.md` §5, §18. Снимок не рекурсивен по вложенным
подтомам (продемонстрировано в D1) и не является резервной копией.
Исторически: оригинальный D1 для Btrfs — PARTIAL (restore не выполнен,
S0.manifest не был записан до снимка), Zstd — NOT RUN; завершено в D1-R1
(статус этапа R1 — PARTIAL по provenance tooling, см. §7).

### 3.12 ENOSPC (D2, реальный root 1 GiB, urandom-filler)

| Аспект | ext4 (D2-A) | Btrfs (D2-B1) | Btrfs zstd:3 (D2-B2) |
|---|---|---|---|
| Диагностика | `dd: No space left`, avail 823 296 B | avail 200 704 B | avail 61 440 B |
| Committed chunks | 960 495 616 B | 905 969 664 B | 914 358 272 B |
| Исчерпанный профиль | вся ФС (reserved blocks = 0 в образе) | **Data 99,98%**; Metadata 2,75%; device unallocated 1 048 576 B | **Data 99,99%**; Metadata 2,69% |
| Filler extent-ы | — | — | encoded 0 (urandom хранится несжатым) |
| Recovery | reserve→probe→filler; avail 981 237 760 B | то же; Data Used 948 367 360 → 23 261 184 B | то же; Data Used упал ровно на 16 777 216 B после reserve |
| Offline check | e2fsck -n rc=0 | btrfs check --readonly rc=0 (25 583 616 B used) | btrfs check rc=0 (17 375 232 B used) |
| Kernel FS errors | 0 | 0 | 0 |

Источники: `d2/a`, `d2/b1`, `d2/b2` CHECKPOINT. **Metadata ENOSPC не испытан**
ни на одном Btrfs-профиле; поведение ext4-reserve не испытано (образ без
резерва, filler писал uid 0). Атомарность прерванной записи не заявляется.
D2-B1 `fill.elapsed_ms` невалиден (пропущен `now_ns`, найден после boot1) —
значение отброшено, VM повторно не запускался.

### 3.13 Аварийное восстановление (D3, SIGKILL QEMU при открытой SQLite T2)

| Аспект | ext4 (D3-A) | Btrfs (D3-B1) | Btrfs zstd:3 (D3-B2) |
|---|---|---|---|
| Подтверждённое S1 | 12 080 строк, sha `5c4e5330…` = mirror | то же | то же |
| T2 фактические changes() | UPDATE arm + INSERT 2000; **DELETE arm — no-op** (диапазон id отсутствует в S1) | UPDATE 5940, DELETE 99, INSERT 2000 | UPDATE 5940, DELETE 99, INSERT 2000 |
| WAL при crash | 6 299 512 B | 6 340 712 B | 6 340 712 B |
| Восстановление | integrity ok; recovered == S1; residue 0; probe S2 == mirror | то же + удалённые 99 восстановлены | то же + удалённые 99 восстановлены |
| Offline | e2fsck -n rc=0; qemu-img check rc=0 | btrfs check rc=0 (39 567 360 B used); qemu-img rc=0 | btrfs check rc=0 (23 834 624 B used); qemu-img rc=0 |
| Компрессия после reboot | n/a | off (проверено отсутствие) | `compress=zstd:3` на обоих boot |

Источники: `d3/a`, `d3/b1`, `d3/b2` CHECKPOINT. SIGKILL QEMU на WSL-хосте —
аналог потери гостя, **не** физическое отключение питания: host page cache /
QCOW2 writeback мог поглотить записи иначе, чем на железе. Committed-only-WAL
(коммитнутная транзакция без checkpoint на момент crash) отдельно не испытан.
S0/S1/S2 logical sha тождественны на всех профилях
(`28cc9947…` / `5c4e5330…` / `41da7cb7…`).

## 4. Матрица квалификации

Функциональный результат и соблюдение инженерных ограничений (бюджеты QEMU/
диска, методики) оцениваются раздельно. Машиночитаемая версия —
`docs/fs0-qualification-matrix.tsv`. Статусы: PASS, PASS WITH LIMITATIONS,
PARTIAL, NOT TESTED, FAIL.

| Измерение | ext4 функц. | Btrfs функц. | Zstd функц. | Инженерные ограничения (все профили этапа) |
|---|---|---|---|---|
| Pilot corpus W1 (A, B1-R1) | PASS | PASS | PASS | B1 original PARTIAL (0 данных); R1 PASS WITH LIMITATIONS (2 INVALID внутри бюджета) |
| Реальные файлы W2 | PASS | PASS | PASS | то же |
| Мелкие файлы W3 | PASS | PASS | PASS | то же |
| Sync/rewrite W4 | PASS | PASS | PASS | то же |
| SQLite DB1 (B2-A) | PASS | PASS | PASS | PASS WITH LIMITATIONS (attempt 1 INVALID, потеря tmpfs-снимков) |
| journald J1 (B2-A) | PASS | PASS | PASS | то же; df-delta метрика ненадёжна (в таблице не использована) |
| Rust малый синтетический (B2-B) | PASS WITH LIMITATIONS | PASS WITH LIMITATIONS | PASS WITH LIMITATIONS | **PARTIAL**: attempt 2 превысил 2 GiB planning limit; финальный attempt 3 — 1,62 GiB |
| Большие файлы L1 (B2-B) | PASS | PASS | PASS | то же (PARTIAL по процессу, не по функции) |
| Raw disk-image V1 (B2-B) | PASS WITH LIMITATIONS | PASS WITH LIMITATIONS | PASS WITH LIMITATIONS | то же; V1 — raw-файл, не QCOW2/VM; NOCOW не испытан |
| CPU/RAM наблюдаемые | PASS WITH LIMITATIONS | PASS WITH LIMITATIONS | PASS WITH LIMITATIONS | PASS (нет PSS; R2 HWM потерян sampler-ом) |
| Real root first boot (C1/C2) | PASS | PASS | PASS | C1 PASS WITH LIMITATIONS (5/5 запусков, +1 harness-коррекция); C2 **PARTIAL** (временный пик ~3 GiB > 2 GiB) |
| Real root ordinary boot | PASS | PASS | PASS | то же |
| Persistence состояния | PASS | PASS | PASS | PASS |
| Сжатие по extent-ам | PASS (контроль: нет) | PASS (контроль: none) | PASS (32:1 compressible; none incompressible) | PASS |
| Archive/snapshot/restore (D1/R1) | PASS (archive) | PASS WITH LIMITATIONS | PASS WITH LIMITATIONS | D1 BLOCKED исторически; **D1-R1 PARTIAL** (перезапись tooling-артефакта; 8 запусков при разрешённых 6 — превышение QEMU budget) |
| ENOSPC data (D2) | PASS WITH LIMITATIONS* | PASS | PASS | PASS (B1 — elapsed-метрика отброшена) |
| ENOSPC metadata | NOT TESTED | NOT TESTED | NOT TESTED | NOT TESTED |
| Crash recovery SQLite (D3) | PASS WITH LIMITATIONS | PASS WITH LIMITATIONS | PASS WITH LIMITATIONS | PASS |
| Физическое отключение питания | NOT TESTED | NOT TESTED | NOT TESTED | NOT TESTED |
| Холодный кеш / реальный SSD | NOT TESTED | NOT TESTED | NOT TESTED | NOT TESTED |
| Большой реальный Rust-проект | NOT TESTED | NOT TESTED | NOT TESTED | NOT TESTED |
| NOCOW-профили | NOT TESTED | NOT TESTED | NOT TESTED | NOT TESTED |
| Guest btrfs userspace в образе | n/a | NOT TESTED (payload/tooling только в тестах) | NOT TESTED (то же) | NOT TESTED |
| Secure Boot trust | NOT TESTED | NOT TESTED | NOT TESTED | NOT TESTED |
| VirtualBox / физическое железо | NOT TESTED | NOT TESTED | NOT TESTED | NOT TESTED |

\* ext4 D2-A: образ без reserved blocks — классическое поведение резерва для
непривилегированных писателей не испытано.

Ни одно историческое PARTIAL/BLOCKED/нарушение бюджета не превращено в PASS:
B1 original, B2-B attempt 2, C2 disk peak, D1 BLOCKED, D1-R1 tooling остаются
зафиксированными в §7.

## 5. Точные границы полученных гарантий

Подтверждено экспериментами (QEMU, одноразовые образы, 1 GiB root, одна
конфигурация VM на этап):

1. Все три профиля дают загрузку реального writable root (first + ordinary),
   EROFS `/usr` ro + dm-verity + usrhash независимо от root-ФС, PAM, failed
   units 0, чистый shutdown (QMP guest=true, exit 0).
2. Persistence `/etc`, `/var`, `/home`, machine-id, accounts и журналов через
   reboot — на всех трёх профилях.
3. `compress=zstd:3` реально сжимает extent-ы (32:1 на повторяющихся данных,
   без сжатия на случайных) и сохраняется через reboot, snapshot и restore.
4. Снимки Btrfs: readonly-защита, UUID-идентичность, fail-closed негативы,
   восстановление manifest==S0; снимок разделяет extent-ы (exclusive 0),
   не рекурсивен по вложенным подтомам, не является копией.
5. ext4 archive/restore уровня файлов (tar+xattrs+checksum) с теми же
   негативами; независимая копия, а не снимок.
6. Data-ENOSPC: детектируется errno `No space left`, ранее записанное и
   синхронизированное сохраняется, recovery освобождением reserve→filler
   работает, offline check чист — на всех трёх профилях.
7. SQLite WAL (synchronous=FULL): подтверждённое состояние переживает
   SIGKILL гостя; неподтверждённая T2 отбрасывается WAL recovery;
   integrity_check ok; индексы/данные после reopen валидны.

Не подтверждено (за пределами гарантий): физическое отключение питания;
холодный кеш; реальный SSD и его прошивочный кеш; metadata ENOSPC и
GlobalReserve-pinning под нагрузкой; segmented/large-scale фрагментация и
balance при длительной работе; NOCOW; commit-only WAL на момент crash;
first boot без seeded-окружения в D-сценариях; guest-инструменты управления
Btrfs; Secure Boot; VirtualBox; производительность на больших реальных
проектах; любая статистическая значимость (n=1–3, одна VM-конфигурация).

## 6. Архитектурная рекомендация

**Рекомендуемый профиль по умолчанию (проект решения, ADR-011 DRAFT):**
Btrfs, single-device, **data single, metadata DUP, CRC32C (по умолчанию
mkfs), одна подтомная схема по умолчанию (root = subvol id 5 / `/`),
`compress=zstd:3` обычной эвристикой, без `compress-force`.**

Обоснование по измеренным данным:

- Пространство: на сжимаемых корпусах FS used −48…−53% к ext4 (W1, W4, L1,
  DB1, V1), device write −48…−66%; на уже-сжатых данных W2 −43,2%.
- Снимки: shared extents zstd занимают ~25% размера (5 357 568 против
  21 381 120 B неплотного shared) при тождественной логике.
- Функциональная эквивалентность ext4/Btrfs в boot, persistence, ENOSPC-data
  и crash-recovery на испытанных сценариях; zstd не меняет семантику ENOSPC
  для несжимаемого filler (encoded 0) и переживает snapshot/restore/reboot.

Известные издержки и риски (не скрываются):

- CPU выше: DB1 whole-guest busy +78% к ext4, W2 +72%, V1 +63%; write+sync на
  уже-сжатых данных W2 медленнее ext4 (1 114 против 971 ms).
- CoW-перезапись медленнее ext4 независимо от сжатия (V1 rewrite 141/128
  против 78 ms); NOCOW не испытан и **не вводится обязательным**.
- Guest не содержит btrfs userspace; управление/снимки в продукте потребуют
  либо включения инструментов, либо host/recovery-сценария (см. §7).
- Metadata-исчерпание и физическая потеря питания не испытаны: гарантии §5
  ограничены перечисленным.

Преимущества/недостатки относительно альтернатив:

| | ext4 | Btrfs без сжатия | Btrfs zstd:3 (рекомендуемый default) |
|---|---|---|---|
| Место на сжимаемых данных | 1,0× | ~1,0× | ~0,5× |
| Снимки native | нет (archive-копия) | да, shared extents ≤ логики | да, shared ~25% |
| CPU на DB/W2 | ниже | выше ext4 | выше всех на уже-сжатых данных |
| In-place rewrite образа | быстрее | медленнее (CoW) | медленнее ext4, как Btrfs |
| Зрелость в принятом L0 | принятый O-F root | C1 квалификация | C2 квалификация; продукт не продвигается автоматически |
| Главный риск | нет сжатия/снимков | CoW без выигрыша места | CPU на несжимаемых/уже-сжатых нагрузках; guest-tools отсутствуют |

Явные запреты рекомендации: обязательные NOCOW, квоты или новая разметка
подтомов не вводятся; принятый O-F образ не изменяется; экспериментальный
C2 derivative автоматически продуктовым образом не становится.

## 7. Исторические нарушения и ограничения (сохранены как есть)

| Этап | Что произошло | Статус | Влияние на выводы |
|---|---|---|---|
| FS0-B1 original | harness `emit` с 4 аргументами при `set -u` — abort до монтирования; 1/1 запуск без данных | PARTIAL | измерений нет; заменён R1, не перезачтён |
| B1-R1 attempts 1–2 | INVALID: W2 только 8 файлов; corpus >128 MiB cap | внутри бюджета 3/5 R1 | финальный PASS на исправленном harness |
| B2-A attempt 1 | INVALID: снимки фаз остались в guest tmpfs, не попали в serial | внутри бюджета 2/5 | финальный PASS; attempt сохранён |
| B2-B attempt 2 | INVALID: staging-дерево tooling + EROFS существовали вместе — пик хоста превысил 2 GiB planning limit | **нарушение бюджета** | attempt 3 (1,62 GiB) финальный; нарушение не скрыто |
| C1 | 5/5 QEMU; ext4 boot2 — одна harness-коррекция/переклассификация | DONE с оговоркой | boot-результаты финальных запусков |
| C2 | функциональный PASS при временном пике ~3 GiB (staging + sparse extracts) против лимита 2 GiB | **PARTIAL по ресурсу** | на boot/compression-выводы не влияет |
| D1 original | бюджет 8/8 исчерпан; Btrfs restore не выполнен (S0.manifest после снимка), Zstd NOT RUN | BLOCKED/PARTIAL | ext4 PASS; Btrfs довершён в R1 |
| D1-R1 | первый prepare перезаписал `tooling-ext4.img` (оригинал `158e958e…191d5` потерян; пересобран content-identical `891b645a…9896`, manifest байт-в-байт равен) | **PARTIAL (provenance)** | на FS-измерения не влияет; reuse-пути исправлены |
| D1-R1 запуски | 8 запусков при разрешённых 6 (4 плановых + 4 extras) | **превышение бюджета** | пары переделаны чисто; функциональный PASS обоих Btrfs-профилей |
| D2-B1 | `fill.elapsed_ms` невалиден (пропущен `now_ns`) | метрика отброшена | ENOSPC-доказательство не пострадало |
| D3-A | DELETE-рука T2 целилась в отсутствующий диапазон id → no-op | evidence слабее | у ext4 нет crash-evidence именно по delete-restore |
| D1–D3 boots | seeded `/etc`+machine-id обходит расу `systemd-sysusers` | workaround, не фикс | first boot в D не доказан (доказан в C1/C2/L0) |

## 8. Незакрытые инженерные вопросы

### Обязательные перед U0

1. Причина отказа `systemd-sysusers` в D1 (attempts 1–3 на unseeded `/etc`)
   не установлена. Seeded runtime — workaround, не исправление; герметичный
   first boot (OS_ARCHITECTURE инвариант 8) требует root-cause и теста пустого
   состояния именно на выбранных профилях.
2. Guest btrfs userspace отсутствует в образе (с FS0-A). Нужен продуктовый
   сценарий управления снимками/проверки ФС без host-tooling payload.
3. Metadata ENOSPC на Btrfs (data single/metadata DUP) не испытан; при
   исчерпании метаданных поведение сервисов и recovery неизвестны.
4. Ext4 crash-evidence по DELETE отсутствует (D3-A no-op). Либо повторить
   ext4-сценарий с реальным DELETE, либо явно принять ограничение профиля.
5. Методика потери питания: SIGKILL ≠ power loss. До заявлений о durability
   нужен аппаратный тест или формальное ограничение гарантий.
6. Дисциплина бюджетов: предрасчёт пиков движения staging (прецеденты
   B2-B attempt 2, C2) и запрет перезаписи tooling (D1-R1) — процессные
   гейты с pre-launch проверкой, как в D2/D3.

### Обязательные перед публичным релизом

7. Холодный кеш и реальные SSD не испытаны — производительность не заявлять
   до измерений на целевом железе.
8. Большой существующий Rust-проект не испытан (только синтетика B2-B).
9. VirtualBox и физическое оборудование не квалифицированы.
10. Secure Boot trust chain не квалифицирована.
11. Лицензионные обязательства patched Bash/Readline (GPL-3.0-or-later,
    source-offer до распространения; `docs/bash-readline.md` §, аудит SBOM).
12. U0 и установщик не реализованы (см. §9 требований); выбор root-ФС
    пользователем согласован главным требованием.

### Дальнейшие исследования и оптимизации

13. NOCOW для DB/образов — не испытан; отдельная матрица с потерей CRC при
    NOCOW должна быть явной, если вводить.
14. Committed-only-WAL recovery (коммит без checkpoint при crash).
15. Длительная фрагментация/balance, рост metadata при снимках, политики
    retention снимков; квоты — только если появится измеренная потребность.
16. Расширение статистики (n>3, холодный старт, p95) для любых perf-заявлений.
17. Уровни zstd и альтернативы (lzo/zlib) не сравнивались; zstd:3 выбран как
    разумный default без тюнинга.

## 9. Требования к U0 и будущему установщику

1. **Независимость `/usr`:** защищённый EROFS + dm-verity `/usr` не зависит от
   выбранной root-ФС — доказано одинаковым usrhash и PASS на ext4/Btrfs/zstd
   (C1/C2, все D). Обновление `/usr` (A/B по ADR-009) не меняет root-профиль.
2. **Выбор пользователя:** при установке пользователь выбирает поддерживаемый
   профиль; default (предвыбор) — Btrfs zstd:3; доступны также Btrfs без
   сжатия и ext4. U0 не должен зависеть исключительно от Btrfs.
3. **Сохранение профиля при обновлении:** conversion между ext4↔Btrfs молча
   не выполняется; UKI cmdline несёт `rootflags=compress=zstd:3` только для
   zstd-профиля (прецедент C2: единственный изменённый токен cmdline).
4. **Совместимость обновлений:** signed manifest/UKI/verity применимы одинаково;
   снимки (Btrfs) — optional capability, отсутствие снимков на ext4 не ломает
   A/B-обновление (ext4-альтернатива восстановления состояния — archive-копия
   уровня D1).
5. **Запрет автоматического отката пользовательских данных:** откат ОС/снимка
   не откатывает `/home` молча (инвариант ADR-009.3/.6); миграции состояния —
   явный протокол.
6. **Application consistency:** снимок живого состояния требует quiesce/маяков
   приложений; SQLite-испытания показывают только WAL-семантику, не консистентность произвольных приложений.
7. **Проверка места перед обновлением:** свободное место и будущая стоимость
   (extent sharing не обещать как «бесплатно»); ENOSPC-поведение D2 — базовая линия.
8. **Снимки ≠ резервные копии:** на одном устройстве не защищают от потери
   диска; CRC32C обнаруживает, но не чинит второй копией при data single.
9. **First boot без seeded-окружения** в продукте (см. §8.1) и наличие
   recovery-инструментов для выбранной ФС на rescue-носителе.

U0 и установщик в FS0-E не реализуются.

## 10. Готовность к REL-001

FS0 закрывает вопрос «какой профиль рекомендовать» на уровне измеренных
экспериментов и передаёт архитектору проект ADR-011. До REL-001/публичных
заявлений обязательны пункты §8 (группы перед U0 и перед релизом).
Продуктовая готовность ОС не объявляется. REL-001 самостоятельно не начинается.

## 11. Артефакты E

`docs/fs0-qualification.md` (этот документ),
`docs/fs0-qualification-matrix.tsv`,
`docs/adr/ADR-011-writable-root-filesystem.md` (DRAFT),
`build/fs0/e/CHECKPOINT.md`, обновление `docs/fs0-test-plan.md` §29.
QEMU 0, сборки 0, новых дисков 0, Git-мутаций 0,
`docs/OS_ARCHITECTURE.md` не изменён (фактическая версия v0.2.4).

## 12. Пост-FS0 уточнение: genuine unseeded first boot по профилям (U0-0)

Этот раздел — дополнение после FS0-E; матрица §4 и исторические статусы
§7–§8 не переписываются и не реклассифицируются.

- Причина отказа `systemd-sysusers` (§8, пункт 1 перед U0) установлена
  позже в VM0-A: trailing LF в credential `passwd.hashed-password.root`
  → glibc `putspent()` EINVAL (`docs/vm0-virtualbox.md`,
  `docs/fs0-test-plan.md` §31). Исправленный writer —
  `tests/smoke/vm0_credential.py`.
- Genuine unseeded first boot + ordinary boot после фикса подтверждены
  в QEMU на всех трёх профилях ADR-011: ext4 — VM0-A-R2 (§31 плана);
  Btrfs `compress=zstd:3` — U0-0A (`build/u0/0a/`, §32 плана);
  Btrfs без сжатия — U0-0B (`build/u0/0b/`, §33 плана; compression
  отсутствовала и в UKI cmdline, и в опциях первоначального монтирования).
- Границы прежние: QEMU, один-два запуска на профиль, без физического
  отключения питания, холодного кеша/реального SSD и Secure Boot
  (см. §5, §8 пункты 5,7,9,10 — остаются открытыми до продуктовых заявлений).
