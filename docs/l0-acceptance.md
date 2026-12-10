# L0 acceptance — LAD-002O-G

**Статус: DONE на техническом уровне. L0 не объявляется ACCEPTED этим
документом.** Финальное архитектурное решение остаётся за архитектором.
VM0, FS0 и U0 не начаты.

Дата: 2026-12-09.

## 1. Кандидат и метод

- Критерии: `docs/L0_FIRST_BOOT.md`,
  SHA-256 `72ec7943a4452de4263668955af11bb785472a2dc0eee876d8d6235860855c52`.
  Файл не изменялся.
- Архитектура: `docs/OS_ARCHITECTURE.md` v0.2.4,
  SHA-256 `06e948af6cea5e1cac4fb37f96a1993c04a454d1d951c0ec5b68a970011d9936`.
- Раскладка: `docs/l0-disk-layout.md`,
  SHA-256 `c0964d19fab6de0555cc5da5324ac34bf8e35e888b68eaebb638f1a810046caa`.
- Финальный кандидат: `build/l0/o-f/ladentra-l0-o-f.raw`
  - SHA-256 `35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315`
  - usrhash `88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb`
  - logical size 5,101,339,136 bytes (4.751 GiB); фактически занято 788 MiB.

Метод O-G:

- один fresh sparse QCOW2 overlay `build/l0/o-g/disk.qcow2` с O-F RAW в
  качестве backing image;
- отдельный `build/l0/o-g/OVMF_VARS.fd`, один и тот же для обеих загрузок;
- Boot 1 — first boot с внешним credential; Boot 2 — повторная загрузка без
  credential;
- 0 полных сборок ОС; 2/2 разрешённых QEMU-запуска; дополнительных VM нет;
- общий RAW (а значит, и UKI внутри него) и защищённый `/usr` не
  изменялись.

Классы доказательств в матрице:

- **O-G direct** — реальные запуски 1 и 2 на финальном кандидате;
- **O-F direct** — принятые запуски на том же финальном кандидате до O-G;
- **historical** — ранее принятые O-C/O-E-B доказательства, не выдаются за
  повторные испытания O-G;
- **compatibility** — статические проверки точного SHA-256 и неизменности
  компонентов.

## 2. Неизменность и бюджет

| Проверка | Результат |
|---|---|
| O-F RAW SHA-256 до O-G | `35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315` |
| O-F RAW SHA-256 после O-G | `35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315` |
| R1 | `660e2bad93232cd47db683af3659496661818ec8bf41001d2ac8dfeb89740f6b` — не изменён |
| O-D-B | `07e5e76d65ffe96c87c9219b0851f6bf4055b99f2a3b6225e7409d33c7e19f77` — не изменён |
| O-C | `d43ba78dae797b198645b743b65fc7f2ae3df79dd8f1948ee0dd2850f6af258c` — не изменён |
| O-B | `9c0c5745ffbe3ce5caecb4a70ec70089363b4aae706f5478c1586d0f69e02a20` — не изменён |
| R6C | `d356dfc4caeac3f0a81583cd0c8d9b2f951653c23382bc9ab6e7f83b65add5dc` — не изменён |
| Полные сборки O-G | **0/0** |
| QEMU O-G | **2/2** (Boot 1, Boot 2) |
| Дополнительные VM | нет |

Полный RAW-клон не сохранялся. Для чтения ESP финального overlay был
кратковременно создан sparse `qemu-img convert`-файл, который сразу удалён;
постоянной полной RAW-копии нет. Исторические артефакты и кеши не удалялись.

## 3. Контрольные суммы доказательств

| ID | Файл | SHA-256 |
|---|---|---|
| E1 | `build/l0/o-f/build-final.log` | `303170a84f426ce41025928fc76b8e0688023dde34a59d06ed49cf2eda9a525f` |
| E2 | `build/l0/o-f/ladentra-l0-o-f.manifest` | `40ee290e5fd97ee0947910ebfe45ecfcf4f8979dfdde2b58d3064bc8bc9d1682` |
| E3 | `build/l0/o-f/packages.sha256` | `d6707d370d7661b85b7f07b90631424b3a750e135cc8504120c1b9714cfe4fe0` |
| E4 | `build/l0/o-g/static-checks.txt` | `b9e9e37d8c3984d642cb973208dcffc0ee5a1bdadf023c1e4abaeb715c9e09cb` |
| E5 | `build/l0/o-f/smoke/positive-final/summary.json` | `75f4a154fb44267633ecd2cc44315e5fb9a8d10d7027a0efdbdf4222ecad82a5` |
| E6 | `build/l0/o-f/smoke/positive-final/journal.txt` | `03636c8e84817ab7e1962ab6523cd9fe6d66c000e3f03f3b025264769d46c285` |
| E7 | `build/l0/o-f/smoke/negative/summary.json` (original) | `fae1593f03a483f27064baa8a73b40479f584ffa356fbe4888d50248b6488bcc` |
| E8 | `build/l0/o-f/smoke/negative/summary-reclassified.json` | `52086b1ef822d96c0a763d7a9b3b7a26f23ca99626948a1401a235d120ab563a` |
| E9 | `build/l0/o-f/smoke/negative/journal.txt` | `e6391fbcf436baeddcf8e1e8387ffe73101ad07a098e994b027b9aa451722d3f` |
| E10 | `build/l0/o-g/smoke/boot1/summary.json` | `e4a91bff2d40f4271bc10951bf0dd994f8393dbebf2df4808d0dfa1c591129c6` |
| E11 | `build/l0/o-g/smoke/boot1/journal.txt` | `5ff9035e3531145cab2425a20cbb24aad3ac8c042c7f6c63bea56351964e9e32` |
| E12 | `build/l0/o-g/smoke/boot1/serial.log` | `c5a12414531b992ca683b992fafeb930919420488082851e3f527425043b16c3` |
| E13 | `build/l0/o-g/smoke/boot1/qmp-events.json` | `63a95bbded1efedddc35f418df1c08e60675105e971ba1608ad4bd0eae30c499` |
| E14 | `build/l0/o-g/smoke/boot2/summary.json` | `90856d5a2ba2bbca839de39edc76d7bf12771a0b5600f0da6697e3377dc68e6c` |
| E15 | `build/l0/o-g/smoke/boot2/journal.txt` | `ccefc2c51ae32380b264f0c32eca97c797713402a79300c8c6fc8a35314966ed` |
| E16 | `build/l0/o-g/smoke/boot2/serial.log` | `ee72fda709be7b4c49f5c80227544d3b372beda4ae86f83f9b0099493f10ae2e` |
| E17 | `build/l0/o-g/smoke/boot2/qmp-events.json` | `9c1a8c9c84232ac2bc9e318f1c2ac654190397201c1042c88964f9839137b436` |
| E18 | `build/l0/o-g/smoke/persistence-summary.json` | `729ad9b00308e85a2b4a5875a0ced81d08d5f9a29870a7730b1f6802672ddf5f` |
| E19 | `build/l0/o-g/persistence-state.json` | `983c6252067ba4173e50b39161b1dfcb9198d59bac47a4269446115c0e901a8b` |
| E20 | `build/l0/o-g/package-sizes.tsv` | `e99f7a193d2fb1c3434baac3cc514d84556ef608f24049bc333ba987d4fde19f` |
| E21 | `build/l0/o-g/evidence/autonomous-tests-final.log` | `64fad067efcc1a0d37eee49ba6c550db815ea7c6470321f464727bbdf3fca53e` |
| E22 | `build/l0/o-g/evidence/health-fixtures.json` | `6be35f77ad38fd2ec25b6a5eef0c87a1e22cc8edb918f887c96f93f88618f0cc` |
| E23 | `build/l0/o-g/evidence/persistence-evidence.txt` | `cf69b1f698d7a057b16a1cfbe731ec09a45490bf3dcf3801b2980ca2b806c841` |
| E24 | `build/l0/o-g/evidence/negative-reclassified.json` | `52086b1ef822d96c0a763d7a9b3b7a26f23ca99626948a1401a235d120ab563a` |
| E25 | `build/l0/o-g/evidence/build-command-signatures.txt` | `42167c5050380f300c6f7f4826545e29ec0d6633651f1902e34f10fd178cbd16` |
| E26 | `build/l0/o-g/evidence/tool-versions.txt` | `d3ed1e7c758d32c77cac2dabd7aac753bc7495a497ddebc3b3cc2ec4ae3cbb7c` |
| E27 | `build/l0/o-g/evidence/secret-scan.txt` | `f0c58c67622d751dd8ccff9915c3364d887632bb5e4bd06acd90aa2598c57be7` |
| E28 | `build/l0/o-g/evidence/image-sizes.txt` | `dd8dcbe96a43c1d6d44db0438a7127e220b10a25f6dce1261c63abd41eaf564b` |
| E29 | `build/l0/o-g/evidence/git-status.txt` | `da070b8bb14820c3cd1cb05357b1684256cfeb3ac6e4acba5c00ce95f9881536` |
| E30 | `build/l0/o-g/evidence/disk-final.txt` | `919bd84909917f732c09d65e4fef6fea1e7f0b72a7e34852469fa326aed3c021` |
| E31 | `build/l0/o-g/evidence/checksums.txt` | итоговая таблица всех перечисленных файлов |

E31 — итоговая таблица всех перечисленных файлов; значения выше сверены с
E31.

## 4. Матрица критериев L0_FIRST_BOOT.md

Колонка «Артефакт» использует **IMG** =
`build/l0/o-f/ladentra-l0-o-f.raw`, SHA-256
`35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315`.

| # | Точный критерий | Статус | Артефакт и SHA-256 | Фактическое доказательство | Журнал | Ограничения |
|---:|---|---|---|---|---|---|
| 1 | Чистая сборка по документированной команде; manifest с закреплёнными версиями и происхождением, лог сборки и размер артефакта | **PASS** | IMG; E1; E2; E3; E20 | `mkosi -C os/image/l0-o-f --force build`; build rc 0; 138 packages; manifest JSON; package sizes 138/138; RAW 5,101,339,136 bytes logical / 788 MiB actual | E1, E2, E3, E20 | Сборка выполнена до O-G; O-G не пересобирал ОС |
| 2 | QEMU/OVMF доходит до рабочей консоли и минимального health check в заданный до запуска лимит 120 с; PID 1 = systemd; getty работает; журнал доступен; `/var` доступен для записи; Интернет не требуется | **PASS** | IMG; E10; E11; E12; E14; E15; E16 | Boot 1: boot/login 16.405 s, PAM 16.741 s, health PASS (journal monotonic 11.693 s); Boot 2: boot/login 14.546 s; PID1 systemd, serial getty, journald, `/var` write/read PASS; QEMU `-nic none`; health gate проверен в O-F и Boot 1 | E11, E12, E15, E16 | Health gate активен только при counted boot; на Boot 2 счётчика нет |
| 3 | `findmnt /usr` подтверждает read-only; `dmsetup table` подтверждает verity именно для `/usr`; UKI содержит соответствующий `usrhash`; попытка изменения `/usr` отклоняется | **PASS** | IMG; E4; E10; E14 | `/usr` = `/dev/mapper/usr erofs ro,...`; `verity_target=True`; usrhash `88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb` совпадает; `/usr` write rejected, leftover нет; offline `veritysetup verify` rc 0 | E4, E10, E14 | Только `/usr`; writable root намеренно не verity |
| 4 | `bootctl status/list` и записи ESP подтверждают systemd-boot, UKI и счётчик попыток до подтверждения; успешная загрузка снимает счётчик; отказ health check не подтверждает слот; полный A/B — U0, не L0 | **PASS** | IMG; E5; E6; E7; E8; E9; E11 | Начальный ESP: только `ladentra-7.3.7-arch1-1+3.efi`; `bootctl` current entry `ladentra-7.3.7-arch1-1.efi`; Boot 1 health видит `+2-1`, затем bless; после bless ESP только uncounted UKI. O-F negative: health fail → boot-complete dependency fail → bless dependency fail → ESP остаётся `+2-1`, uncounted копии нет | E6, E9, E11 | Один слот; A/B fallback, automatic reset и updater — U0/NOT RUN |
| 5 | Изначально пустые `/etc` и `/var` (кроме документированных структурных точек/provision) корректно инициализируются; sysusers/tmpfiles без ошибок; повторная загрузка не стирает созданный маркер состояния | **PASS** | IMG; E4; E10; E14; E19; E23 | Pre-boot `/etc` пуст; `/var` только `log/journal`; Boot 1 sysusers/tmpfiles/firstboot/machine-id commit PASS, factory 55/55, presets 48; Boot 2 firstboot skipped, preset policy 0, все 3 маркера и `login.defs` сохранены | E10, E14, E23 | Маркеры созданы в тестовом overlay, не в общем RAW |
| 6 | Чистое выключение и журнал фактических проверок PASS/FAIL/NOT RUN; отсутствие Secure Boot не выдавать за защиту от подмены | **PASS** | IMG; E10; E13; E14; E17 | Boot 1 shutdown 6.393 s, Boot 2 5.079 s; QMP `SHUTDOWN guest=true`; QEMU exit 0; полный журнал boot ID; stop-timeout/SIGKILL нет; Secure Boot/TPM не заявляются | E10, E13, E14, E17 | Secure Boot, TPM, trusted boot — NOT RUN / out of scope |

UNKNOWN: none. NOT RUN относится только к явно перечисленным out-of-scope
направлениям (A/B, reset, updater, Secure Boot/TPM, Btrfs/FS0, U0, GUI,
VM0, physical power-loss).

## 5. Обязательные технические направления

| Направление | Статус | Доказательство |
|---|---|---|
| Чистая документированная сборка | **PASS** | E1, E2, E3; `mkosi -C os/image/l0-o-f --force build`; build rc 0 |
| Фиксированные версии и provenance | **PASS** | E2 138 packages; E3 138/138 checksums, 0 `NOT_CACHED`; snapshot `2026/12/06`; E20 package sizes |
| Merged-/usr | **PASS** | Boot 1/2 `runtime.merged-usr`: `/bin`, `/sbin`, `/lib`, `/lib64` symlinks |
| UEFI / systemd-boot / UKI | **PASS** | `runtime.efi`, `runtime.bootloader`, `runtime.boot-uki`; serial `Current Entry: ladentra-7.3.7-arch1-1.efi` |
| Рабочая консоль | **PASS** | `boot.serial_getty`, `boot.login`, `auth.pam` на обеих загрузках |
| EROFS `/usr` ro | **PASS** | `runtime.usr-fs`: `erofs ro,...`; `/usr` write rejected |
| dm-verity | **PASS** | `runtime.usr-verity`: `verity_target=True`, expected usrhash match; offline verify rc 0 |
| `usrhash` | **PASS** | `88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb`; UKI `.cmdline`; GPT UUIDs |
| Writable state | **PASS** | `/` ext4 rw; `/var` create/read/sync/remove; persistent journal |
| Пустое pre-boot state | **PASS** | `/etc` только `.`/`..`; `/var` только `log/journal`; E4 |
| sysusers / tmpfiles / factory | **PASS** | Boot 1: sysusers, tmpfiles setup/dev/early, firstboot, machine-id commit PASS; factory 55/55 |
| PAM | **PASS** | Boot 1 external credential + PAM; Boot 2 PAM без повторной credential; `pam_unix` session |
| Persistence | **PASS** | Boot 2: 3 markers, `login.defs`, accounts 18/50, presets 48/48, root hash, machine-id, journal двух boot ID |
| Boot counting | **PASS** | Начальный `+3`; Boot 1 `+2-1`; bless removes counters; final ESP uncounted |
| Health gate | **PASS** | 12 checks PASS; `Requires=`/`After=`; health before boot-complete; O-F negative fails closed |
| Positive bless | **PASS** | O-F 72/72; O-G Boot 1 bless `Marked boot as 'good'`; final ESP uncounted |
| Negative no-bless | **PASS** | O-F negative reclassified; health fail; bless dependency fail; counter remains; no uncounted UKI |
| Штатное выключение | **PASS** | Boot 1 6.393 s; Boot 2 5.079 s; QMP guest=true; QEMU exit 0; no stop-timeout/SIGKILL |
| R6C Bash/Readline | **PASS** | Bash `5.3.20-3`, Readline `8.3.6-3`, `_rl_pending_eof`; binary provenance mismatch 0 |
| Отсутствие секретов в общем образе | **PASS** | Common RAW: password/hash absent; factory shadow `*`; credstore empty; E27 |
| Лицензии/provenance upstream | **PASS (документировано)** | `docs/licensing.md`, `docs/bash-readline.md`; GPL obligations; публикация/SBOM не выполнялись |

## 6. Исторические negative/recovery доказательства

Эти проверки **не** повторялись в O-G и не выдаются за новые запуски.

| Проверка | Статус | Артефакт | Доказательство |
|---|---|---|---|
| O-C corruption-negative | **PASS (historical)** | `build/l0/o-c/negative-corrupt.raw` SHA-256 `4a43fabbdd81cb1cdf8685cc1d5fe57256865e18bb01b9f9910ff3cf8098a84c` | Изменён block 0 защищённой области; offline verify failed at position 0; VM: `data block 0 is corrupted`, `reached maximum errors`; нормального login нет |
| O-C missing-usrhash | **PASS (historical)** | `build/l0/o-c/negative-missing-usrhash.raw` SHA-256 `296f20a397c8dee3c59d8bf8eb718d7670ead5e598ed3fe3851aaca83923fb90` | UKI без `usrhash=`; `systemd-veritysetup@usr.service` failed; `/usr` не смонтирован; login не достигнут; silent fallback нет |
| O-E-B interrupted first boot A | **PASS (historical)** | `build/l0/o-e-b/disk-A.qcow2` SHA-256 `adb4f92e978be9683396cac5de922cce4c3a415006a75020aec7180ab9d52b49` | Interrupt после switch-root; recovery 50/50 PASS; machine-id new; 18/50 accounts; 55/55 factory; 48 presets; failed 0 |
| O-E-B interrupted first boot B | **PASS (historical)** | `build/l0/o-e-b/disk-B.qcow2` SHA-256 `6a05c844c48b2477fad50121afd18686fa116e54b5ca6599db884757fd62abd6` | Interrupt во время tmpfiles; recovery 48/48 PASS; existing password preserved; 55/55 factory; 48 presets; failed 0 |

O-C negative logs: `build/l0/o-c/smoke/negative-corrupt/`,
`build/l0/o-c/smoke/negative-missing-usrhash/`.
O-E-B logs: `build/l0/o-e-b/smoke/recovery-A/`,
`build/l0/o-e-b/smoke/recovery-B/`; checkpoints
`build/l0/o-c/CHECKPOINT.md`, `build/l0/o-e-b/CHECKPOINT.md`.

## 7. Сборочная воспроизводимость и provenance

- Точная команда: `mkosi -C os/image/l0-o-f --force build > build/l0/o-f/build-final.log 2>&1`.
- Snapshot: `2026/12/06`; `CacheOnly=always`; `RepartOffline=yes`.
- Build log: E1; rc 0; main install 136 packages (including base/linux);
  initrd 94 packages; manifest union 138 packages.
- Manifest: E2, 138 packages; `size=0` во всех записях, поэтому построена
  отдельная таблица E20: 138/138 строк, archive bytes + installed bytes +
  SHA-256 + path; missing 0.
- Package checksums: E3, 138/138, `NOT_CACHED` 0; все пути доступны.
- Проверка подписей: build log содержит `checking keyring...` и
  `checking package integrity...` для initrd и main install (E25). В
  `mkosi.cache/packages/cache/pacman/pkg` — 149 `.pkg.tar.zst` и 149 `.sig`.
  Это относится к repo-пакетам. Локальные R6C `bash`/`readline` не являются
  Arch-подписанными пакетами: они закреплены SHA-256 и принятым provenance;
  их SHA-256 не выдаётся за проверку подписи.
- Factory whitelist: 55 файлов; build-time manifest
  `/usr/share/ladentra/factory-manifest.tsv`; runtime `runtime.factory-files`
  missing 0; `runtime.factory-provenance` mismatch 0.
- Binary provenance: `/usr/share/ladentra/binary-provenance.tsv`;
  `runtime.binary-provenance` mismatch 0; R6C Bash/Readline hashes совпадают.
- Секреты: common RAW не содержит test password/hash; factory shadow root
  `*`; credstore пуст; private password/hash files mode 600; E27.
- Лицензии: `docs/licensing.md` (MIT OR Apache-2.0 для оригинального кода;
  upstream GPL/LGPL не перелицензируются); `docs/bash-readline.md`
  (Bash/Readline GPL-3.0-or-later, patches — derivative; source-offer/SBOM
  audit до публикации). Публикация не выполнялась.

## 8. Статические проверки O-F/O-G

E4 подтверждает точный финальный SHA-256:

- GPT: ESP 1024 MiB; EROFS `/usr` 1280 MiB; verity hash 32 MiB; ext4 root
  1024 MiB; reserve 1504 MiB; backup GPT.
- `fsck.erofs` rc 0; `veritysetup verify` rc 0.
- UKI `.cmdline`: ровно один `usrhash=88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb`,
  `rw`, `root=gpt-auto`, `mount.usr=dissect`, `mount.usrflags=ro`;
  standalone `ro` отсутствует.
- Связь `usrhash` с GPT: data UUID
  `88E7EC77-0B49-C1E2-721E-94E16A4CE4DF` = первые 128 бит; hash UUID
  `E083DABE-7D03-0244-2453-F428718FADCB` = последние 128 бит.
- UKI `.osrel` / runtime: `NAME="Ladentra OS"`, `ID=ladentra`.
- Initial ESP: только `ladentra-7.3.7-arch1-1+3.efi`; uncounted duplicate
  отсутствует.
- Pre-boot `/etc` пуст; `/var` только `log/journal`.
- Health script 5176 bytes, service 861 bytes, drop-in 420 bytes в защищённом
  `/usr`. 12 проверок: PID1; identity; counted UKI +
  `LoaderBootCountPath`; `usrhash` + реальный dm-verity mapping/root hash;
  EROFS `/usr` ro; root rw; `/var` create/read/sync/remove; machine-id;
  journald; dbus-broker/dbus.socket/logind; serial getty + getty@tty1;
  no failed units.
- Dependency graph: health `After=multi-user.target`,
  `Before=boot-complete.target`; drop-in
  `boot-complete.target.d/50-ladentra-health.conf` добавляет
  `Requires=ladentra-boot-health.service` и
  `After=ladentra-boot-health.service`; bless сохраняет
  `Requires=boot-complete.target` и
  `After=local-fs.target boot-complete.target`; generator добавляет bless
  в `basic.target.wants` только при наличии `LoaderBootCountPath`.
  `systemd-analyze verify` rc 0, цикла нет.
- `factory_shadow_root *`; `/usr/lib/credstore` пуст.
- R6C pair: Bash `5.3.20-3`, Readline `8.3.6-3`; package hashes,
  `_rl_pending_eof` и binary-provenance mismatch 0.
- O-F static checks: `build/l0/o-f/static-checks.txt`; unit relations:
  `build/l0/o-f/unit-relations.txt`; `unit-verify-final.txt`.

## 9. Исправление классификации negative

Исходный `summary.json` O-F negative **сохранён без изменений**: verdict
FAIL, 43 PASS / 2 FAIL (E7). Новый файл E8 не переписывает историю:

- `runtime.failed` остаётся FAIL и явно помечен как **expected**:
  единственный failed unit — `ladentra-boot-health.service`;
- `firstboot.machine-id` переклассифицирован в **N/A**, потому что
  empty-state checks в этом запуске не запрашивались, а
  `offline.machine-id` PASS; это не игнорирование реального FAIL;
- добавлены отдельные критерии:
  `negative.expected-health-failure`,
  `negative.boot-complete-blocked`,
  `negative.bless-blocked`,
  `negative.counter-remains`,
  `negative.serial-console`,
  `negative.qmp`,
  `negative.firstboot-na`,
  `negative.unexpected-failures`,
  `negative.mandatory-evidence`;
- итог: 51 PASS, 1 expected FAIL, 2 N/A; unexpected failures — none;
  missing mandatory evidence — none; verdict PASS.

Новые автономные регрессии (5, всего 65):

1. expected health failure принимается;
2. неожиданная неисправность (`runtime.dbus`) валит классификацию;
3. отсутствующее обязательное доказательство валит классификацию;
4. реальный `firstboot.machine-id` FAIL при наличии runtime-проверок не
   становится N/A;
5. неожиданный failed unit (кроме health) валит классификацию.

Повторный анализ выполнен без нового QEMU по сохранённым E7/E9 и
`build/l0/o-f/negative-analysis.json`.

### O-F negative runtime (direct prior evidence)

- Fresh disposable overlay с test-only writable provision:
  `/etc/systemd/system/getty@tty1.service.d/override.conf` с
  `ConditionPathExists=/run/ladentra-test-getty-unavailable`; serial getty
  остаётся доступным.
- Counted UKI загружен; health видит `+2-1`; реальный отказ:
  `ladentra-boot-health: FAIL: getty@tty1.service is not active`.
- `Dependency failed for Boot Completion Check`;
  `systemd-bless-boot.service: Job systemd-bless-boot.service/start failed
  with result 'dependency'`; `Marked boot as 'good'` отсутствует.
- ESP после shutdown остаётся только
  `ladentra-7.3.7-arch1-1+2-1.efi`; uncounted копии нет.
- Serial diagnostic console и PAM login работали; shutdown 3.250 s; QMP
  `guest=true`; QEMU exit 0.
- Исходный summary FAIL by design; E8 — отдельная классификация с expected
  health failure, N/A empty-state и проверкой отсутствия unexpected
  failures/missing evidence.

## 10. Boot 1 — first boot, credential, bless

Один и тот же overlay/OVMF, credential передан только в Boot 1.

Ранее принятый O-F positive-final на том же кандидате: **72/72 PASS**
(E5/E6), initial ESP `+3`, health `+2-1`, health PASS, boot-complete, bless,
final ESP uncounted; boot 16.043 s, shutdown 5.387 s, QMP `guest=true`,
QEMU exit 0, failed units 0.

- 65/65 checks PASS (E10); boot 16.405 s; shutdown 6.393 s; QMP
  `guest=true`; QEMU exit 0; failed units 0.
- Initial ESP: `+3`; health:
  `LoaderBootCountPath=/EFI/Linux/ladentra-7.3.7-arch1-1+2-1.efi`;
  `current-entry=ladentra-7.3.7-arch1-1.efi`;
  `counted-base=ladentra-7.3.7-arch1-1.efi`; все 12 health checks OK
  (journal monotonic 11.693 s);
  `Reached target Boot Completion Check`; bless
  `Marked boot as 'good'. (Boot attempt counter is at 1.)`.
- First boot: sysusers, tmpfiles setup/dev/early, firstboot, machine-id
  commit, ldconfig PASS; factory 55/55; PAM login; `/var` writable;
  EROFS + dm-verity; Bash/Readline R6C.
- Созданы маркеры:
  `/etc/ladentra-l0-final-test`,
  `/var/lib/ladentra/l0-final-test`,
  `/home/ladentra-l0-final-test`;
  добавлен комментарий `LADENTRA_L0_FINAL` в `/etc/login.defs`.
- Зафиксированы checksums, mode 644, uid/gid 0/0, boot ID
  `e269d20c83464116862cdf28f111fc54`, machine-id
  `945e02b0275c43a7a74480fc03a08e6b`, accounts 18 passwd / 50 group,
  presets 48. После изменения `login.defs` выполнен `sync`; затем штатное
  выключение.
- После shutdown ESP содержит только
  `ladentra-7.3.7-arch1-1.efi`; счётчик снят.

## 11. Boot 2 — обычная загрузка blessed системы

Тот же overlay и OVMF_VARS; credential **не** передавался.

- 63/63 checks PASS (E14); boot 14.546 s; shutdown 5.079 s; QMP
  `guest=true`; QEMU exit 0; failed units 0.
- `Current Entry: ladentra-7.3.7-arch1-1.efi`; counted UKI не загружался;
  `LoaderBootCountPath` отсутствует; boot counting не инициализировался
  заново.
- Health/bless на Boot 2: **не активировались**. Это штатное поведение
  systemd: `systemd-bless-boot.service` и `boot-complete.target` pull-ятся
  только при наличии `LoaderBootCountPath`; после успешного bless счётчика
  нет, поэтому target/health/bless не запускаются. Ошибочного dependency
  failure нет, failed units 0. Health unit остаётся установленным и
  продолжит gate-ить будущие counted boot.
- PAM работает без повторной credential; root hash стабилен;
  `persistence.password-without-reprovision` PASS. Bless не запускался
  принудительно, `ConditionFirstBoot` не форсировался.
- Новый boot ID `5d96695b0f414057ae8ebe0f0c3b461a`; machine-id стабилен
  `945e02b0275c43a7a74480fc03a08e6b`.
- Маркеры, `login.defs`, accounts 18/50, root hash, presets 48/48
  сохранены; firstboot skipped, preset policy 0; journal содержит оба boot
  ID; dbus/logind/journald/getty работают.
- EROFS ro + dm-verity, usrhash, `/usr` write rejected, `/var` writable,
  Bash/Readline R6C — PASS. R6C pair provenance: package hashes,
  `_rl_pending_eof` в Readline и ссылка из Bash.

## 12. Persistence

| Объект | Boot 1 | Boot 2 |
|---|---|---|
| `/etc/ladentra-l0-final-test` | создан, SHA-256 `c49ba742134beb476b9deb71f9a1baf5c395be2f8ba957f2a3de135f38e4cffa` | сохранён, тот же SHA-256, mode 644, uid/gid 0/0 |
| `/var/lib/ladentra/l0-final-test` | создан, SHA-256 `488709b2ee2fbc3c85546bc7d140fd88e96a6d26faf95108582cefca71fba772` | сохранён, тот же SHA-256, mode 644, uid/gid 0/0 |
| `/home/ladentra-l0-final-test` | создан, SHA-256 `68cbf3dbd076e08f00f965ffcdccd169e49f9579953634341afe8f2ec137e9f6` | сохранён, тот же SHA-256, mode 644, uid/gid 0/0 |
| `/etc/login.defs` | комментарий `LADENTRA_L0_FINAL`; SHA-256 `4c09b5af355369b2421598ae459fefad0f9b60f7149729f48dd41530a8364bbf` | сохранён, тот же SHA-256, комментарий присутствует |
| accounts | 18 passwd / 50 group | 18/50; дублей нет; root hash стабилен |
| presets | 48 | 48/48; symlinks стабильны |
| journal | boot ID 1 | boot ID 1 + 2 |
| firstboot | выполнен | skipped; preset policy 0 |

## 13. Runtime, verity и shutdown

| Параметр | Boot 1 | Boot 2 |
|---|---|---|
| Boot time | 16.405 s | 14.546 s |
| Shutdown time | 6.393 s | 5.079 s |
| QMP SHUTDOWN | `guest=true` | `guest=true` |
| QEMU exit | 0 | 0 |
| Failed units | 0 | 0 |
| `/usr` | EROFS ro on `/dev/mapper/usr` | same |
| dm-verity | target, usrhash match | same |
| `/usr` write | rejected, no leftover | same |
| `/var` | write/read/cleanup | same |
| Bash/Readline | 5.3.20-3 / 8.3.6-3, `_rl_pending_eof` | same |
| Journal | full current boot ID | full both boot IDs |
| stop-timeout/SIGKILL | none | none |

## 14. Автономные тесты и CI-совместимый запуск

- `python3 -m unittest -v tests/smoke/test_smoke.py` — **65/65 PASS**,
  23.752 s (E21). 60 предыдущих + 5 negative-classification регрессий.
- `python3 tests/smoke/health_fixtures.py --output build/l0/o-g/evidence/health-fixtures.json` — **10/10 PASS**
  (E22): healthy; missing usrhash; wrong verity mapping; EROFS without
  verity; unwritable `/var`; missing mandatory getty/service; missing
  machine-id; incomplete `bootctl`; malformed `dmsetup`; failed units.
- Инструменты: Python 3.11+ (фактически 3.14.10), QEMU/KVM, OVMF,
  `qemu-img`, `sfdisk`, `debugfs`, `journalctl`; сеть не нужна.
- Входы: immutable image, private password file (только mode B/Boot 1),
  OVMF vars, fresh overlay. VM: Q35/KVM, `-cpu host`, 4 vCPU, 4096 MiB,
  virtio-blk, `-nic none`, без host shared directories.
- Exit codes: 0 PASS, 1 FAIL, 3 UNKNOWN; отчёты `summary.json`,
  `serial.log`, `qmp-events.json`, `journal.txt`, `qemu.log`.
- Это обычный `unittest`-запуск, без нового CI-сервиса и оркестратора.
- Для persistence: `tests/smoke/ladentra_persistence.py` с теми же
  параметрами VM и `--state`/marker-опциями; summary E18.

## 15. Размеры

| Объект | Logical | Actual |
|---|---:|---:|
| O-F RAW | 5,101,339,136 bytes (4.751 GiB) | 825,249,792 bytes (788 MiB) |
| O-G overlay | 5,101,339,136 bytes virtual | 8,192,000 bytes (7.8 MiB) |
| OVMF_VARS | — | 540,672 bytes (528 KiB) |
| Package size table | 138 rows | archive + installed bytes |

Полный RAW-клон не сохранялся; overlay использует O-F RAW как backing.

## 16. Версии инструментов

Host:

- WSL2 kernel `6.18.58.1-microsoft-standard-WSL2`, x86_64;
- mkosi `27.1-1`; systemd `262.2-1`; QEMU `11.1.4-1`;
- OVMF `edk2-ovmf 202611-1`; erofs-utils `1.9.4-2`;
- cryptsetup `2.8.9-1`; e2fsprogs `1.47.4-1`; dosfstools `4.2-5`;
- Python `3.14.10`.

Image:

- Arch snapshot `2026/12/06`; 138 packages;
- kernel `7.3.7-arch1-1`; systemd `262.2-1`;
- glibc `2.44+r78+gfcfb867c58ab-1`;
- Bash `5.3.20-3`; Readline `8.3.6-3`.

E26 — сохранённый вывод версий.

## 17. Git status/diff

`git add/commit/push/reset/clean` не выполнялись. E29:

- pre-existing tracked changes: `.gitignore`, `README.md`,
  `os/image/mkosi.conf` — не мои;
- новые untracked: `os/image/l0-o-b/`, `l0-o-c/`, `l0-o-d/`,
  `l0-o-d-r1/`, `l0-o-f/`, `os/image/mkosi.prepare`,
  `os/image/packages/`, `tests/bash-readline/`, `tests/smoke/`,
  `tools/build-shutdown-fix-packages.sh`, docs;
- `build/` ignored.

## 18. Дисковое пространство

Финальное измерение E30:

- Windows C: free **19,184,746,496 bytes = 17.86 GiB**;
- использовано 492,113,489,920 bytes; C: 97%;
- WSL `/dev/sdd`: 82G used, 875G avail;
- это выше 15 GiB stop threshold и 10 GiB minimum forecast.

Исторические артефакты и кеши не удалялись; fstrim/VHDX compaction/WSL
shutdown не выполнялись. Снижение free space за сессию связано с ростом
WSL VHDX/активностью хоста, а не с удалением исторических артефактов.

## 19. Ограничения и non-claims

- Один слот; нет A/B fallback, automatic reset, updater.
- Нет Secure Boot/TPM/trusted boot; отсутствие Secure Boot не является
  защитой от подмены.
- Нет Btrfs/FS0, U0, GUI, VM0, физического power-loss теста.
- Boot 2 не активирует health/bless, потому что счётчика нет; это штатное
  поведение systemd, а не пропуск обязательной проверки.
- O-F negative остаётся expected FAIL в исходном summary; E8 — отдельная
  классификация, не переписывание истории.
- Тестовый root hash присутствует в runtime overlay/offline test state по
  назначению; common RAW его не содержит.
- Публикация, SBOM/source-offer и финальная лицензионная проверка не
  выполнялись.
- L0 не объявляется ACCEPTED; это решение архитектора.

## 20. Готовность к VM0

Финальный кандидат технически готов к архитектурному review и, после
приёмки, к VM0 (VirtualBox). VM0, FS0 и U0 не начаты. Для VM0 потребуется
отдельное задание; этот документ не экспортирует VDI/VM0 и не меняет
исторические образы.
